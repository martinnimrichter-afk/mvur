"""Select cases for the bug-replay eval: repo -> fix commits -> blame -> intro commit.

Repo source: --urls file (1 URL per line). Repos are cloned into eval/repos/
(`--filter=blob:none`, blobs are fetched lazily on checkout/blame).

For each repo: detect language by extension, look at the last N commits with
'fix'/'bug' in the subject, filter for a small source-only fix (replay_lib.fix_is_usable),
find the lines removed on the pre-fix side, `git blame` the fix's parent -> the commit
that introduced the faulty lines. A case = the diff `intro~1..intro` + target
(file + line numbers in the intro commit).

Usage (MVUR venv):
  .venv\\Scripts\\python eval\\replay_select.py --urls repos.txt --limit-repos 15 --per-repo 3
Output: eval/cases.jsonl (append, deduped by fix_sha).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay_lib as rl  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
REPOS_DIR = EVAL_DIR / "repos"
CASES = EVAL_DIR / "cases.jsonl"
MAX_REPO_FILES = 3000
MIN_REPO_FILES = 20
MAX_INTRO_LINES = 400      # a bigger diff gets rejected by the runner anyway / costs too much


def git(repo: Path, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
    return r.stdout


def repo_dir_for(url: str) -> Path:
    owner_repo = url.rstrip("/").removesuffix(".git").split("github.com/")[-1]
    return REPOS_DIR / owner_repo.replace("/", "__")


def clone_or_update(url: str) -> Path | None:
    dest = repo_dir_for(url)
    try:
        if dest.exists():
            git(dest, "fetch", "--quiet")
            return dest
        REPOS_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", "--filter=blob:none", url, str(dest)],
                       check=True, capture_output=True, text=True, timeout=600)
        return dest
    except Exception as exc:  # noqa: BLE001 - one bad repo must not abort the whole selection
        print(f"  [clone fail] {url}: {type(exc).__name__}")
        return None


def candidate_fixes(repo: Path, limit: int) -> list[tuple[str, str]]:
    out = git(repo, "log", "--no-merges", "-i", "-E", "--grep", r"\b(fix|fixes|fixed|bug)\b",
              f"--max-count={limit}", "--format=%H%x09%s")
    return [tuple(line.split("\t", 1)) for line in out.splitlines() if "\t" in line]


def blame_targets(repo: Path, parent: str, removed: dict[str, list[int]]) -> list[rl.BlameLine]:
    blamed: list[rl.BlameLine] = []
    for path, lines in removed.items():
        for ln in lines:
            try:
                text = git(repo, "blame", "--porcelain", "-L", f"{ln},{ln}", parent, "--", path)
            except RuntimeError:
                continue
            blamed.extend(rl.parse_blame_porcelain(text))
    return blamed


def build_case(repo: Path, url: str, lang: str, fix_sha: str, subject: str) -> dict | None:
    rows = rl.parse_numstat(git(repo, "show", "--numstat", "--format=", fix_sha))
    ok, why, files = rl.fix_is_usable(rows, lang)
    if not ok:
        return None
    parent = git(repo, "rev-parse", f"{fix_sha}^").strip()
    removed = rl.removed_old_lines(git(repo, "show", "-U0", "--format=", fix_sha, "--", *files))
    removed = {p: v for p, v in removed.items() if p in files}
    if not removed:
        return None
    dom = rl.dominant_intro(blame_targets(repo, parent, removed))
    if dom is None:
        return None
    intro, lines = dom
    if intro == fix_sha or not git(repo, "rev-parse", "--verify", "-q", f"{intro}^", check=False).strip():
        return None                                   # root commit has no diff
    shortstat = git(repo, "diff", "--shortstat", f"{intro}~1..{intro}")
    changed = sum(int(n) for n in __import__("re").findall(r"(\d+) (?:insertion|deletion)", shortstat))
    if changed == 0 or changed > MAX_INTRO_LINES:
        return None
    targets: dict[str, set[int]] = {}
    for b in lines:
        targets.setdefault(b.filename, set()).add(b.orig_line)
    return {
        "id": f"{repo.name}@{fix_sha[:8]}",
        "repo": repo.name, "url": url, "path": str(repo), "language": lang,
        "fix_sha": fix_sha, "fix_subject": subject, "parent_sha": parent,
        "intro_sha": intro, "intro_lines_changed": changed,
        "tests_touched": any(rl.is_test_path(r.path) for r in rows),
        "targets": [{"path": p, "lines": sorted(v)} for p, v in targets.items()],
    }


def load_seen() -> set[str]:
    if not CASES.exists():
        return set()
    return {json.loads(l)["fix_sha"] for l in CASES.read_text(encoding="utf-8").splitlines() if l.strip()}


def urls_from_args(args: argparse.Namespace) -> list[str]:
    return [u.strip() for u in Path(args.urls).read_text(encoding="utf-8").splitlines()
            if u.strip() and not u.startswith("#")]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--urls", help="file with repo URLs (1 per line)")
    ap.add_argument("--limit-repos", type=int, default=10)
    ap.add_argument("--per-repo", type=int, default=3, help="max cases from one repo")
    ap.add_argument("--scan-commits", type=int, default=60, help="how many fix commits to scan")
    ap.add_argument("--offset", type=int, default=0, help="skip the first N URLs (next batch)")
    args = ap.parse_args()
    if not args.urls:
        ap.error("pass --urls <file> (one GitHub repo URL per line)")

    seen = load_seen()
    urls = urls_from_args(args)[args.offset:]
    taken = 0
    for url in urls:
        if taken >= args.limit_repos:
            break
        print(f"== {url}")
        repo = clone_or_update(url)
        if repo is None:
            continue
        files = git(repo, "ls-files").splitlines()
        lang = rl.detect_language(files)
        if lang is None or not (MIN_REPO_FILES <= len(files) <= MAX_REPO_FILES):
            print(f"  skip: lang={lang} files={len(files)}")
            continue
        taken += 1
        found = 0
        for fix_sha, subject in candidate_fixes(repo, args.scan_commits):
            if found >= args.per_repo or fix_sha in seen or not rl.subject_is_fix(subject):
                continue
            try:
                case = build_case(repo, url, lang, fix_sha, subject)
            except RuntimeError as exc:
                print(f"  [git err] {fix_sha[:8]}: {exc}")
                continue
            if not case:
                continue
            with CASES.open("a", encoding="utf-8") as f:
                f.write(json.dumps(case, ensure_ascii=False) + "\n")
            seen.add(fix_sha)
            found += 1
            print(f"  + {case['id']}  intro={case['intro_sha'][:8]} ({case['intro_lines_changed']} lines)  "
                  f"targets={[(t['path'], len(t['lines'])) for t in case['targets']]}  | {subject[:70]}")
        print(f"  cases: {found} ({lang}, {len(files)} files)")
    print(f"\ndone: {taken} repos, total cases in cases.jsonl: {len(load_seen())}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
