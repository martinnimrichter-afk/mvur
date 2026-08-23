"""The merge-reminder hook prints a reminder on STDOUT as Claude Code JSON
(`{"systemMessage": ...}`) for `git merge`/`git push ... main` in a registered repo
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


def _run_hook(tmp_path, repo, command, repos=None):
    home = tmp_path / "mvur_home"
    (home / "config").mkdir(parents=True)
    (home / "config" / "repos.json").write_text(
        json.dumps({"repos": repos if repos is not None else {"demo": {"path": str(repo)}}}),
        encoding="utf-8")
    env = {**os.environ, "MVUR_HOME": str(home)}
    return subprocess.run([sys.executable, str(HOOK)],
                          input=json.dumps({"tool_input": {"command": command}}),
                          capture_output=True, text=True, env=env, cwd=str(repo))


def _message(result):
    """Claude Code only shows the hook output when it is JSON on STDOUT."""
    return json.loads(result.stdout)["systemMessage"]


def test_warns_on_merge_with_unreviewed_commits(tmp_path):
    r = _run_hook(tmp_path, _make_repo(tmp_path), "git merge feature")
    assert r.returncode == 0
    msg = _message(r)
    assert "MVUR" in msg and "1 commit" in msg


def test_warns_on_push_to_main(tmp_path):
    r = _run_hook(tmp_path, _make_repo(tmp_path), "git push origin main")
    assert r.returncode == 0
    assert "MVUR" in _message(r)


def test_silent_for_unrelated_command(tmp_path):
    r = _run_hook(tmp_path, _make_repo(tmp_path), "ls -la")
    assert r.returncode == 0 and r.stdout == ""


def test_silent_for_push_of_branch_containing_main_substring(tmp_path):
    """`domain-fix` contains 'main' as a substring — a bare `in` check misfires."""
    r = _run_hook(tmp_path, _make_repo(tmp_path), "git push origin domain-fix")
    assert r.returncode == 0 and r.stdout == ""


def test_silent_for_git_merge_base(tmp_path):
    """`git merge-base` is not a merge."""
    r = _run_hook(tmp_path, _make_repo(tmp_path), "git merge-base HEAD x")
    assert r.returncode == 0 and r.stdout == ""


def test_malformed_repo_entry_does_not_silence_the_reminder(tmp_path):
    """A repos.json entry without `path` (listed first) must be skipped, not
    abort the whole lookup."""
    repo = _make_repo(tmp_path)
    repos = {"broken": {"verify_mode": "static"}, "demo": {"path": str(repo)}}
    r = _run_hook(tmp_path, repo, "git merge feature", repos=repos)
    assert r.returncode == 0
    assert "MVUR" in _message(r) and "demo" in _message(r)
