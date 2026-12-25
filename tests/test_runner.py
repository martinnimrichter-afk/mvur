import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from mvur import context_builder, finders, gitops, runner
from mvur.finders import CostCeilingExceeded

GOOD_JSONL = ('{"status":"probable","severity":"high","confidence":0.8,'
              '"category":"correctness","title":"t","path":"a.py","start_line":1,'
              '"end_line":1,"impact":"i","trigger":"tr","evidence":["a.py:1 x"]}')


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    (r / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(r, "add", ".")
    _git(r, "commit", "-m", "c1")
    _git(r, "tag", gitops.TAG)
    (r / "a.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    _git(r, "add", ".")
    _git(r, "commit", "-m", "c2")
    return r


@pytest.fixture
def base(tmp_path, repo, monkeypatch):
    b = tmp_path / "base"
    (b / "config").mkdir(parents=True)
    (b / "config" / "models.json").write_text(json.dumps({
        "cost_ceiling_usd": 2.0,
        "finders": [{
            "name": "deepseek-correctness", "provider": "deepseek",
            "base_url": "https://api.deepseek.com", "api_key_env": "DEEPSEEK_API_KEY",
            "key_file": "", "model": "deepseek-v4-pro",
            "dimension": "correctness", "max_output_tokens": 100,
            "price_in_per_m": 0.435, "price_out_per_m": 0.87, "enabled": True}]
    }), encoding="utf-8")
    (b / "config" / "repos.json").write_text(json.dumps({
        "repos": {"demorepo": {"path": str(repo), "verify_mode": "static",
                                "allow_commands": [], "verify_env": {}}}
    }), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-123")
    return b


def test_full_run_writes_outputs_and_eval_log(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 0

    out_dirs = list((base / "out").iterdir())
    assert len(out_dirs) == 1
    out_dir = out_dirs[0]
    assert (out_dir / "findings.jsonl").exists()
    assert (out_dir / "context.md").exists()
    assert (out_dir / "run_meta.json").exists()

    findings_lines = (out_dir / "findings.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(findings_lines) == 1
    finding = json.loads(findings_lines[0])
    assert finding["finder"] == "deepseek-correctness"

    run_meta = json.loads((out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert run_meta["repo"] == "demorepo"
    assert run_meta["finders"]["deepseek-correctness"]["findings_count"] == 1
    assert run_meta["total_cost_usd"] > 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 1
    entry = json.loads(eval_lines[0])
    assert entry["judge"] is None
    assert entry["total_cost_usd"] > 0
    assert entry["repo"] == "demorepo"


def test_worktree_cleaned_up_on_success(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))
    tmp_root = Path(tempfile.gettempdir())
    before = {p.name for p in tmp_root.glob("mvur_wt_*")}

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 0

    after = {p.name for p in tmp_root.glob("mvur_wt_*")}
    assert after == before


def test_worktree_cleaned_up_when_build_context_raises(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    def boom(src_root, diff, changed):
        raise RuntimeError("boom")

    monkeypatch.setattr(context_builder, "build_context", boom)
    tmp_root = Path(tempfile.gettempdir())
    before = {p.name for p in tmp_root.glob("mvur_wt_*")}

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 3

    after = {p.name for p in tmp_root.glob("mvur_wt_*")}
    assert after == before


def test_unknown_repo_returns_3(base):
    rc = runner.run(["nope", "--base-dir", str(base)])
    assert rc == 3


def test_malformed_range_returns_3(base):
    rc = runner.run(["demorepo", "--range", "HEAD", "--base-dir", str(base)])
    assert rc == 3


def test_diff_guard_returns_3(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))
    big_diff = "\n".join("+x" for _ in range(9000))
    monkeypatch.setattr(gitops, "get_diff", lambda repo_path, spec: big_diff)

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 3


def test_cost_ceiling_returns_4(base, monkeypatch):
    # N1: exit 2 collides with argparse's own usage-error exit code, so a
    # typo'd flag could be mistaken for CostCeilingExceeded. Use 4 instead.
    def raiser(cfg, context_text, prompts_dir):
        raise CostCeilingExceeded("estimated cost $99 exceeds ceiling $2")

    monkeypatch.setattr(finders, "run_finders", raiser)

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 4


def test_advance_tag_and_judge_json(base, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 0

    rc2 = runner.run(["demorepo", "--base-dir", str(base), "--advance-tag"])
    assert rc2 == 0

    # Tag now at HEAD; a second normal run should still succeed even with
    # nothing new changed.
    rc3 = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc3 == 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 2

    judge_file = base / "judge.json"
    judge_file.write_text(json.dumps({
        "verdicts": {"deepseek-correctness-001": "confirmed"},
        "confirmed": 1, "disproved": 0, "needs_verification": 0,
    }), encoding="utf-8")

    rc4 = runner.run(["demorepo", "--base-dir", str(base), "--advance-tag",
                       "--judge-json", str(judge_file)])
    assert rc4 == 0

    eval_lines = (base / "eval_log.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(eval_lines) == 2  # advance-tag mode does not append a new run
    last_entry = json.loads(eval_lines[-1])
    assert last_entry["judge"]["confirmed"] == 1
    assert not (base / "eval_log.jsonl.tmp").exists()


def test_back_to_back_runs_get_distinct_out_dirs(base, monkeypatch):
    # N3: two runs within the same wall-clock second must not collide on
    # the output directory name (microsecond resolution added to the ts).
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    rc1 = runner.run(["demorepo", "--base-dir", str(base)])
    rc2 = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc1 == 0 and rc2 == 0

    out_dirs = list((base / "out").iterdir())
    assert len(out_dirs) == 2


def test_dirty_run_includes_untracked_file_and_warns(base, repo, monkeypatch, capsys):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))
    (repo / "new_module.py").write_text("def new_thing():\n    return 1\n", encoding="utf-8")

    rc = runner.run(["demorepo", "--base-dir", str(base), "--dirty"])
    assert rc == 0

    captured = capsys.readouterr()
    assert "new_module.py" in captured.out
    assert "Warning" in captured.out

    out_dirs = list((base / "out").iterdir())
    context_text = (out_dirs[0] / "context.md").read_text(encoding="utf-8")
    assert "new_module.py" in context_text
    assert "new_thing" in context_text


def test_judge_json_with_corrupted_eval_log_returns_3_and_leaves_file_untouched(base, repo, monkeypatch):
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    rc = runner.run(["demorepo", "--base-dir", str(base)])
    assert rc == 0

    # U3: capture the tag's commit before the failing advance-tag attempt,
    # so we can assert below that it was never moved.
    tag_sha_before = subprocess.run(
        ["git", "rev-parse", gitops.TAG], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()

    eval_log_path = base / "eval_log.jsonl"
    corrupted = eval_log_path.read_text(encoding="utf-8") + "{not valid json\n"
    eval_log_path.write_text(corrupted, encoding="utf-8")

    judge_file = base / "judge.json"
    judge_file.write_text(json.dumps({
        "verdicts": {}, "confirmed": 0, "disproved": 0, "needs_verification": 0,
    }), encoding="utf-8")

    rc2 = runner.run(["demorepo", "--base-dir", str(base), "--advance-tag",
                       "--judge-json", str(judge_file)])
    assert rc2 == 3

    # File must be left exactly as it was (no truncation, no partial rewrite).
    assert eval_log_path.read_text(encoding="utf-8") == corrupted
    assert not (base / "eval_log.jsonl.tmp").exists()

    # U3: tag must NOT have moved — judge write failed, so the tag stays at
    # its previous commit rather than silently skipping the reviewed range
    # on the next run.
    tag_sha_after = subprocess.run(
        ["git", "rev-parse", gitops.TAG], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert tag_sha_after == tag_sha_before


def test_security_flag_runs_opt_in_finders_and_skips_are_recorded(base, monkeypatch, capsys):
    p = base / "config" / "models.json"
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw["finders"].append({**raw["finders"][0], "name": "expensive", "opt_in": True})
    raw["finders"][0]["context_tokens"] = 200            # too small for any prompt
    p.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(finders, "_call_model", lambda fc, system, user: (GOOD_JSONL, 100, 50))

    def run(*flags):
        out = base / ("out-" + "-".join(["x", *flags]))
        assert runner.run(["demorepo", "--base-dir", str(base), "--out", str(out), *flags]) == 0
        meta = json.loads(next(out.rglob("run_meta.json")).read_text(encoding="utf-8"))
        return meta["finders"]

    plain = run()
    assert set(plain) == {"deepseek-correctness"}
    assert "context 200" in plain["deepseek-correctness"]["skipped"] and not plain["deepseek-correctness"]["failed"]
    assert "SKIPPED" in capsys.readouterr().out
    secured = run("--security")
    assert set(secured) == {"deepseek-correctness", "expensive"} and secured["expensive"]["skipped"] == ""
    last = json.loads((base / "eval_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert [last["finders"][n]["skipped"] for n in ("deepseek-correctness", "expensive")] == [True, False]
