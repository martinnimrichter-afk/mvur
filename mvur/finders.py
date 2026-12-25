"""Finder fan-out: prompt assembly, parallel API calls, cost gate.

Pure orchestration module: the only place that talks to an OpenAI-compatible
client is `_call_model`, kept as a bare module-level function so it can be
monkeypatched in tests without any network access. Everything else here is
prompt assembly, retry policy, graceful per-finder failure isolation, and
cost accounting.
"""
from __future__ import annotations
import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from openai import OpenAI

from .config import Config, FinderCfg
from .schema import Finding, parse_jsonl

DEFAULT_PROMPTS = Path(__file__).parent.parent / "prompts"

_TIMEOUT_S = 180
_TEMPERATURE = 0.1

# Backoff before retrying a transient/retryable-looking error on the first
# model call (524 gateway timeout, rate limiting, ...). Module-level so
# tests can set it to 0 without any real wait. Separate from the
# invalid-JSONL retry below; worst case both retries fire and the combined
# time still fits the caller's timeout budget.
_RETRY_BACKOFF_S = 120
_RETRYABLE_ERROR_MARKERS = ("524", "rate_limit", "retryable", "failed to reach")


class CostCeilingExceeded(RuntimeError):
    """Raised before any API call when the pre-flight cost estimate exceeds
    Config.cost_ceiling_usd. Message includes the estimate and the ceiling,
    never any API key."""


@dataclass(frozen=True)
class FinderResult:
    findings: list[Finding] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    failed: bool = False
    # Raw model response text (last attempt) — persisted by the runner for
    # debugging parse failures; without it a "0 findings + parse error" run
    # is undiagnosable (lesson from the first live run, 2026-08-18).
    raw: str = ""
    # Reason why the finder was not called at all (the prompt exceeds the model's
    # context). Not a failure, but not "no findings" either.
    skipped: str = ""


@dataclass(frozen=True)
class RunResult:
    results: dict[str, FinderResult]
    total_cost_usd: float
    duration_s: float


def _estimate_tokens(text: str) -> int:
    return len(text) // 4


# Context check: a cautious estimate (measured on real bundles: ~2.9 characters
# per token for code) with a 10 % reserve.
_CHARS_PER_TOKEN_SAFE = 2.5
_CONTEXT_RESERVE = 0.9
# After the call: fewer prompt tokens than characters/6 means the model truncated it.
_CHARS_PER_TOKEN_MAX = 6


def _context_skip_reason(finder_cfg: FinderCfg, system: str, user: str) -> str:
    if not finder_cfg.context_tokens:
        return ""
    need = int(len(system + user) / _CHARS_PER_TOKEN_SAFE) + finder_cfg.max_output_tokens
    limit = int(finder_cfg.context_tokens * _CONTEXT_RESERVE)
    if need > limit:
        return f"prompt ~{need} tokens (incl. output) > {limit} (context {finder_cfg.context_tokens})"
    return ""


def _cost_usd(tokens_in: int, tokens_out: int, finder_cfg: FinderCfg) -> float:
    return (tokens_in * finder_cfg.price_in_per_m
            + tokens_out * finder_cfg.price_out_per_m) / 1e6


def estimate_cost(cfg: Config, context_text: str) -> float:
    """Worst-case pre-flight estimate: context tokens in, max_output_tokens
    out, for every configured finder. Used as a gate before any API call."""
    tokens_in = _estimate_tokens(context_text)
    return sum(_cost_usd(tokens_in, f.max_output_tokens, f) for f in cfg.finders)


# Cursor CLI (provider "cursor-cli"): runs `cursor-agent` in print mode
# instead of the OpenAI client — Cursor has no chat-completions API, only
# the CLI/agent. Prompt goes via STDIN (Windows argv limit ~32k, diffs are
# bigger), --trust is required for headless use (otherwise a Workspace
# Trust prompt blocks). JSON discipline and read-only behaviour verified
# with gemini-3.1-pro / gpt-5.6-sol / kimi-k3.
_CURSOR_TIMEOUT_S = 900
# Two concurrent agent processes race on writing ~/.cursor/cli-config.json
# (EPERM rename), so cursor-cli calls are serialized. Slower, but reliable.
_CURSOR_LOCK = threading.Lock()
# cursor-agent updates itself in place; a call that hits the launcher while it is
# being rewritten fails with one of these. The update is done a moment later.
_CURSOR_LAUNCHER_GLITCH = ("is not recognized as an internal or external command",
                           "No prompt provided for print mode")


