"""End-to-end scenario test: a planted IDOR bug across two commits, run
through the full runner pipeline (config -> git range -> worktree ->
context -> finders -> output files -> eval log), with two finder
dimensions (security, correctness) exercising the multi-finder flow.

Distinct from test_runner.py's unit-ish integration tests: this file
follows one continuous story (baseline commit -> vulnerable commit ->
first run -> unchanged second run -> --advance-tag -> empty-diff third
run) the way an operator would actually use mvur day to day.
"""
import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from mvur import finders, gitops, runner

# --- Fixture repo content -------------------------------------------------
#
# Commit 1 (tagged mvur/last): notes() looks up the case with an
# owner_id filter, so a user can only ever fetch their own case.
# Commit 2: the owner filter is silently dropped from the lookup --
# a classic IDOR. Only that one line changes, so its line number is
# identical between both versions; we compute it from the shared list
# instead of hardcoding it, so the assertions can't drift from the
# fixture.

IDOR_LINE_TEXT = "    case = get_case(case_id, owner_id=current_user.id)"
VULNERABLE_LINE_TEXT = "    case = get_case(case_id)"

ROUTES_V1_LINES = [
    "class NotFound(Exception):",
    "    pass",
    "",
    "",
    "def get_case(case_id, owner_id=None):",
    "    ...",
    "",
    "",
    "def list_notes(case_id):",
    "    ...",
    "",
    "",
    "def notes(case_id, current_user):",
    IDOR_LINE_TEXT,
    "    if case is None:",
    "        raise NotFound()",
    "    return list_notes(case.id)",
    "",
]
IDOR_LINE_NO = ROUTES_V1_LINES.index(IDOR_LINE_TEXT) + 1

ROUTES_V2_LINES = [
    VULNERABLE_LINE_TEXT if line == IDOR_LINE_TEXT else line
    for line in ROUTES_V1_LINES
]


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "e2e_repo_src"
    r.mkdir()
    _git(r, "init")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")

    app_dir = r / "app"
    app_dir.mkdir()
    (app_dir / "routes.py").write_text("\n".join(ROUTES_V1_LINES), encoding="utf-8")
    _git(r, "add", ".")
    _git(r, "commit", "-m", "notes: owner-filtered case lookup")
    _git(r, "tag", gitops.TAG)

    (app_dir / "routes.py").write_text("\n".join(ROUTES_V2_LINES), encoding="utf-8")
    _git(r, "add", ".")
    _git(r, "commit", "-m", "notes: simplify case lookup")  # the planted IDOR
    return r


@pytest.fixture
def base(tmp_path, repo, monkeypatch):
    b = tmp_path / "base"
    (b / "config").mkdir(parents=True)
    (b / "config" / "models.json").write_text(json.dumps({
        "cost_ceiling_usd": 2.0,
        "finders": [
            {
                "name": "sec-finder", "provider": "anthropic",
                "base_url": "https://api.anthropic.com", "api_key_env": "E2E_SEC_KEY",
                "key_file": "", "model": "claude-sec", "dimension": "security",
                "max_output_tokens": 100, "price_in_per_m": 3.0, "price_out_per_m": 15.0,
                "enabled": True,
            },
            {
                "name": "correctness-finder", "provider": "deepseek",
                "base_url": "https://api.deepseek.com", "api_key_env": "E2E_CORRECTNESS_KEY",
                "key_file": "", "model": "deepseek-v4", "dimension": "correctness",
                "max_output_tokens": 100, "price_in_per_m": 0.435, "price_out_per_m": 0.87,
                "enabled": True,
            },
        ],
    }), encoding="utf-8")
    (b / "config" / "repos.json").write_text(json.dumps({
        "repos": {"e2e_repo": {"path": str(repo), "verify_mode": "static",
                                "allow_commands": [], "verify_env": {}}}
    }), encoding="utf-8")
    monkeypatch.setenv("E2E_SEC_KEY", "sk-test-sec")
    monkeypatch.setenv("E2E_CORRECTNESS_KEY", "sk-test-correctness")
    return b


def _idor_finding_jsonl() -> str:
    finding = {
        "status": "probable", "severity": "high", "confidence": 0.9,
        "category": "authorization",
        "title": "IDOR: owner filter dropped from case lookup in notes()",
        "path": "app/routes.py",
        "start_line": IDOR_LINE_NO, "end_line": IDOR_LINE_NO,
        "impact": ("Any authenticated user can read another user's case notes "
                   "by supplying an arbitrary case_id; ownership is never checked."),
        "trigger": "GET notes for a case_id that does not belong to current_user",
        "evidence": [
            f"app/routes.py:{IDOR_LINE_NO} case = get_case(case_id)  "
            "-- previously get_case(case_id, owner_id=current_user.id); "
            "the owner_id filter was removed",
        ],
    }
    return json.dumps(finding) + "\n"


