#!/usr/bin/env python
"""Claude Code PreToolUse hook: remind about an MVUR review before merging/pushing to main.

Never blocks (always exit 0). Fires on every Bash command; reacts only when the
command looks like a merge/push to main AND the current git repo is registered in
$MVUR_HOME/config/repos.json AND it has commits after the `mvur/last` tag.

MVUR is a review gate in front of merging a feature branch into main: the skill
is the "how" (`/mvur <repo>`), this hook is the reminder so it does not get
forgotten, and your project workflow rules are the "when".

Register in .claude/settings.json:
  {"hooks": {"PreToolUse": [{"matcher": "Bash",
     "hooks": [{"type": "command", "command": "python /path/to/mvur/hooks/mvur_merge_reminder.py"}]}]}}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

MVUR_HOME = Path(os.environ.get("MVUR_HOME") or Path(__file__).resolve().parent.parent)
REPOS_JSON = MVUR_HOME / "config" / "repos.json"


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0  # without valid input, do nothing
    cmd = ((data.get("tool_input") or {}).get("command") or "").lower()
    is_merge = "git merge" in cmd
    is_push = "git push" in cmd and ("main" in cmd or "master" in cmd)
    if not (is_merge or is_push):
        return 0
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        if not root:
            return 0
        root_norm = str(Path(root).resolve()).lower()
        repos = json.loads(REPOS_JSON.read_text(encoding="utf-8")).get("repos", {})
        name = next((n for n, r in repos.items()
                     if str(Path(r["path"]).resolve()).lower() == root_norm), None)
        if not name:
            return 0  # repo is not managed by MVUR
        tag = subprocess.run(["git", "-C", root, "rev-parse", "-q", "--verify", "mvur/last"],
                             capture_output=True, text=True, timeout=5)
        if tag.returncode != 0:
            print(f"MVUR: repo '{name}' has no mvur/last tag - never reviewed. "
                  f"Consider `/mvur {name}` before merging.", file=sys.stderr)
            return 0
        count = subprocess.run(["git", "-C", root, "rev-list", "--count", "mvur/last..HEAD"],
                               capture_output=True, text=True, timeout=5).stdout.strip()
        if count and count != "0":
            print(f"MVUR: repo '{name}' has {count} commit(s) since the last MVUR review "
                  f"(mvur/last..HEAD). Consider `/mvur {name}` before merging to main.",
                  file=sys.stderr)
    except Exception:
        return 0  # a hook must never break the tool call
    return 0


if __name__ == "__main__":
    sys.exit(main())