def _cursor_agent_cmd() -> str:
    """Locate the cursor-agent CLI: MVUR_CURSOR_AGENT env var first, then
    `cursor-agent` on PATH, then the default Windows install location."""
    override = os.environ.get("MVUR_CURSOR_AGENT", "").strip()
    if override:
        return override
    found = shutil.which("cursor-agent")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app_data:
        # No Windows install location to guess (POSIX): return the bare binary
        # name, so a failure names `cursor-agent` instead of a bogus path
        # rooted at the filesystem root.
        return "cursor-agent"
    return str(Path(local_app_data) / "cursor-agent" / "agent.cmd")


def _call_cursor_cli(finder_cfg: FinderCfg, system: str, user: str) -> tuple[str, int, int]:
    """Run cursor-agent in print mode. Token usage is not reported by the
    CLI -> estimated len//4; price_per_m is 0 in config (subscription pool),
    so cost stays 0. Runs in a fresh empty temp dir: --trust applies to cwd
    and the agent must not see any repo beyond the prompt content. --mode ask is
    read-only: the diff is untrusted input and print mode has shell and write tools."""
    prompt = f"{system}\n\n{user}"
    env = {**os.environ, "CURSOR_API_KEY": finder_cfg.api_key}
    with _CURSOR_LOCK, tempfile.TemporaryDirectory(prefix="mvur_cursor_") as tmpdir:
        r = subprocess.run(
            [_cursor_agent_cmd(), "-p", "--mode", "ask", "--output-format", "text", "--trust",
             "--model", finder_cfg.model],
            input=prompt, capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, cwd=tmpdir, timeout=_CURSOR_TIMEOUT_S)
    if r.returncode != 0:
        out = r.stderr or r.stdout or ""
        glitch = " (retryable: the launcher was being updated)" if any(
            m in out for m in _CURSOR_LAUNCHER_GLITCH) else ""
        raise RuntimeError(f"cursor-agent rc={r.returncode}{glitch}: {out[:300]}")
    text = (r.stdout or "").strip()
    if not text:
        # rc=0 with empty stdout happens in practice — a silent zero (same pattern
        # as DeepSeek thinking). Raise a visible retryable error instead of "0 findings".
        raise RuntimeError(
            f"cursor-agent empty output (rc=0, retryable): stderr={(r.stderr or '')[:200]}")
    return text, _estimate_tokens(prompt), _estimate_tokens(text)


def _call_model(finder_cfg: FinderCfg, system: str, user: str) -> tuple[str, int, int]:
    """The ONLY place that talks to a model backend. Returns (response text,
    tokens_in, tokens_out). Kept as a seam so tests can monkeypatch this
    function and never touch the network. Dispatches per provider: cursor-cli
    goes through the agent subprocess, everything else via openai client."""
    if finder_cfg.provider == "cursor-cli":
        return _call_cursor_cli(finder_cfg, system, user)
    if finder_cfg.provider == "anthropic":
        from . import anthropic_client
        return anthropic_client.call_anthropic(finder_cfg, system, user)
    client = OpenAI(base_url=finder_cfg.base_url, api_key=finder_cfg.api_key,
                     timeout=finder_cfg.timeout_s or _TIMEOUT_S)
    response = client.chat.completions.create(
        model=finder_cfg.model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens=finder_cfg.max_output_tokens,
        temperature=_TEMPERATURE,
        extra_body=finder_cfg.extra_body or None,
    )
    message = response.choices[0].message
    text = message.content or ""
    # Reasoning models (DeepSeek V4 default) can burn the whole max_tokens on
    # `reasoning_content` and return an empty `content`. Surface that as a
    # visible parse error instead of a silent "0 findings" (eval 2026-08-20:
    # 15/15 runs empty before this was noticed).
    # DeepSeek: `reasoning_content`; Ollama: `reasoning`.
    reasoning = getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None)
    if not text and reasoning:
        text = (f"[empty content; reasoning_content={len(reasoning)} chars — "
                f"thinking consumed max_tokens? set extra_body thinking disabled]")
    elif not text and getattr(response.choices[0], "finish_reason", None) == "length":
        # Hidden thinking (seen with Gemini) used up max_tokens and left no trace
        # but the finish reason.
        text = "[empty content; finish_reason=length — thinking consumed max_tokens?]"
    usage = response.usage
    tokens_in = getattr(usage, "prompt_tokens", 0) if usage else 0
    tokens_out = getattr(usage, "completion_tokens", 0) if usage else 0
    # Gemini's OpenAI-compatible endpoint reports thinking only in total_tokens,
    # but bills it as output.
    total = (getattr(usage, "total_tokens", 0) or 0) if usage else 0
    if total > tokens_in + tokens_out:
        tokens_out = total - tokens_in
    return text, tokens_in, tokens_out


