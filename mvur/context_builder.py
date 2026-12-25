"""Context bundle assembly for finder prompts, with a secrets filter.

Pure module: no API calls, no git subprocess calls. Diff text and the
changed-files list are passed in by the caller (see gitops); this module
only reads files under src_root and shapes them into a ContextBundle,
redacting anything that looks like a credential along the way.
"""
from __future__ import annotations
import re
from dataclasses import dataclass
from pathlib import Path

MAX_INLINE_LINES = 500
MAX_CALLER_FILES = 3
MAX_EXCERPT_LINES = 20

_EXCLUDE_DIR_RE = re.compile(r"(^|[\\/])(\.venv|venv|node_modules|__pycache__|\.git)([\\/]|$)")

# Symbol names introduced by an added line (`+def foo` / `+async def foo` /
# `+class Foo`).
_ADDED_DEF_RE = re.compile(r"^\+\s*(?:async\s+)?(?:def|class)\s+(\w+)")
# Symbol name from a hunk header's trailing context (`@@ ... @@ def handler`
# / `@@ ... @@ async def handler`).
_HUNK_HEADER_RE = re.compile(r"^@@[^@]*@@\s*(?:async\s+)?(?:def|class)\s+(\w+)")

_TEST_NAME_RE = re.compile(r"^test_.*\.py$|.*_test\.py$")

# (a) path patterns that must never be read into the bundle. Deliberately
# does NOT match bare "password"/"credential" substrings — those over-match
# legitimate auth code paths (e.g. app/auth/password_reset.py), which is
# exactly the code a security finder needs to see. Actual secret *values*
# are still caught by the content-level redaction below.
_SECRET_PATH_RE = re.compile(r"(\.env|secrets?[/\\]|\.pem$|\.key$)",
                              re.IGNORECASE)
# (b) content patterns that must be scrubbed wherever they appear.
_SECRET_CONTENT_RE = re.compile(
    r"(sk-[A-Za-z0-9-]{16,}|AKIA[A-Z0-9]{12,}|api[_-]?key\s*[:=]\s*\S{8,}|"
    r"Bearer\s+[A-Za-z0-9._-]{16,}|"
    r"ghp_[A-Za-z0-9]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AIza[A-Za-z0-9_-]{30,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    # a password as a string literal (password = "..."), not access to one
    # (password = vault["x"]) - the security finder has to see the latter
    r"(?:password|passwd|pwd)[\"']?\s*[:=]\s*[bfru]{0,2}(?:\"[^\"\n]{6,}\"|'[^'\n]{6,}')|"
    # an .env style line: DB_PASSWORD=value (upper case only, a keyword argument is code)
    r"(?-i:\b[A-Z0-9_]*(?:PASSWORD|PASSWD|PWD)=[^\s\"'$(){}\[\]]{6,})|"
    # "account@domain / password" in a comment or a docstring
    # (a space by the slash and a TLD, otherwise it is a URL: react@18.2.0/umd, git@host.com/org)
    r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:\s+/\s*|/\s+)[^\s)\]]{6,})",
    re.IGNORECASE
)
_REDACTED = "[REDACTED-SECRET]"

# `diff --git a/<path> b/<path>` section header (unified git diff format).
_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")


@dataclass(frozen=True)
class ContextBundle:
    diff: str
    files: dict[str, str]
    symbols: list[str]
    callers: dict[str, list[str]]
    tests: dict[str, str]
    project_rules: str | None
    security_model: str | None
    skipped: list[str]


def _is_secret_path(rel_path: str) -> bool:
    return bool(_SECRET_PATH_RE.search(rel_path))


def _redact_secrets(text: str) -> str:
    return _SECRET_CONTENT_RE.sub(_REDACTED, text)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _iter_py_files(src_root: Path):
    """Yield (absolute path, posix-style relative path) for every *.py file
    under src_root, skipping vendored/generated directories."""
    for path in sorted(src_root.rglob("*.py")):
        rel = path.relative_to(src_root).as_posix()
        if _EXCLUDE_DIR_RE.search(rel):
            continue
        yield path, rel


def _extract_symbols(diff: str) -> list[str]:
    symbols: list[str] = []
    seen: set[str] = set()
    for line in diff.splitlines():
        match = _ADDED_DEF_RE.match(line) or _HUNK_HEADER_RE.match(line)
        if match:
            name = match.group(1)
            if name not in seen:
                seen.add(name)
                symbols.append(name)
    return symbols


def _collect_files(src_root: Path, changed: list[str]) -> tuple[dict[str, str], list[str]]:
    files: dict[str, str] = {}
    skipped: list[str] = []
    for rel in changed:
        if _is_secret_path(rel):
            skipped.append(rel)
            continue
        full = src_root / rel
        if not full.is_file():
            continue
        text = _read_text(full)
        line_count = len(text.splitlines())
        if line_count <= MAX_INLINE_LINES:
            files[rel] = _redact_secrets(text)
        # Longer files are represented by their diff hunks only (already in diff).
    return files, skipped


