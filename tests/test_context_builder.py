from pathlib import Path
import pytest

from mvur.context_builder import build_context, render_context

DIFF = """--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@ def handler
+def new_func(x):
+    return legacy_helper(x)
"""

def _mkrepo(tmp_path):
    (tmp_path / "app.py").write_text("def new_func(x):\n    return legacy_helper(x)\n",
                                     encoding="utf-8")
    (tmp_path / "caller.py").write_text("from app import new_func\nnew_func(1)\n",
                                        encoding="utf-8")
    (tmp_path / "test_app.py").write_text("import app\ndef test_x():\n    assert app\n",
                                          encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("# rules\n", encoding="utf-8")
    return tmp_path

def test_bundle_contains_files_symbols_callers_tests_rules(tmp_path):
    root = _mkrepo(tmp_path)
    b = build_context(root, DIFF, ["app.py"])
    assert "app.py" in b.files
    assert "new_func" in b.symbols
    new_func_callers = b.callers.get("new_func", [])
    assert any("caller.py" in p for p in new_func_callers)
    assert not any("app.py" in p for p in new_func_callers)  # defining file, not a caller
    assert "test_app.py" in b.tests
    assert b.project_rules.startswith("# rules")

def test_secret_path_skipped(tmp_path):
    root = _mkrepo(tmp_path)
    (root / ".env").write_text("DB_PASSWORD=tajne", encoding="utf-8")
    b = build_context(root, DIFF, ["app.py", ".env"])
    assert ".env" not in b.files and ".env" in b.skipped

def test_secret_content_redacted(tmp_path):
    root = _mkrepo(tmp_path)
    (root / "app.py").write_text('KEY = "sk-abcdefghij1234567890"\n', encoding="utf-8")
    b = build_context(root, DIFF, ["app.py"])
    assert "sk-abcdefghij" not in b.files["app.py"]
    assert "[REDACTED-SECRET]" in b.files["app.py"]

def test_long_file_not_inlined(tmp_path):
    root = _mkrepo(tmp_path)
    (root / "big.py").write_text("\n".join(f"x{i} = {i}" for i in range(600)),
                                 encoding="utf-8")
    b = build_context(root, DIFF, ["big.py"])
    assert "big.py" not in b.files  # only diff hunks, not the whole file

def test_secret_path_diff_section_dropped(tmp_path):
    root = _mkrepo(tmp_path)
    diff = (
        "diff --git a/app.py b/app.py\n"
        "index 111..222 100644\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        "+def new_func(x):\n"
        "+    return legacy_helper(x)\n"
        "diff --git a/.env b/.env\n"
        "index 333..444 100644\n"
        "--- a/.env\n"
        "+++ b/.env\n"
        "@@ -1 +1 @@\n"
        "-DB_PASSWORD=old\n"
        "+DB_PASSWORD=tajne\n"
    )
    b = build_context(root, diff, ["app.py"])
    text = render_context(b)
    assert "DB_PASSWORD" not in text
    assert ".env" not in b.diff
    assert ".env" in b.skipped


def test_secret_path_diff_section_dedup_with_file_skip(tmp_path):
    root = _mkrepo(tmp_path)
    (root / ".env").write_text("DB_PASSWORD=tajne", encoding="utf-8")
    diff = (
        "diff --git a/.env b/.env\n"
        "index 333..444 100644\n"
        "--- a/.env\n"
        "+++ b/.env\n"
        "@@ -1 +1 @@\n"
        "-DB_PASSWORD=old\n"
        "+DB_PASSWORD=tajne\n"
    )
    b = build_context(root, diff, ["app.py", ".env"])
    assert b.skipped.count(".env") == 1


def test_render_produces_sections(tmp_path):
    root = _mkrepo(tmp_path)
    text = render_context(build_context(root, DIFF, ["app.py"]))
    for section in ("## DIFF", "## CHANGED FILES", "## CALLERS", "## TESTS"):
        assert section in text


def test_password_reset_path_not_treated_as_secret(tmp_path):
    # U1: bare "password"/"credential" substrings must not match legit auth
    # paths like app/auth/password_reset.py — only actual secret-storage
    # paths (.env, secrets/, .pem, .key) should be excluded.
    root = _mkrepo(tmp_path)
    auth_dir = root / "app" / "auth"
    auth_dir.mkdir(parents=True)
    (auth_dir / "password_reset.py").write_text(
        "def reset_password(user):\n    return legacy_helper(user)\n", encoding="utf-8"
    )
    diff = (
        "diff --git a/app/auth/password_reset.py b/app/auth/password_reset.py\n"
        "index 111..222 100644\n"
        "--- a/app/auth/password_reset.py\n"
        "+++ b/app/auth/password_reset.py\n"
        "@@ -1,2 +1,2 @@\n"
        "+def reset_password(user):\n"
        "+    return legacy_helper(user)\n"
    )
    b = build_context(root, diff, ["app/auth/password_reset.py"])
    assert "app/auth/password_reset.py" in b.files
    assert "app/auth/password_reset.py" not in b.skipped
    assert "app/auth/password_reset.py" in b.diff
    text = render_context(b)
    assert "app/auth/password_reset.py" in text
    assert "reset_password" in text


def test_async_def_symbol_extracted(tmp_path):
    # N2: an added `async def` line must still register its symbol name.
    root = _mkrepo(tmp_path)
    diff = (
        "diff --git a/app.py b/app.py\n"
        "index 111..222 100644\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1,2 +1,2 @@\n"
        "+async def handler(request):\n"
        "+    return await legacy_helper(request)\n"
    )
    b = build_context(root, diff, ["app.py"])
    assert "handler" in b.symbols


def test_secret_content_redacted_case_insensitive_and_extended_patterns(tmp_path):
    # U2: content-level secret redaction must be case-insensitive and cover
    # more real-world token formats (Anthropic, GitHub, PEM headers).
    root = _mkrepo(tmp_path)
    content = (
        'API_KEY = "abcd1234efgh5678"\n'
        'ANTHROPIC = "sk-ant-api03-xxxxxxxxxxxxxxxx"\n'
        'GH = "ghp_abcdefghij1234567890"\n'
        "-----BEGIN RSA PRIVATE KEY-----\n"
    )
    (root / "app.py").write_text(content, encoding="utf-8")
    b = build_context(root, DIFF, ["app.py"])
    text = b.files["app.py"]
    assert "abcd1234efgh5678" not in text
    assert "sk-ant-api03" not in text
    assert "ghp_abcdefghij1234567890" not in text
    assert "-----BEGIN RSA PRIVATE KEY-----" not in text
    assert text.count("[REDACTED-SECRET]") >= 4


def test_password_literals_and_account_password_pairs_are_redacted():
    from mvur.context_builder import _redact_secrets
    assert "Made-up-1" not in _redact_secrets("-Auth: (admin@example.com / Made-up-1x).")
    assert "Made-up-1" not in _redact_secrets('password = "Made-up-1x"')
    for leak in ('{"password": "Made-up-1x"}', "{'pwd': 'Made-up-1x'}", 'password = "two Made-up-1x words"',
                 "DB_PASSWORD=Made-up-1x", 'passwd = f"Made-up-1x"', """password = "it's Made-up-1x\""""):
        assert "Made-up-1" not in _redact_secrets(leak), leak
    for code in ("https://unpkg.com/react@18.2.0/umd/react.production.min.js", "ssh://git@example.com/org/repository",
                 "connect(password=password_hash)", 'PASSWORD = os.environ["PASSWORD"]'):
        assert _redact_secrets(code) == code
    # access to a password is not a password, the security finder has to see it
    assert _redact_secrets('pw = vault["password"]') == 'pw = vault["password"]'
    assert _redact_secrets("password = cfg.get('pw')") == "password = cfg.get('pw')"


def test_security_model_is_rendered_and_redacted(tmp_path):
    root = _mkrepo(tmp_path)
    (root / "SECURITY.md").write_text("# Security model\nThe proxy sets X-Real-IP\nsk-abcdefghij1234567890\n", encoding="utf-8")
    text = render_context(build_context(root, DIFF, ["app.py"]))
    assert "## SECURITY MODEL" in text and "The proxy sets X-Real-IP" in text and "sk-abcdefghij" not in text


def test_security_model_in_docs_and_without_claude_md(tmp_path):
    root = _mkrepo(tmp_path)
    assert "## SECURITY MODEL" not in render_context(build_context(root, DIFF, ["app.py"]))
    (root / "CLAUDE.md").unlink()
    (root / "docs").mkdir()
    (root / "docs" / "SECURITY.md").write_text("the model in docs\n", encoding="utf-8")
    text = render_context(build_context(root, DIFF, ["app.py"]))
    assert "the model in docs" in text and "## PROJECT RULES" not in text


@pytest.mark.parametrize("unit", ["a", "a.", "A_", "PASSWORD", "a@b.", 'password="'])
def test_long_text_does_not_stall_the_redaction(unit):
    import time
    from mvur.context_builder import _redact_secrets
    t0 = time.time()
    _redact_secrets(unit * (60_000 // len(unit)))
    assert time.time() - t0 < 3
