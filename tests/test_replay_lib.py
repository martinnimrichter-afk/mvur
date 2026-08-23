"""Tests for the bug-replay eval (eval/replay_lib.py) — git parsing and scoring, no network."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import replay_lib as rl  # noqa: E402


# ---------- fix selection ----------

def test_numstat_skips_binaries_and_normalizes_paths():
    rows = rl.parse_numstat("3\t1\tsrc\\a.py\n-\t-\timg.png\n0\t2\tdocs/x.md\n")
    assert [(r.added, r.deleted, r.path) for r in rows] == [(3, 1, "src/a.py"), (0, 2, "docs/x.md")]


def test_fix_usable_only_small_source_fix_with_deletions():
    ok, _, files = rl.fix_is_usable(rl.parse_numstat("2\t1\tpkg/core.py\n5\t0\ttests/test_core.py\n"), "python")
    assert ok and files == ["pkg/core.py"]
    assert not rl.fix_is_usable(rl.parse_numstat("4\t0\tpkg/core.py\n"), "python")[0]        # only added lines
    assert not rl.fix_is_usable(rl.parse_numstat("1\t1\tdocs/readme.md\n"), "python")[0]      # no source file
    assert not rl.fix_is_usable(rl.parse_numstat("60\t40\tpkg/core.py\n"), "python")[0]       # too large
    big = "".join(f"1\t1\tpkg/m{i}.py\n" for i in range(4))
    assert not rl.fix_is_usable(rl.parse_numstat(big), "python")[0]                          # too many files


def test_subject_is_fix_only_real_fixes():
    assert rl.subject_is_fix("fix(nginx): off-by-one") and rl.subject_is_fix("feat: Fix restore issue")
    assert rl.subject_is_fix("Fix stale separator records")
    assert not rl.subject_is_fix("chore: update mpv-prism")            # 'fix' only in the commit body
    assert not rl.subject_is_fix("test: cover routing (fixes #969)")   # test commit
    assert not rl.subject_is_fix("docs: fix typo")


def test_tests_and_docs_are_not_source():
    assert rl.is_test_path("tests/test_x.py") and rl.is_test_path("src/foo_test.go")
    assert rl.is_test_path("crates/x/src/provider_catalog_tests.rs")
    assert rl.is_test_path("web/Button.test.tsx") and not rl.is_test_path("src/contest.py")
    assert not rl.is_source_file("examples/demo.py", "python")
    assert rl.is_source_file("src/app/auth.py", "python")


def test_detect_language():
    assert rl.detect_language([f"a{i}.py" for i in range(12)] + ["x.ts"]) == "python"
    assert rl.detect_language(["a.py", "b.md"]) is None


def test_removed_old_lines_from_u0_diff():
    diff = (
        "diff --git a/pkg/core.py b/pkg/core.py\n--- a/pkg/core.py\n+++ b/pkg/core.py\n"
        "@@ -10,2 +10,1 @@ def f():\n-    x = 1\n-    y = 2\n+    x = y = 1\n"
        "@@ -30 +29 @@\n-    return a/b\n+    return a/b if b else 0\n"
        "diff --git a/new.py b/new.py\n--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+print(1)\n"
    )
    assert rl.removed_old_lines(diff) == {"pkg/core.py": [10, 11, 30]}


# ---------- blame ----------

PORCELAIN = (
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa 7 10 2\nauthor A\nfilename old/core.py\n\tx = 1\n"
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa 8 11\n\ty = 2\n"
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb 30 30 1\nauthor B\nfilename pkg/core.py\n\treturn a/b\n"
)


def test_parse_blame_porcelain_keeps_filename_for_repeated_commit():
    lines = rl.parse_blame_porcelain(PORCELAIN)
    assert [(b.sha[0], b.orig_line, b.final_line, b.filename) for b in lines] == [
        ("a", 7, 10, "old/core.py"), ("a", 8, 11, "old/core.py"), ("b", 30, 30, "pkg/core.py")]


def test_dominant_intro_picks_majority_or_nothing():
    lines = rl.parse_blame_porcelain(PORCELAIN)
    sha, mine = rl.dominant_intro(lines)
    assert sha.startswith("a") and len(mine) == 2
    assert rl.dominant_intro(lines[1:]) is None          # 1:1 = scattered
    assert rl.dominant_intro([]) is None


# ---------- scoring ----------

T = [rl.Target("pkg/core.py", (7, 8))]


def _f(finder, path, start, end=None, severity="medium", confidence=0.8):
    return {"finder": finder, "path": path, "start_line": start, "end_line": end or start,
            "severity": severity, "confidence": confidence}


def test_placeholder_found_nothing_is_not_a_finding():
    nothing = _f("grok", "pkg/core.py", 7, severity="info", confidence=0.0)
    assert not rl.is_real_finding(nothing) and rl.is_real_finding(_f("x", "a.py", 1))
    assert not rl.is_real_finding(_f("x", "a.py", 1, confidence=0.2))
    s = rl.score_case("c1", [nothing], T, ["grok"])
    assert s.per_finder["grok"] == {"findings": 0, "hit_line": False, "hit_file": False, "hit_top": False,
                                    "off_target": 0, "cost_usd": 0.0, "failed": False}


def test_classify_finding_line_file_miss():
    assert rl.classify_finding(_f("x", "pkg\\core.py", 9), T) == "line"      # within ±5 tolerance
    assert rl.classify_finding(_f("x", "pkg/core.py", 40), T) == "file"
    assert rl.classify_finding(_f("x", "other.py", 7), T) == "miss"
    assert rl.classify_finding(_f("x", "pkg/core.py", 1, 3), T) == "line"    # range 1-3 reaches 7-5=2


def test_score_case_and_aggregate():
    findings = [_f("gpt", "pkg/core.py", 8), _f("gpt", "other.py", 1),
                _f("grok", "pkg/core.py", 90), _f("ds", "x.py", 1)]
    meta = {"finders": {"gpt": {"cost_usd": 0.2}, "grok": {"cost_usd": 0.3},
                        "ds": {"cost_usd": 0.01}, "glm": {"cost_usd": 0.0, "failed": True}}}
    s = rl.score_case("c1", findings, T, ["gpt", "grok", "ds", "glm"], meta)
    assert s.per_finder["gpt"] == {"findings": 2, "hit_line": True, "hit_file": True, "hit_top": True,
                                   "off_target": 1, "cost_usd": 0.2, "failed": False}
    assert s.per_finder["grok"]["hit_file"] and not s.per_finder["grok"]["hit_line"]
    assert s.per_finder["glm"]["failed"] and s.hit_any_line
    agg = rl.aggregate([s])
    assert agg["gpt"]["recall_line"] == 1.0 and agg["gpt"]["cost_per_hit"] == 0.2
    assert agg["glm"]["cases"] == 0 and agg["glm"]["failed"] == 1 and agg["glm"]["recall_line"] is None
    assert agg["ENSEMBLE"]["hits_line"] == 1 and agg["ENSEMBLE"]["cost_usd"] == 0.51


def test_report_renders():
    s = rl.score_case("c1", [_f("gpt", "pkg/core.py", 8)], T, ["gpt"], {"finders": {"gpt": {"cost_usd": 0.1}}})
    md = rl.render_report(rl.aggregate([s]), [s], {"c1": {"repo": "o/r", "fix_subject": "fix: div by zero"}})
    assert "| gpt | 1 |" in md and "✅" in md and "fix: div by zero" in md


def test_report_headers_are_english():
    text = rl.render_report({}, [], {})
    assert "| finder | cases | recall@top5 | recall (line) | recall (file) | findings/case | precision | off-target | cost $ | $/hit |" in text
    assert "## Cases" in text


def test_shotgun_hits_the_line_but_not_top5():
    """DeepSeek: 74 low/0.5 findings in one file — one of them hits. recall@top5 doesn't
    count it unless the hit is among the 5 strongest (severity, confidence)."""
    spam = [_f("ds", "pkg/core.py", 100 + i, severity="low", confidence=0.5) for i in range(20)]
    hit = _f("ds", "pkg/core.py", 8, severity="low", confidence=0.5)
    strong = [_f("ds", "pkg/core.py", 300 + i, severity="high", confidence=0.9) for i in range(5)]
    s = rl.score_case("c1", spam + [hit] + strong, T, ["ds"])
    assert s.per_finder["ds"]["hit_line"] and not s.per_finder["ds"]["hit_top"]
    agg = rl.aggregate([s])
    assert agg["ds"]["recall_top"] == 0.0 and agg["ds"]["precision"] == round(1 / 26, 3)
    assert agg["ds"]["findings_per_case"] == 26.0
    # when the hit is strong, it makes it into the top5
    s2 = rl.score_case("c2", spam + [_f("ds", "pkg/core.py", 8, severity="high", confidence=0.95)], T, ["ds"])
    assert s2.per_finder["ds"]["hit_top"]


def test_norm_path_keeps_leading_dot_directory():
    """lstrip('./') would eat the dot of `.github/` too — only a literal './' prefix goes."""
    assert rl.norm_path(".github/x") == ".github/x"
    assert rl.norm_path("./pkg/core.py") == "pkg/core.py"


def test_blocker_outranks_critical():
    """`blocker` is the top severity in the schema — it must rank above `critical`."""
    blocker = _f("ds", "pkg/core.py", 8, severity="blocker", confidence=0.5)
    critical = _f("ds", "pkg/core.py", 900, severity="critical", confidence=0.9)
    assert rl._strength(blocker) > rl._strength(critical)
    # the blocker hit must survive the top-5 cut against five criticals
    spam = [_f("ds", "pkg/core.py", 900 + i, severity="critical", confidence=0.9) for i in range(5)]
    s = rl.score_case("c1", spam + [blocker], T, ["ds"])
    assert s.per_finder["ds"]["hit_top"]
