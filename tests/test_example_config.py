"""The shipped example configs must load through the real loader."""
import json
import shutil
from pathlib import Path

from mvur.config import load_config

ROOT = Path(__file__).resolve().parent.parent


def test_example_configs_load(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    shutil.copy(ROOT / "config" / "models.example.json", cfg_dir / "models.json")
    shutil.copy(ROOT / "config" / "repos.example.json", cfg_dir / "repos.json")
    models = json.loads((cfg_dir / "models.json").read_text(encoding="utf-8"))
    for entry in models["finders"]:
        if entry.get("api_key_env"):
            monkeypatch.setenv(entry["api_key_env"], "dummy-key-for-tests")
    cfg = load_config(tmp_path)
    names = {f.name for f in cfg.finders}
    assert {"deepseek-correctness", "mimo-correctness-cloud", "kimi-security-cloud"} <= names
    assert "fable-security" not in names
    assert "fable-security" in {f.name for f in load_config(tmp_path, security=True).finders}
    assert set(cfg.repos) == {"my-project"}
    assert cfg.cost_ceiling_usd == 2.0


def test_example_config_has_no_literal_secret():
    text = (ROOT / "config" / "models.example.json").read_text(encoding="utf-8")
    assert "key_file" not in text
    assert "sk-" not in text
