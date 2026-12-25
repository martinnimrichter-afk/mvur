"""Config loading: models.json (finders) + repos.json. API keys: env var first,
key_file fallback. Never log or embed key values.

`provider` is deliberately not validated against a list: "cursor-cli" selects
the cursor-agent subprocess path, "anthropic" the official Anthropic SDK, and any
other value is treated as an OpenAI-compatible chat-completions endpoint. `dimension` IS validated, because
a typo there only surfaces deep inside the finder fan-out."""
from __future__ import annotations
import json
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class FinderCfg:
    name: str
    provider: str
    base_url: str
    api_key: str
    model: str
    dimension: str
    max_output_tokens: int
    price_in_per_m: float
    price_out_per_m: float
    # Provider-specific request extras passed verbatim as `extra_body`
    # (e.g. DeepSeek V4: {"thinking": {"type": "disabled"}} — thinking is ON
    # by default and silently eats max_tokens, leaving content empty).
    extra_body: dict = field(default_factory=dict)
    # provider "anthropic" only: output_config.effort; empty = the client default
    effort: str = ""
    # Per-finder call timeout in seconds; 0 = the module default.
    timeout_s: int = 0
    # Context window of the model in tokens; 0 = no check. A prompt that would not
    # fit is skipped, because Ollama truncates it silently and the result would
    # look like "0 findings".
    context_tokens: int = 0


@dataclass(frozen=True)
class RepoCfg:
    path: str
    verify_mode: str  # "static" | "exec"
    allow_commands: list[str] = field(default_factory=list)
    verify_env: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    finders: list[FinderCfg]
    repos: dict[str, RepoCfg]
    cost_ceiling_usd: float


def _resolve_key(entry: dict) -> str | None:
    """The finder's API key, or None when it cannot be resolved. Never raises,
    so the caller can collect every missing key and report them in one go."""
    # Local no-auth endpoints (e.g. Ollama) have no secret at all — the
    # OpenAI client still demands a non-empty string, so a literal placeholder
    # is allowed here. Never put a real key in config this way.
    literal = entry.get("api_key_literal", "")
    if literal:
        return literal
    env_name = entry.get("api_key_env", "")
    val = os.environ.get(env_name, "").strip()
    if val:
        return val
    key_file = entry.get("key_file", "")
    if key_file and Path(key_file).exists():
        val = Path(key_file).read_text(encoding="utf-8").strip()
        if val:
            return val
    return None


def _prompts_dir(base_dir: Path) -> Path:
    """Where the dimension prompts live: beside config/ when the caller brings
    its own tree (the eval harness passes --base-dir), otherwise the prompts
    shipped with the package — which is what the finder fan-out actually
    loads."""
    local = Path(base_dir) / "prompts"
    return local if local.is_dir() else Path(__file__).parent.parent / "prompts"


def load_config(base_dir: Path, security: bool = False) -> Config:
    """`security=True` (CLI --security) also enables finders marked "opt_in": true."""
    cfg_dir = Path(base_dir) / "config"
    models = json.loads((cfg_dir / "models.json").read_text(encoding="utf-8"))
    repos_raw = json.loads((cfg_dir / "repos.json").read_text(encoding="utf-8"))

    prompts_dir = _prompts_dir(base_dir)
    finders = []
    missing_keys: list[str] = []
    bad_dimensions: list[str] = []
    for entry in models.get("finders", []):
        if not entry.get("enabled", True):
            continue
        if entry.get("opt_in", False) and not security:
            continue
        # Collect every problem before raising: fixing one env var per rerun is
        # a bad loop when several finders are unconfigured.
        api_key = _resolve_key(entry)
        if api_key is None:
            missing_keys.append(
                f"{entry.get('name')} (env {entry.get('api_key_env', '')!r} empty, "
                "key_file missing/empty)")
        dimension = entry["dimension"]
        if not (prompts_dir / f"{dimension}.md").is_file():
            bad_dimensions.append(
                f"{entry.get('name')} (dimension {dimension!r}: no "
                f"{dimension}.md in {prompts_dir})")
        finders.append(FinderCfg(
            name=entry["name"], provider=entry["provider"],
            base_url=entry["base_url"], api_key=api_key or "",
            model=entry["model"], dimension=dimension,
            max_output_tokens=int(entry.get("max_output_tokens", 4000)),
            price_in_per_m=float(entry.get("price_in_per_m", 0)),
            price_out_per_m=float(entry.get("price_out_per_m", 0)),
            extra_body=dict(entry.get("extra_body") or {}),
            effort=str(entry.get("effort", "")),
            timeout_s=int(entry.get("timeout_s", 0)),
            context_tokens=int(entry.get("context_tokens", 0)),
        ))
    if missing_keys:
        raise RuntimeError("API key not found for finder(s): " + "; ".join(missing_keys))
    if bad_dimensions:
        raise RuntimeError("Unknown dimension for finder(s): " + "; ".join(bad_dimensions))

    repos = {name: RepoCfg(
                path=r["path"], verify_mode=r.get("verify_mode", "static"),
                allow_commands=list(r.get("allow_commands", [])),
                verify_env=dict(r.get("verify_env", {})))
             for name, r in repos_raw.get("repos", {}).items()}
    return Config(finders=finders, repos=repos,
                  cost_ceiling_usd=float(models.get("cost_ceiling_usd", 2.0)))