def _fake_call_model(finder_cfg, system, user):
    """Stand-in for the real API call. Behaves like a real reviewer would:
    the security finder only flags the IDOR when the diff it was given
    actually contains the line that dropped the owner filter (i.e. it
    reacts to content, not to a fixed script); the correctness finder
    never has anything to say about this diff. Both "no findings" and
    "found it" responses still report token usage, since a real call
    costs money either way."""
    diff_shows_dropped_filter = f"-{IDOR_LINE_TEXT}" in user
    if finder_cfg.dimension == "security":
        if diff_shows_dropped_filter:
            return _idor_finding_jsonl(), 500, 120
        return "", 400, 0
    if finder_cfg.dimension == "correctness":
        return "", 400, 0
    raise AssertionError(f"unexpected finder dimension: {finder_cfg.dimension!r}")


def test_e2e_planted_idor_full_pipeline(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", _fake_call_model)
    tmp_root = Path(tempfile.gettempdir())
    worktrees_before = {p.name for p in tmp_root.glob("mvur_wt_*")}

    # --- Run 1: mvur/last..HEAD carries the planted IDOR -------------
    rc1 = runner.run(["e2e_repo", "--base-dir", str(base)])
    assert rc1 == 0

    out_dirs = list((base / "out").iterdir())
    assert len(out_dirs) == 1
    out_dir = out_dirs[0]
    assert (out_dir / "findings.jsonl").exists()

    findings_lines = (out_dir / "findings.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(findings_lines) == 1
    finding = json.loads(findings_lines[0])
    assert finding["path"] == "app/routes.py"
    assert finding["start_line"] == IDOR_LINE_NO
    assert finding["category"] == "authorization"
    assert finding["severity"] == "high"
    assert finding["finder"] == "sec-finder"

    run_meta = json.loads((out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert run_meta["finders"]["sec-finder"]["findings_count"] == 1
    assert run_meta["finders"]["correctness-finder"]["findings_count"] == 0
    assert run_meta["total_cost_usd"] > 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 1
    entry1 = json.loads(eval_lines[0])
    assert entry1["judge"] is None
    assert entry1["repo"] == "e2e_repo"

    # --- Tag has NOT moved: a second normal run sees the same diff and
    # reports the same finding again. ---------------------------------
    rc2 = runner.run(["e2e_repo", "--base-dir", str(base)])
    assert rc2 == 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 2
    entry2 = json.loads(eval_lines[1])
    assert entry2["finders"]["sec-finder"]["findings"] == 1
    assert entry2["finders"]["correctness-finder"]["findings"] == 0

    for out_dir in (base / "out").iterdir():
        lines = (out_dir / "findings.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        repeated_finding = json.loads(lines[0])
        assert repeated_finding["start_line"] == IDOR_LINE_NO

    # --- --advance-tag moves mvur/last to HEAD; it does not itself
    # append to eval_log (that only happens for a normal review run). --
    rc_advance = runner.run(["e2e_repo", "--advance-tag", "--base-dir", str(base)])
    assert rc_advance == 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 2  # unchanged by --advance-tag alone

    # --- Run 3: tag == HEAD now, so the diff is empty. The mocked
    # security finder (like a real one) has nothing to react to and
    # reports no findings; run still completes with exit 0. ----------
    dirs_before_run3 = {p.name for p in (base / "out").iterdir()}
    rc3 = runner.run(["e2e_repo", "--base-dir", str(base)])
    assert rc3 == 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 3
    entry3 = json.loads(eval_lines[2])
    assert entry3["finders"]["sec-finder"]["findings"] == 0
    assert entry3["finders"]["correctness-finder"]["findings"] == 0

    dirs_after_run3 = {p.name for p in (base / "out").iterdir()}
    new_dirs = dirs_after_run3 - dirs_before_run3
    # Same-second timestamp collisions with run 1/2 are possible (out dir
    # name has 1s resolution); either way, whichever directory run 3
    # wrote into must now show an empty diff's worth of findings: none.
    run3_dir_name = new_dirs.pop() if new_dirs else sorted(dirs_after_run3)[-1]
    run3_out_dir = base / "out" / run3_dir_name
    findings_content = (run3_out_dir / "findings.jsonl").read_text(encoding="utf-8")
    assert findings_content.strip() == ""

    run3_meta = json.loads((run3_out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert run3_meta["finders"]["sec-finder"]["findings_count"] == 0
    assert run3_meta["finders"]["correctness-finder"]["findings_count"] == 0
    assert run3_meta["range"] == f"{gitops.TAG}..HEAD"

    # --- No leftover worktrees from any of the three runs. -----------
    worktrees_after = {p.name for p in tmp_root.glob("mvur_wt_*")}
    assert worktrees_after == worktrees_before