def _is_retryable_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker.lower() in text for marker in _RETRYABLE_ERROR_MARKERS)


def _call_model_with_backoff_retry(finder_cfg: FinderCfg, system: str, user: str) -> tuple[str, int, int]:
    """Call the model; if the first attempt fails with a retryable-looking
    error (524 gateway timeout, rate limiting, ...), wait _RETRY_BACKOFF_S
    seconds and retry exactly once more before propagating. Non-retryable
    errors and the second failure both propagate immediately."""
    try:
        return _call_model(finder_cfg, system, user)
    except Exception as exc:  # noqa: BLE001 - only retryable-looking errors get a retry
        if not _is_retryable_error(exc):
            raise
        time.sleep(_RETRY_BACKOFF_S)
        return _call_model(finder_cfg, system, user)


def _load_system_prompt(prompts_dir: Path, dimension: str) -> str:
    dimension_text = (prompts_dir / f"{dimension}.md").read_text(encoding="utf-8")
    contract_text = (prompts_dir / "_output_contract.md").read_text(encoding="utf-8")
    return f"{dimension_text}\n\n{contract_text}"


def _retry_user_message(user: str, errors: list[str]) -> str:
    return (
        f"{user}\n\n"
        "Your previous response could not be parsed as valid JSONL.\n"
        "Errors:\n" + "\n".join(errors) + "\n\n"
        "Respond again, following the OUTPUT CONTRACT exactly: JSONL only, "
        "one JSON object per line, no markdown fence, no extra prose."
    )


def _run_one_finder(finder_cfg: FinderCfg, system: str, user: str) -> FinderResult:
    skip = _context_skip_reason(finder_cfg, system, user)
    if skip:
        return FinderResult(skipped=skip)
    try:
        text, tokens_in, tokens_out = _call_model_with_backoff_retry(finder_cfg, system, user)
    except Exception as exc:  # noqa: BLE001 - graceful degradation by design
        return FinderResult(errors=[f"{type(exc).__name__}: {exc}"], failed=True)
    if finder_cfg.context_tokens and tokens_in and tokens_in < len(system + user) / _CHARS_PER_TOKEN_MAX:
        return FinderResult(
            errors=[f"prompt truncated by the model: prompt_tokens={tokens_in} "
                    f"for {len(system + user)} characters"],
            tokens_in=tokens_in, tokens_out=tokens_out, failed=True, raw=text)

    findings, errors = parse_jsonl(text, finder_cfg.name)

    if not findings and errors:
        retry_user = _retry_user_message(user, errors)
        try:
            text, retry_in, retry_out = _call_model(finder_cfg, system, retry_user)
        except Exception as exc:  # noqa: BLE001
            return FinderResult(
                errors=errors + [f"retry failed: {type(exc).__name__}: {exc}"],
                tokens_in=tokens_in, tokens_out=tokens_out,
                cost_usd=_cost_usd(tokens_in, tokens_out, finder_cfg),
                failed=True,
            )
        tokens_in += retry_in
        tokens_out += retry_out
        findings, errors = parse_jsonl(text, finder_cfg.name)

    return FinderResult(
        findings=findings, errors=errors,
        tokens_in=tokens_in, tokens_out=tokens_out,
        cost_usd=_cost_usd(tokens_in, tokens_out, finder_cfg),
        # nothing parseable even after the retry: not a clean review
        failed=bool(errors and not findings), raw=text,
    )


def run_finders(cfg: Config, context_text: str, prompts_dir: Path) -> RunResult:
    estimate = estimate_cost(cfg, context_text)
    if estimate > cfg.cost_ceiling_usd:
        raise CostCeilingExceeded(
            f"estimated cost ${estimate:.4f} exceeds ceiling ${cfg.cost_ceiling_usd:.4f}"
        )

    start = time.monotonic()
    results: dict[str, FinderResult] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(cfg.finders))) as executor:
        future_to_name = {}
        for finder_cfg in cfg.finders:
            system = _load_system_prompt(prompts_dir, finder_cfg.dimension)
            future = executor.submit(_run_one_finder, finder_cfg, system, context_text)
            future_to_name[future] = finder_cfg.name
        for future in as_completed(future_to_name):
            results[future_to_name[future]] = future.result()

    duration_s = time.monotonic() - start
    total_cost_usd = sum(r.cost_usd for r in results.values())
    return RunResult(results=results, total_cost_usd=total_cost_usd, duration_s=duration_s)
