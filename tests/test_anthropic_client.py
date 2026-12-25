"""Provider "anthropic" without the network: the SDK module is replaced through sys.modules."""
import sys
import types

import pytest

from mvur import anthropic_client, finders
from mvur.config import FinderCfg


def _cfg(**kw):
    return FinderCfg(name="fable-security", provider="anthropic", base_url="", api_key="k",
                     model="claude-fable-5-2", dimension="security", max_output_tokens=32000,
                     price_in_per_m=8.0, price_out_per_m=40.0, **kw)


def _fake_sdk(monkeypatch, stop="end_turn", text="JSONL", category=None):
    seen = {}
    message = types.SimpleNamespace(
        content=[types.SimpleNamespace(type="thinking", thinking=""), types.SimpleNamespace(type="text", text=text)],
        stop_reason=stop, stop_details=types.SimpleNamespace(category=category) if category else None,
        usage=types.SimpleNamespace(input_tokens=1000, output_tokens=200,
                                    cache_read_input_tokens=30, cache_creation_input_tokens=0))

    class Stream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self): return message

    class Anthropic:
        def __init__(self, **kw):
            seen["client"] = kw
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(
                stream=lambda **k: seen.update(k) or Stream()))
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    return seen


def test_request_shape(monkeypatch):
    seen = _fake_sdk(monkeypatch)
    assert finders._call_model(_cfg(), "SYS", "USER") == ("JSONL", 1030, 200)
    assert seen["model"] == "claude-fable-5-2" and seen["system"] == "SYS" and seen["max_tokens"] == 32000
    assert seen["messages"] == [{"role": "user", "content": "USER"}]
    assert seen["output_config"] == {"effort": "high"} and seen["fallbacks"] == "default"
    assert "temperature" not in seen and "thinking" not in seen
    assert seen["client"]["api_key"] == "k" and seen["client"]["timeout"] == 900


def test_effort_and_timeout_from_the_config(monkeypatch):
    seen = _fake_sdk(monkeypatch)
    anthropic_client.call_anthropic(_cfg(effort="xhigh", timeout_s=60), "S", "U")
    assert seen["output_config"] == {"effort": "xhigh"} and seen["client"]["timeout"] == 60


@pytest.mark.parametrize("stop, category, expected", [("refusal", "cyber", "refusal.*cyber"), ("max_tokens", None, "max_tokens")])
def test_no_answer_is_a_visible_error(monkeypatch, stop, category, expected):
    _fake_sdk(monkeypatch, stop=stop, text="", category=category)
    with pytest.raises(RuntimeError, match=expected):
        anthropic_client.call_anthropic(_cfg(), "S", "U")
