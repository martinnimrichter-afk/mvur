import types
import pytest
from mvur import finders
from mvur.config import Config, FinderCfg

GOOD_JSONL = ('{"status":"probable","severity":"high","confidence":0.8,'
              '"category":"correctness","title":"t","path":"a.py","start_line":1,'
              '"end_line":1,"impact":"i","trigger":"tr","evidence":["a.py:1 x"]}')

def _cfg(n=2):
    fs = [FinderCfg(name=f"f{i}", provider="test", base_url="http://x", api_key="k",
                    model="m", dimension="correctness", max_output_tokens=100,
                    price_in_per_m=1.0, price_out_per_m=2.0) for i in range(n)]
    return Config(finders=fs, repos={}, cost_ceiling_usd=2.0)

def _fake_client_factory(reply_map):
    """reply_map: finder sequence number -> response text or Exception"""
    calls = {"n": 0}
    class FakeClient:
        def __init__(self, base_url, api_key, timeout):
            self._i = calls["n"]; calls["n"] += 1
        class chat:  # noqa
            pass
    # simpler: monkeypatch finders._call_model directly — see implementation
    return FakeClient

def test_all_finders_return_findings(monkeypatch):
    monkeypatch.setattr(finders, "_call_model",
                        lambda fc, system, user: (GOOD_JSONL, 100, 50))
    res = finders.run_finders(_cfg(), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)
    assert len(res.results) == 2
    assert all(len(r.findings) == 1 and not r.failed for r in res.results.values())
    assert res.total_cost_usd > 0

def test_one_finder_fails_others_continue(monkeypatch):
    def flaky(fc, system, user):
        if fc.name == "f0":
            raise TimeoutError("boom")
        return (GOOD_JSONL, 100, 50)
    monkeypatch.setattr(finders, "_call_model", flaky)
    res = finders.run_finders(_cfg(), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)
    assert res.results["f0"].failed is True
    assert res.results["f1"].failed is False

def test_invalid_jsonl_retried_once(monkeypatch):
    attempts = []
    def bad_then_good(fc, system, user):
        attempts.append(1)
        return ("garbage", 10, 5) if len(attempts) == 1 else (GOOD_JSONL, 10, 5)
    monkeypatch.setattr(finders, "_call_model", bad_then_good)
    res = finders.run_finders(_cfg(1), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)
    assert len(attempts) == 2
    assert len(res.results["f0"].findings) == 1

def test_cost_ceiling_blocks(monkeypatch):
    cfg = _cfg()
    big_ctx = "x" * 40_000_000  # ~10M tokens -> over the ceiling
    with pytest.raises(finders.CostCeilingExceeded):
        finders.run_finders(cfg, big_ctx, prompts_dir=finders.DEFAULT_PROMPTS)

def test_retry_failure_still_accounts_first_call_cost(monkeypatch):
    def bad_then_raise(fc, system, user):
        if "Errors:" in user:  # this is the retry attempt
            raise TimeoutError("retry boom")
        return ("garbage", 10, 5)
    monkeypatch.setattr(finders, "_call_model", bad_then_raise)
    res = finders.run_finders(_cfg(1), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)
    result = res.results["f0"]
    assert result.failed is True
    assert result.tokens_in == 10 and result.tokens_out == 5
    assert result.cost_usd > 0

