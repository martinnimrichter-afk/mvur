#!/usr/bin/env python
"""Claude Code PreToolUse hook: remind about an MVUR review before merging/pushing to main.

Never blocks (always exit 0). Fires on every Bash command; reacts only when the
command looks like a merge/push to main AND the current git repo is registered in
$MVUR_HOME/config/repos.json AND it has commits after the `mvur/last` tag.

The reminder goes to STDOUT as JSON (`{"systemMessage": "..."}`) — that is the
channel Claude Code renders for a non-blocking hook; anything on stderr of an
exit-0 hook is dropped.

MVUR is a review gate in front of merging a feature branch into main: the skill
is the "how" (`/mvur <repo>`), this hook is the reminder so it does not get
forgotten, and your project workflow rules are the "when".

Register in .claude/settings.json (use `python3` on POSIX):
  {"hooks": {"PreToolUse": [{"matcher": "Bash",
     "hooks": [{"type": "command", "command": "python /path/to/mvur/hooks/mvur_merge_reminder.py"}]}]}}
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

MVUR_HOME = Path(os.environ.get("MVUR_HOME") or Path(__file__).resolve().parent.parent)
REPOS_JSON = MVUR_HOME / "config" / "repos.json"

# `git merge` but not `git merge-base`/`git merge-tree`; for a push, `main`/
# `master` must be a whole token — a branch named `domain-fix` contains "main".
_MERGE_RE = re.compile(r"\bgit\s+merge\b(?!-)")
_PUSH_RE = re.compile(r"\bgit\s+push\b")
_MAIN_TOKEN_RE = re.compile(r"(^|\s)(main|master)(\s|$)")


def _remind(message: str) -> None:
    print(json.dumps({"systemMessage": message}, ensure_ascii=False))


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0  # without valid input, do nothing
    cmd = ((data.get("tool_input") or {}).get("command") or "").lower()
    is_merge = bool(_MERGE_RE.search(cmd))
    is_push = bool(_PUSH_RE.search(cmd)) and bool(_MAIN_TOKEN_RE.search(cmd))
    if not (is_merge or is_push):
        return 0
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        if not root:
            return 0
        root_norm = str(Path(root).resolve()).lower()
        repos = json.loads(REPOS_JSON.read_text(encoding="utf-8")).get("repos", {})
        # A malformed entry (no `path`) must be skipped, not abort the lookup —
        # otherwise one bad line silences the reminder for every repo.
        name = next((n for n, r in repos.items()
                     if r.get("path") and str(Path(r["path"]).resolve()).lower() == root_norm), None)
        if not name:
            return 0  # repo is not managed by MVUR
        tag = subprocess.run(["git", "-C", root, "rev-parse", "-q", "--verify", "mvur/last"],
                             capture_output=True, text=True, timeout=5)
        if tag.returncode != 0:
            _remind(f"MVUR: repo '{name}' has no mvur/last tag - never reviewed. "
                    f"Consider `/mvur {name}` before merging.")
            return 0
        count = subprocess.run(["git", "-C", root, "rev-list", "--count", "mvur/last..HEAD"],
                               capture_output=True, text=True, timeout=5).stdout.strip()
        if count and count != "0":
            _remind(f"MVUR: repo '{name}' has {count} commit(s) since the last MVUR review "
                    f"(mvur/last..HEAD). Consider `/mvur {name}` before merging to main.")
    except Exception:
        return 0  # a hook must never break the tool call
    return 0


if __name__ == "__main__":
    sys.exit(main())
