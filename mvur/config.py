"""Config loading: models.json (finders) + repos.json. API keys: env var first,
key_file fallback. Never log or embed key values."""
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


def _resolve_key(entry: dict) -> str:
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
    raise RuntimeError(
        f"API key for finder '{entry.get('name')}' not found "
        f"(env {env_name!r} empty, key_file missing/empty)")


def load_config(base_dir: Path) -> Config:
    cfg_dir = Path(base_dir) / "config"
    models = json.loads((cfg_dir / "models.json").read_text(encoding="utf-8"))
    repos_raw = json.loads((cfg_dir / "repos.json").read_text(encoding="utf-8"))

    finders = []
    for entry in models.get("finders", []):
        if not entry.get("enabled", True):
            continue
        finders.append(FinderCfg(
            name=entry["name"], provider=entry["provider"],
            base_url=entry["base_url"], api_key=_resolve_key(entry),
            model=entry["model"], dimension=entry["dimension"],
            max_output_tokens=int(entry.get("max_output_tokens", 4000)),
            price_in_per_m=float(entry.get("price_in_per_m", 0)),
            price_out_per_m=float(entry.get("price_out_per_m", 0)),
            extra_body=dict(entry.get("extra_body") or {}),
        ))
    repos = {name: RepoCfg(
                path=r["path"], verify_mode=r.get("verify_mode", "static"),
                allow_commands=list(r.get("allow_commands", [])),
                verify_env=dict(r.get("verify_env", {})))
             for name, r in repos_raw.get("repos", {}).items()}
    return Config(finders=finders, repos=repos,
                  cost_ceiling_usd=float(models.get("cost_ceiling_usd", 2.0)))
