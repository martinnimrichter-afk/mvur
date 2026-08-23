import subprocess
from pathlib import Path
import pytest
from mvur import gitops

def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init"); _git(r, "config", "user.email", "t@t"); _git(r, "config", "user.name", "t")
    (r / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(r, "add", "."); _git(r, "commit", "-m", "c1")
    return r

def test_resolve_range_explicit(repo):
    spec = gitops.resolve_range(str(repo), "HEAD~0..HEAD", dirty=False)
    assert spec.head == "HEAD"

def test_resolve_range_without_tag_raises_with_hint(repo):
    with pytest.raises(RuntimeError) as e:
        gitops.resolve_range(str(repo), None, dirty=False)
    assert "mvur/last" in str(e.value)  # hints how to create the tag

def test_resolve_range_malformed_explicit_raises(repo):
    with pytest.raises(ValueError) as e:
        gitops.resolve_range(str(repo), "HEAD", dirty=False)
    assert "base..head" in str(e.value)

def test_tag_default_and_advance(repo):
    _git(repo, "tag", gitops.TAG)
    (repo / "a.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "."); _git(repo, "commit", "-m", "c2")
    spec = gitops.resolve_range(str(repo), None, dirty=False)
    assert spec.base == gitops.TAG and spec.head == "HEAD"
    assert "a.py" in gitops.changed_files(str(repo), spec)
    assert "return 2" in gitops.get_diff(str(repo), spec)
    gitops.advance_tag(str(repo))
    spec2 = gitops.resolve_range(str(repo), None, dirty=False)
    assert gitops.changed_files(str(repo), spec2) == []  # tag at HEAD -> nothing new

def test_worktree_create_and_cleanup(repo):
    wt = gitops.make_worktree(str(repo), "HEAD")
    assert (wt / "a.py").exists()
    gitops.remove_worktree(str(repo), wt)
    assert not wt.exists()

def test_dirty_mode_uses_working_tree(repo):
    _git(repo, "tag", gitops.TAG)
    (repo / "a.py").write_text("def f():\n    return 99\n", encoding="utf-8")  # without a commit
    spec = gitops.resolve_range(str(repo), None, dirty=True)
    assert spec.dirty is True
    assert "return 99" in gitops.get_diff(str(repo), spec)


def test_dirty_mode_includes_untracked_files(repo):
    # U4: `git diff HEAD` never sees a never-added file, so a brand new
    # module would silently escape review. changed_files() must include it.
    (repo / "new_module.py").write_text("def new_thing():\n    return 1\n", encoding="utf-8")
    spec = gitops.resolve_range(str(repo), None, dirty=True)
    changed = gitops.changed_files(str(repo), spec)
    assert "new_module.py" in changed
    assert "new_module.py" in gitops.untracked_files(str(repo))
