import json
from pathlib import Path
import pytest
from mvur.config import load_config

def _write_cfg(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.json").write_text(json.dumps({
        "cost_ceiling_usd": 2.0,
        "finders": [{
            "name": "deepseek-correctness", "provider": "openai-compatible",
            "base_url": "https://api.deepseek.com", "api_key_env": "DEEPSEEK_API_KEY",
            "key_file": str(tmp_path / "ds.key"), "model": "deepseek-v4-pro",
            "dimension": "correctness", "max_output_tokens": 4000,
            "price_in_per_m": 0.435, "price_out_per_m": 0.87, "enabled": True}]
    }), encoding="utf-8")
    (tmp_path / "config" / "repos.json").write_text(json.dumps({
        "repos": {"demorepo": {"path": str(tmp_path / "demorepo"),
                  "verify_mode": "static", "allow_commands": [], "verify_env": {}}}
    }), encoding="utf-8")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

def test_load_config_key_from_env(tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    cfg = load_config(tmp_path)
    assert cfg.finders[0].api_key == "sk-env-123"
    assert cfg.finders[0].dimension == "correctness"
    assert cfg.repos["demorepo"].verify_mode == "static"

def test_load_config_key_from_file_fallback(tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    (tmp_path / "ds.key").write_text("sk-file-456\n", encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.finders[0].api_key == "sk-file-456"

def test_missing_key_raises_without_leaking(tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError) as e:
        load_config(tmp_path)
    assert "sk-" not in str(e.value)  # no secret leaks into the error

def test_disabled_finder_excluded(tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    raw = json.loads((tmp_path / "config" / "models.json").read_text(encoding="utf-8"))
    raw["finders"][0]["enabled"] = False
    (tmp_path / "config" / "models.json").write_text(json.dumps(raw), encoding="utf-8")
    cfg = load_config(tmp_path)
    assert cfg.finders == []


def test_extra_body_default_empty_and_parsed(tmp_path, monkeypatch):
    """DeepSeek V4: without extra_body, thinking is ON -> empty content (eval 2026-08-20)."""
    _write_cfg(tmp_path, monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    assert load_config(tmp_path).finders[0].extra_body == {}
    p = tmp_path / "config" / "models.json"
    m = json.loads(p.read_text(encoding="utf-8"))
    m["finders"][0]["extra_body"] = {"thinking": {"type": "disabled"}}
    p.write_text(json.dumps(m), encoding="utf-8")
    assert load_config(tmp_path).finders[0].extra_body == {"thinking": {"type": "disabled"}}


def test_api_key_literal_for_local_noauth_endpoint(tmp_path, monkeypatch):
    """Ollama has no key; the OpenAI client demands a non-empty string -> literal placeholder."""
    _write_cfg(tmp_path, monkeypatch)
    p = tmp_path / "config" / "models.json"
    m = json.loads(p.read_text(encoding="utf-8"))
    m["finders"].append({
        "name": "qwen-testgap", "provider": "ollama", "base_url": "http://localhost:11434/v1",
        "api_key_literal": "ollama", "model": "qwen2.5:latest", "dimension": "testgap",
        "max_output_tokens": 8000, "price_in_per_m": 0, "price_out_per_m": 0, "enabled": True})
    p.write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    cfg = load_config(tmp_path)
    q = [f for f in cfg.finders if f.name == "qwen-testgap"][0]
    assert q.api_key == "ollama" and q.price_in_per_m == 0


def test_missing_keys_reported_for_every_finder_at_once(tmp_path, monkeypatch):
    """One RuntimeError listing every finder whose key is missing — not a
    fix-one-rerun-repeat loop. Key values still never appear."""
    _write_cfg(tmp_path, monkeypatch)
    p = tmp_path / "config" / "models.json"
    m = json.loads(p.read_text(encoding="utf-8"))
    second = dict(m["finders"][0])
    second["name"] = "gpt-contracts"
    second["api_key_env"] = "GPT_API_KEY"
    second["key_file"] = str(tmp_path / "gpt.key")
    second["dimension"] = "contracts"
    m["finders"].append(second)
    p.write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.delenv("GPT_API_KEY", raising=False)
    with pytest.raises(RuntimeError) as e:
        load_config(tmp_path)
    msg = str(e.value)
    assert "deepseek-correctness" in msg and "gpt-contracts" in msg
    assert "sk-" not in msg


def test_unknown_dimension_rejected_at_load_time(tmp_path, monkeypatch):
    """A typo'd dimension must fail on config load, not deep inside the finder
    fan-out after the API keys were already resolved."""
    _write_cfg(tmp_path, monkeypatch)
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "correctness.md").write_text("ROLE", encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    assert load_config(tmp_path).finders[0].dimension == "correctness"

    p = tmp_path / "config" / "models.json"
    m = json.loads(p.read_text(encoding="utf-8"))
    m["finders"][0]["dimension"] = "corectness"
    p.write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(RuntimeError) as e:
        load_config(tmp_path)
    assert "deepseek-correctness" in str(e.value) and "corectness" in str(e.value)


def test_opt_in_finder_runs_only_with_security(tmp_path, monkeypatch):
    """An expensive finder marked opt_in runs only on request, and its missing
    key is no obstacle when it is not requested."""
    _write_cfg(tmp_path, monkeypatch)
    p = tmp_path / "config" / "models.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw["finders"][0]["opt_in"] = True
    p.write_text(json.dumps(raw), encoding="utf-8")
    assert load_config(tmp_path).finders == []          # no key set, no error
    with pytest.raises(RuntimeError):
        load_config(tmp_path, security=True)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    assert [f.name for f in load_config(tmp_path, security=True).finders] == ["deepseek-correctness"]


def test_effort_timeout_and_context_are_parsed(tmp_path, monkeypatch):
    _write_cfg(tmp_path, monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-123")
    f = load_config(tmp_path).finders[0]
    assert (f.effort, f.timeout_s, f.context_tokens) == ("", 0, 0)
    p = tmp_path / "config" / "models.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw["finders"][0].update(effort="xhigh", timeout_s=900, context_tokens=65536)
    p.write_text(json.dumps(raw), encoding="utf-8")
    f = load_config(tmp_path).finders[0]
    assert (f.effort, f.timeout_s, f.context_tokens) == ("xhigh", 900, 65536)