def test_retryable_error_backs_off_and_retries_once(monkeypatch):
    # S3: a 524/rate_limit/retryable-looking exception on the first model
    # call should trigger one backoff-and-retry, separate from the
    # invalid-JSONL retry, before the finder is marked failed.
    sleep_calls = []
    monkeypatch.setattr(finders.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(finders, "_RETRY_BACKOFF_S", 0)  # injectable, no real wait in tests

    attempts = []

    def flaky_524(fc, system, user):
        attempts.append(1)
        if len(attempts) == 1:
            raise Exception("Error code: 524 - upstream timeout")
        return (GOOD_JSONL, 10, 5)

    monkeypatch.setattr(finders, "_call_model", flaky_524)
    res = finders.run_finders(_cfg(1), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)

    assert len(attempts) == 2
    assert sleep_calls == [0]
    result = res.results["f0"]
    assert result.failed is False
    assert len(result.findings) == 1


def test_non_retryable_error_does_not_backoff(monkeypatch):
    sleep_calls = []
    monkeypatch.setattr(finders.time, "sleep", lambda s: sleep_calls.append(s))

    def boom(fc, system, user):
        raise TimeoutError("boom")

    monkeypatch.setattr(finders, "_call_model", boom)
    res = finders.run_finders(_cfg(1), "CTX", prompts_dir=finders.DEFAULT_PROMPTS)

    assert sleep_calls == []
    assert res.results["f0"].failed is True


def test_prompts_exist_and_have_sections():
    dimensions = ("correctness", "security", "contracts", "testgap")
    for dim in dimensions:
        text = (finders.DEFAULT_PROMPTS / f"{dim}.md").read_text(encoding="utf-8")
        assert "ROLE" in text
        assert "EVIDENCE" in text
    contract_text = (finders.DEFAULT_PROMPTS / "_output_contract.md").read_text(encoding="utf-8")
    assert "JSONL" in contract_text


# --- cursor-cli provider (2026-08-21: Cursor subscription as a channel for finders) ---

def _cursor_cfg():
    return FinderCfg(name="gemini-correctness", provider="cursor-cli", base_url="",
                     api_key="crsr_test", model="gemini-3.1-pro",
                     dimension="correctness", max_output_tokens=8000,
                     price_in_per_m=0, price_out_per_m=0)


def test_cursor_cli_provider_pipes_prompt_via_stdin_and_returns_text(monkeypatch):
    """Prompt goes via stdin (Windows argv limit ~32k, diffs are bigger),
    model + print flags in argv, CURSOR_API_KEY in the subprocess env."""
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["input"] = kwargs.get("input")
        captured["env"] = kwargs.get("env")
        return types.SimpleNamespace(returncode=0, stdout=GOOD_JSONL + "\n", stderr="")

    monkeypatch.setattr(finders.subprocess, "run", fake_run)
    text, tokens_in, tokens_out = finders._call_model(_cursor_cfg(), "SYS", "USER")

    assert text.strip() == GOOD_JSONL
    assert "SYS" in captured["input"] and "USER" in captured["input"]
    assert "--model" in captured["cmd"] and "gemini-3.1-pro" in captured["cmd"]
    assert "-p" in captured["cmd"] and "--trust" in captured["cmd"]
    assert captured["env"]["CURSOR_API_KEY"] == "crsr_test"
    assert tokens_in > 0 and tokens_out > 0  # estimate len/4 — CLI doesn't report usage


def test_cursor_cli_nonzero_rc_raises_without_key_in_message(monkeypatch):
    def fake_run(cmd, **kwargs):
        return types.SimpleNamespace(returncode=1, stdout="", stderr="boom stderr")

    monkeypatch.setattr(finders.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError) as e:
        finders._call_model(_cursor_cfg(), "SYS", "USER")
    assert "crsr_test" not in str(e.value)  # key never goes into the error message
    assert "boom stderr" in str(e.value)


def test_cursor_cli_flows_through_run_finders(monkeypatch):
    monkeypatch.setattr(finders.subprocess, "run",
                        lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout=GOOD_JSONL, stderr=""))
    cfg = Config(finders=[_cursor_cfg()], repos={}, cost_ceiling_usd=2.0)
    res = finders.run_finders(cfg, "CTX", prompts_dir=finders.DEFAULT_PROMPTS)
    r = res.results["gemini-correctness"]
    assert not r.failed and len(r.findings) == 1
    assert r.cost_usd == 0  # prepaid pool, cost 0


def test_cursor_cli_empty_stdout_raises_retryable(monkeypatch):
    """rc=0 with empty stdout = silent zero (same pattern as DeepSeek thinking) — must raise a retryable error."""
    monkeypatch.setattr(finders.subprocess, "run",
                        lambda cmd, **kw: types.SimpleNamespace(returncode=0, stdout="  \n", stderr=""))
    with pytest.raises(RuntimeError) as e:
        finders._call_cursor_cli(_cursor_cfg(), "SYS", "USER")
    assert finders._is_retryable_error(e.value)


def test_cursor_cli_failed_to_reach_is_retryable():
    """'Failed to reach the Cursor API' (transient network) — must be retryable."""
    assert finders._is_retryable_error(RuntimeError(
        "cursor-agent rc=1: \u2717 Failed to reach the Cursor API. If you are behind a proxy..."))


def test_cursor_cli_calls_are_serialized(monkeypatch):
    """EPERM rename on ~/.cursor/cli-config.json with 2 concurrent agents — calls must be serialized."""
    import threading
    concurrent = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_run(cmd, **kw):
        with lock:
            concurrent["now"] += 1
            concurrent["max"] = max(concurrent["max"], concurrent["now"])
        import time as _t; _t.sleep(0.05)
        with lock:
            concurrent["now"] -= 1
        return types.SimpleNamespace(returncode=0, stdout=GOOD_JSONL, stderr="")

    monkeypatch.setattr(finders.subprocess, "run", fake_run)
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        list(ex.map(lambda _: finders._call_cursor_cli(_cursor_cfg(), "S", "U"), range(4)))
    assert concurrent["max"] == 1  # never 2 agent processes at once


def test_cursor_agent_cmd_prefers_env_override(monkeypatch):
    monkeypatch.setenv("MVUR_CURSOR_AGENT", "/opt/cursor/agent")
    assert finders._cursor_agent_cmd() == "/opt/cursor/agent"


def test_cursor_agent_cmd_falls_back_to_path_then_windows_default(monkeypatch):
    monkeypatch.delenv("MVUR_CURSOR_AGENT", raising=False)
    monkeypatch.setattr(finders.shutil, "which", lambda name: "/usr/local/bin/cursor-agent" if name == "cursor-agent" else None)
    assert finders._cursor_agent_cmd() == "/usr/local/bin/cursor-agent"
    monkeypatch.setattr(finders.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", "X:\\Local")
    assert finders._cursor_agent_cmd().endswith("agent.cmd")


def test_cursor_agent_cmd_without_localappdata_returns_bare_binary(monkeypatch):
    """No override, not on PATH, no LOCALAPPDATA (POSIX): fall back to the bare
    binary name so the resulting error names `cursor-agent` instead of a bogus
    path rooted at the filesystem root."""
    monkeypatch.delenv("MVUR_CURSOR_AGENT", raising=False)
    monkeypatch.setattr(finders.shutil, "which", lambda name: None)
    monkeypatch.setenv("LOCALAPPDATA", "")
    assert finders._cursor_agent_cmd() == "cursor-agent"