def _find_callers(src_root: Path, symbols: list[str], changed: list[str]) -> dict[str, list[str]]:
    # Files already changed carry the symbol's own definition (they're in
    # `files`/`diff` already), so they don't count as genuine callers.
    if not symbols:
        return {}
    changed_set = {Path(rel).as_posix() for rel in changed}
    patterns = {symbol: re.compile(rf"\b{re.escape(symbol)}\b") for symbol in symbols}
    # Read each candidate file once and check it against every symbol,
    # rather than re-reading the whole tree once per symbol (was
    # O(symbols x files) I/O; this is O(files)).
    callers: dict[str, list[str]] = {}
    for path, rel in _iter_py_files(src_root):
        if rel in changed_set:
            continue
        remaining = [s for s in symbols if len(callers.get(s, [])) < MAX_CALLER_FILES]
        if not remaining:
            break  # every symbol already has its max callers; no more I/O needed
        lines = _read_text(path).splitlines()
        for symbol in remaining:
            hit_idx = next((i for i, line in enumerate(lines) if patterns[symbol].search(line)), None)
            if hit_idx is None:
                continue
            start = max(0, hit_idx - 2)
            excerpt = "\n".join(lines[start:start + MAX_EXCERPT_LINES])
            callers.setdefault(symbol, []).append(f"{rel}:{start + 1}\n{_redact_secrets(excerpt)}")
    return callers


def _module_names(changed: list[str]) -> list[str]:
    return [Path(rel).stem for rel in changed if Path(rel).suffix == ".py"]


def _find_tests(src_root: Path, changed: list[str]) -> dict[str, str]:
    modules = _module_names(changed)
    if not modules:
        return {}
    module_patterns = [re.compile(rf"\b{re.escape(mod)}\b") for mod in modules]
    tests: dict[str, str] = {}
    for path, rel in _iter_py_files(src_root):
        if not _TEST_NAME_RE.match(path.name):
            continue
        if _is_secret_path(rel):
            continue
        text = _read_text(path)
        if any(pat.search(text) for pat in module_patterns):
            tests[rel] = _redact_secrets(text)
    return tests


def _split_diff_sections(diff: str) -> list[str]:
    """Split unified diff text into per-file sections at `diff --git` headers.
    Any preamble before the first header (or a header-less diff) stays as its
    own leading section."""
    lines = diff.splitlines(keepends=True)
    sections: list[str] = []
    current: list[str] = []
    for line in lines:
        if line.startswith("diff --git "):
            if current:
                sections.append("".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        sections.append("".join(current))
    return sections


def _redact_diff_secret_paths(diff: str) -> tuple[str, list[str]]:
    """Drop entire `diff --git` sections whose path matches `_is_secret_path`
    before any content-level redaction runs, so secret-path hunks (e.g. a
    changed `.env` line) never reach the rendered context or the finder
    prompts. Returns the filtered diff text and the list of dropped paths."""
    kept: list[str] = []
    skipped: list[str] = []
    for section in _split_diff_sections(diff):
        header_line = section.splitlines()[0] if section else ""
        match = _DIFF_HEADER_RE.match(header_line)
        if match:
            path_a, path_b = match.group(1), match.group(2)
            if _is_secret_path(path_a) or _is_secret_path(path_b):
                skipped.append(path_b)
                continue
        kept.append(section)
    return "".join(kept), skipped


def _read_repo_doc(src_root: Path, *names: str) -> str | None:
    """The first existing document of `names` (relative to the repo root), redacted."""
    for name in names:
        path = src_root / name
        if path.is_file():
            return _redact_secrets(_read_text(path))
    return None


def build_context(src_root: Path, diff: str, changed: list[str]) -> ContextBundle:
    src_root = Path(src_root)
    files, skipped = _collect_files(src_root, changed)
    filtered_diff, diff_skipped = _redact_diff_secret_paths(diff)
    for path in diff_skipped:
        if path not in skipped:
            skipped.append(path)
    symbols = _extract_symbols(filtered_diff)
    return ContextBundle(
        diff=_redact_secrets(filtered_diff),
        files=files,
        symbols=symbols,
        callers=_find_callers(src_root, symbols, changed),
        tests=_find_tests(src_root, changed),
        project_rules=_read_repo_doc(src_root, "CLAUDE.md"),
        security_model=_read_repo_doc(src_root, "SECURITY.md", "docs/SECURITY.md"),
        skipped=skipped,
    )


def _render_file_block(path: str, text: str) -> str:
    return f"### {path}\n```\n{text}\n```"


def render_context(bundle: ContextBundle) -> str:
    parts: list[str] = []

    parts.append("## DIFF")
    parts.append(f"```diff\n{bundle.diff}\n```")

    parts.append("## CHANGED FILES")
    if bundle.files:
        parts.extend(_render_file_block(path, text) for path, text in bundle.files.items())
    else:
        parts.append("(no full files inlined; see diff hunks above)")
    if bundle.skipped:
        parts.append(f"(skipped as secrets: {', '.join(bundle.skipped)})")

    parts.append("## CALLERS")
    if bundle.callers:
        for symbol, excerpts in bundle.callers.items():
            parts.append(f"### {symbol}")
            parts.extend(f"```\n{excerpt}\n```" for excerpt in excerpts)
    else:
        parts.append("(none found)")

    parts.append("## TESTS")
    if bundle.tests:
        parts.extend(_render_file_block(path, text) for path, text in bundle.tests.items())
    else:
        parts.append("(none found)")

    if bundle.project_rules is not None:
        parts.append("## PROJECT RULES")
        parts.append(bundle.project_rules)

    if bundle.security_model is not None:
        parts.append("## SECURITY MODEL")
        parts.append(bundle.security_model)

    return "\n\n".join(parts)


def estimate_tokens(text: str) -> int:
    return len(text) // 4
