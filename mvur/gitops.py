"""Git operations: range resolution (via mvur/last tag), worktree management,
diff/changed-files extraction. All git subprocess calls go through _run_git."""
from __future__ import annotations
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

TAG = "mvur/last"


@dataclass(frozen=True)
class RangeSpec:
    base: str
    head: str | None
    dirty: bool
    description: str


def _run_git(repo_path: str, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed in {repo_path!r}: {result.stderr.strip()}"
        )
    return result


def _tag_exists(repo_path: str) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "-q", "--verify", f"refs/tags/{TAG}"],
        cwd=repo_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.returncode == 0


def resolve_range(repo_path: str, explicit: str | None, dirty: bool) -> RangeSpec:
    if explicit is not None:
        if ".." not in explicit:
            raise ValueError(
                f"Explicit range must be in form 'base..head', got {explicit!r}"
            )
        base, _, head = explicit.partition("..")
        return RangeSpec(base=base, head=head, dirty=False, description=explicit)
    if dirty:
        return RangeSpec(base="HEAD", head=None, dirty=True, description="working tree vs HEAD")
    if not _tag_exists(repo_path):
        raise RuntimeError(
            f"Tag '{TAG}' not found in {repo_path!r}. "
            f"Create a baseline first: git tag {TAG} <commit>"
        )
    return RangeSpec(base=TAG, head="HEAD", dirty=False, description=f"{TAG}..HEAD")


def get_diff(repo_path: str, spec: RangeSpec) -> str:
    if spec.dirty:
        return _run_git(repo_path, "diff", spec.base).stdout
    return _run_git(repo_path, "diff", f"{spec.base}..{spec.head}").stdout


def untracked_files(repo_path: str) -> list[str]:
    """Files never added to git (no history at all), so `git diff` never
    sees them. Only meaningful in --dirty mode; a normal committed range
    has nothing untracked by definition."""
    out = _run_git(repo_path, "ls-files", "--others", "--exclude-standard").stdout
    return [line for line in out.splitlines() if line.strip()]


def changed_files(repo_path: str, spec: RangeSpec) -> list[str]:
    if spec.dirty:
        out = _run_git(repo_path, "diff", "--name-only", spec.base).stdout
        changed = [line for line in out.splitlines() if line.strip()]
        # U4: `git diff HEAD` never sees untracked (never-added) files, so a
        # brand new module would silently escape review with no warning.
        # Include them so they get inlined via the CHANGED FILES section.
        for path in untracked_files(repo_path):
            if path not in changed:
                changed.append(path)
        return changed
    out = _run_git(repo_path, "diff", "--name-only", f"{spec.base}..{spec.head}").stdout
    return [line for line in out.splitlines() if line.strip()]


def make_worktree(repo_path: str, head: str) -> Path:
    tmp_dir = tempfile.mkdtemp(prefix="mvur_wt_")
    _run_git(repo_path, "worktree", "add", "--detach", tmp_dir, head)
    return Path(tmp_dir)


def remove_worktree(repo_path: str, wt_path: Path) -> None:
    try:
        _run_git(repo_path, "worktree", "remove", "--force", str(wt_path))
    except RuntimeError:
        pass
    shutil.rmtree(wt_path, ignore_errors=True)


def advance_tag(repo_path: str) -> None:
    _run_git(repo_path, "tag", "-f", TAG, "HEAD")
