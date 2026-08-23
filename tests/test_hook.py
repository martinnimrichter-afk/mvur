"""The merge-reminder hook warns (stderr) on `git merge` in a registered repo
with unreviewed commits, and stays silent elsewhere. It must never block (exit 0)."""
import json
import os
import subprocess
import sys
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "mvur_merge_reminder.py"


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   check=True, capture_output=True)


def _make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, "tag", "mvur/last", "HEAD")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "new work")
    return repo


def _run_hook(tmp_path, repo, command):
    home = tmp_path / "mvur_home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "repos.json").write_text(
        json.dumps({"repos": {"demo": {"path": str(repo)}}}), encoding="utf-8")
    env = {**os.environ, "MVUR_HOME": str(home)}
    return subprocess.run([sys.executable, str(HOOK)],
                          input=json.dumps({"tool_input": {"command": command}}),
                          capture_output=True, text=True, env=env, cwd=str(repo))


def test_warns_on_merge_with_unreviewed_commits(tmp_path):
    r = _run_hook(tmp_path, _make_repo(tmp_path), "git merge feature")
    assert r.returncode == 0
    assert "MVUR" in r.stderr and "1 commit" in r.stderr


def test_silent_for_unrelated_command(tmp_path):
    r = _run_hook(tmp_path, _make_repo(tmp_path), "ls -la")
    assert r.returncode == 0 and r.stderr == ""
