"""Finder backend for provider "anthropic": Claude through the official `anthropic` SDK.

The import is lazy, so MVUR works without the SDK unless such a finder is enabled
(`pip install -e .[anthropic]`).

Written for Claude Fable 5.2: thinking is always on (the parameter is not sent),
`temperature` is not sent (it returns 400) and depth is set through
`output_config.effort`. Streaming, because the turns are long. When the safety
classifier refuses a security review, the server-side `fallbacks: "default"` lets
another model finish the request; if the whole chain refuses, that is a visible error.
"""
from __future__ import annotations

from .config import FinderCfg

_TIMEOUT_S = 900
_DEFAULT_EFFORT = "high"
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def call_anthropic(finder_cfg: FinderCfg, system: str, user: str) -> tuple[str, int, int]:
    """Return (text, tokens_in, tokens_out). SDK errors propagate to the retry logic in finders.py."""
    import anthropic

    client = anthropic.Anthropic(api_key=finder_cfg.api_key,
                                 timeout=finder_cfg.timeout_s or _TIMEOUT_S, max_retries=2)
    with client.beta.messages.stream(
        model=finder_cfg.model,
        max_tokens=finder_cfg.max_output_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": finder_cfg.effort or _DEFAULT_EFFORT},
        betas=[_FALLBACK_BETA],
        fallbacks="default",
    ) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        category = getattr(message.stop_details, "category", None) if message.stop_details else None
        raise RuntimeError(f"anthropic refusal (category={category}), fallback included - no result")

    text = "".join(b.text for b in message.content if b.type == "text").strip()
    if not text and message.stop_reason == "max_tokens":
        raise RuntimeError("anthropic max_tokens without any text - raise max_output_tokens or lower effort")

    usage = message.usage
    tokens_in = ((usage.input_tokens or 0) + (getattr(usage, "cache_read_input_tokens", 0) or 0)
                 + (getattr(usage, "cache_creation_input_tokens", 0) or 0))
    return text, tokens_in, usage.output_tokens or 0
