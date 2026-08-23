"""Bug-replay eval for MVUR — pure functions (no network, no API).

Idea: instead of blindly reviewing third-party repos, take public repos with a
history of FIX commits. From the fix we know which lines were faulty (the
removed lines on the pre-fix side); `git blame` tells us which commit
introduced them (intro). MVUR then reviews the diff `intro~1..intro` — exactly
the situation of "review the PR that introduced the bug". A finding that hits
the file + lines of the introduced bug = a hit. From that we get recall per
finder, the count of off-target findings (FP candidates), and cost per hit,
without manual judging.

Git/subprocess and API calls live in replay_select.py / replay_run.py; this
module only has parsing and scoring, so it can be tested without a network.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

SOURCE_EXT = {
    "python": {".py"},
    "typescript": {".ts", ".tsx", ".js", ".jsx"},
    "go": {".go"},
    "rust": {".rs"},
}
_TEST_RE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*\.py$|_tests?\.(py|go|ts|js|rs)$|\.(test|spec)\.(ts|tsx|js|jsx)$")
# `git log --grep` searches the whole commit body — the subject itself must
# talk about the fix and must not be chore/docs/test (there "fix" is often
# just an issue reference).
_FIX_SUBJECT_RE = re.compile(r"\b(fix|fixes|fixed|bug|bugfix)\b", re.IGNORECASE)
_NOT_FIX_PREFIX_RE = re.compile(r"^\s*(chore|docs?|test|tests|style|ci|build|refactor|release|bump)\b", re.IGNORECASE)


def subject_is_fix(subject: str) -> bool:
    return bool(_FIX_SUBJECT_RE.search(subject)) and not _NOT_FIX_PREFIX_RE.match(subject)
_SKIP_DIR_RE = re.compile(r"(^|/)(docs?|examples?|vendor|third_party|node_modules|\.github)/")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
LINE_TOLERANCE = 5


def norm_path(p: str) -> str:
    return p.replace("\\", "/").removeprefix("./").strip()


def is_test_path(p: str) -> bool:
    return bool(_TEST_RE.search(norm_path(p)))


def is_source_file(p: str, lang: str) -> bool:
    p = norm_path(p)
    if is_test_path(p) or _SKIP_DIR_RE.search(p):
        return False
    return any(p.endswith(ext) for ext in SOURCE_EXT.get(lang, set()))


def detect_language(files: list[str]) -> str | None:
    """Language by source-file count; None when no supported language wins."""
    counts = {lang: sum(1 for f in files if any(f.endswith(e) for e in exts))
              for lang, exts in SOURCE_EXT.items()}
    lang, n = max(counts.items(), key=lambda kv: kv[1])
    return lang if n >= 10 else None


# ---------- selecting the fix commit ----------

@dataclass(frozen=True)
class NumstatRow:
    added: int
    deleted: int
    path: str


def parse_numstat(text: str) -> list[NumstatRow]:
    rows = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3 or parts[0] == "-":   # binary file = "-\t-\tpath"
            continue
        rows.append(NumstatRow(int(parts[0]), int(parts[1]), norm_path(parts[2])))
    return rows


def fix_is_usable(rows: list[NumstatRow], lang: str, *, max_files: int = 3,
                  max_lines: int = 80) -> tuple[bool, str, list[str]]:
    """(usable?, reason, source files). The fix must be small and must DELETE/
    change existing source lines — otherwise there is nothing to blame."""
    src = [r for r in rows if is_source_file(r.path, lang)]
    if not src:
        return False, "no source file", []
    if len(src) > max_files:
        return False, f"too many files ({len(src)})", []
    lines = sum(r.added + r.deleted for r in src)
    if lines > max_lines:
        return False, f"fix too large ({lines} lines)", []
    if not any(r.deleted > 0 for r in src):
        return False, "only added lines (nothing to blame)", []
    return True, "", [r.path for r in src]


def removed_old_lines(diff_u0: str) -> dict[str, list[int]]:
    """From `git show -U0` return {file: [line numbers BEFORE the fix that the
    fix removed]}.

    -U0 is enough: every hunk starts at the original `a` line, and removed
    lines follow each other from `a` onward (added lines don't shift the
    original numbering)."""
    out: dict[str, list[int]] = {}
    current: str | None = None
    old_line = 0
    for line in diff_u0.splitlines():
        if line.startswith("--- "):
            continue
        if line.startswith("+++ "):
            current = None if line.endswith("/dev/null") else norm_path(line[4:].removeprefix("b/"))
            continue
        m = _HUNK_RE.match(line)
        if m:
            old_line = int(m.group(1))
            continue
        if current is None:
            continue
        if line.startswith("-"):
            out.setdefault(current, []).append(old_line)
            old_line += 1
        elif line.startswith("+"):
            pass
        elif line.startswith(" "):
            old_line += 1
    return out


# ---------- blame -> intro commit ----------

@dataclass(frozen=True)
class BlameLine:
    sha: str
    orig_line: int       # line number in commit `sha`
    final_line: int      # line number in the blamed revision
    filename: str        # path in commit `sha` (survives renames)


def parse_blame_porcelain(text: str) -> list[BlameLine]:
    """Parser for `git blame --porcelain`. Header line: `<sha> <orig> <final> [n]`;
    `filename` is not repeated for a commit seen again -> remember the last one."""
    lines: list[BlameLine] = []
    filenames: dict[str, str] = {}
    pending: tuple[str, int, int] | None = None
    for raw in text.splitlines():
        m = re.match(r"^([0-9a-f]{40}) (\d+) (\d+)(?: \d+)?$", raw)
        if m:
            pending = (m.group(1), int(m.group(2)), int(m.group(3)))
            continue
        if raw.startswith("filename ") and pending:
            filenames[pending[0]] = norm_path(raw[len("filename "):])
            continue
        if raw.startswith("\t") and pending:
            sha, orig, final = pending
            lines.append(BlameLine(sha, orig, final, filenames.get(sha, "")))
            pending = None
    return lines


def dominant_intro(blamed: list[BlameLine], *, min_share: float = 0.5) -> tuple[str, list[BlameLine]] | None:
    """The commit that introduced most of the faulty lines. None when it's too scattered."""
    if not blamed:
        return None
    by_sha: dict[str, list[BlameLine]] = {}
    for b in blamed:
        by_sha.setdefault(b.sha, []).append(b)
    sha, lines = max(by_sha.items(), key=lambda kv: len(kv[1]))
    if len(lines) / len(blamed) <= min_share:      # needs a strict majority, 1:1 = no winner
        return None
    return sha, lines


# ---------- scoring ----------

@dataclass(frozen=True)
class Target:
    path: str
    lines: tuple[int, ...]


@dataclass
class CaseScore:
    case_id: str
    per_finder: dict[str, dict] = field(default_factory=dict)
    hit_any_line: bool = False
    hit_any_file: bool = False


def _overlaps(start: int, end: int, lines: tuple[int, ...], tol: int) -> bool:
    lo, hi = min(lines) - tol, max(lines) + tol
    return not (end < lo or start > hi)


def classify_finding(finding: dict, targets: list[Target], tol: int = LINE_TOLERANCE) -> str:
    """'line' = same file + line overlap; 'file' = same file only; 'miss'."""
    fpath = norm_path(finding.get("path") or "")
    start = int(finding.get("start_line") or 0)
    end = int(finding.get("end_line") or start)
    best = "miss"
    for t in targets:
        if fpath != t.path:
            continue
        if _overlaps(start, end, t.lines, tol):
            return "line"
        best = "file"
    return best


MIN_CONFIDENCE = 0.3
TOP_K = 5
_SEVERITY_RANK = {"blocker": 5, "critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}


def _strength(f: dict) -> tuple[int, float]:
    """Finding ranking: severity, then confidence."""
    try:
        conf = float(f.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    return _SEVERITY_RANK.get(str(f.get("severity") or "info"), 0), conf


def is_real_finding(f: dict) -> bool:
    """Finders sometimes return "found nothing" as a finding (Grok: severity
    info, confidence 0.0, 'No exploitable issues found'). That is not a
    finding and must not count as a hit or as an FP."""
    try:
        conf = float(f.get("confidence") or 0.0)
    except (TypeError, ValueError):
        conf = 0.0
    return conf >= MIN_CONFIDENCE and (f.get("severity") or "info") != "info"


def score_case(case_id: str, findings: list[dict], targets: list[Target],
               finder_names: list[str], run_meta: dict | None = None) -> CaseScore:
    meta_finders = (run_meta or {}).get("finders", {})
    cs = CaseScore(case_id)
    findings = [f for f in findings if is_real_finding(f)]
    for name in finder_names:
        mine = [f for f in findings if f.get("finder") == name]
        kinds = [classify_finding(f, targets) for f in mine]
        hit_line = "line" in kinds
        hit_file = hit_line or "file" in kinds
        # Shotgun output (DeepSeek: 74 findings in one file) hits ±5 lines
        # almost inevitably. recall@top5 only looks at the finder's 5
        # strongest findings per case — this is what a human/judge would
        # actually read.
        top = sorted(mine, key=_strength, reverse=True)[:TOP_K]
        hit_top = any(classify_finding(f, targets) == "line" for f in top)
        cs.per_finder[name] = {
            "findings": len(mine),
            "hit_line": hit_line,
            "hit_file": hit_file,
            "hit_top": hit_top,
            "off_target": sum(1 for k in kinds if k == "miss"),
            "cost_usd": float(meta_finders.get(name, {}).get("cost_usd", 0.0)),
            "failed": bool(meta_finders.get(name, {}).get("failed", False)),
        }
        cs.hit_any_line |= hit_line
        cs.hit_any_file |= hit_file
    return cs


def aggregate(scores: list[CaseScore]) -> dict[str, dict]:
    """Per finder: cases, hits, recall, off-target, cost, cost/hit. Plus 'ENSEMBLE'."""
    out: dict[str, dict] = {}
    names = sorted({n for s in scores for n in s.per_finder})
    for name in names:
        rows = [s.per_finder[name] for s in scores if name in s.per_finder]
        ran = [r for r in rows if not r["failed"]]
        hits_line = sum(r["hit_line"] for r in ran)
        hits_file = sum(r["hit_file"] for r in ran)
        hits_top = sum(r.get("hit_top", r["hit_line"]) for r in ran)
        findings = sum(r["findings"] for r in ran)
        cost = sum(r["cost_usd"] for r in rows)
        out[name] = {
            "cases": len(ran), "failed": len(rows) - len(ran),
            "hits_line": hits_line, "hits_file": hits_file, "hits_top": hits_top,
            "recall_line": round(hits_line / len(ran), 3) if ran else None,
            "recall_top": round(hits_top / len(ran), 3) if ran else None,
            "recall_file": round(hits_file / len(ran), 3) if ran else None,
            "findings": findings,
            "findings_per_case": round(findings / len(ran), 1) if ran else None,
            "precision": round(hits_line / findings, 3) if findings else None,
            "off_target": sum(r["off_target"] for r in ran),
            "cost_usd": round(cost, 4),
            "cost_per_hit": round(cost / hits_line, 4) if hits_line else None,
        }
    n = len(scores)
    all_rows = [r for s in scores for r in s.per_finder.values()]
    ens_findings = sum(r["findings"] for r in all_rows)
    ens_hits = sum(s.hit_any_line for s in scores)
    ens_top = sum(any(r.get("hit_top", r["hit_line"]) for r in s.per_finder.values()) for s in scores)
    out["ENSEMBLE"] = {
        "cases": n, "failed": 0,
        "hits_line": ens_hits, "hits_file": sum(s.hit_any_file for s in scores), "hits_top": ens_top,
        "recall_line": round(ens_hits / n, 3) if n else None,
        "recall_top": round(ens_top / n, 3) if n else None,
        "recall_file": round(sum(s.hit_any_file for s in scores) / n, 3) if n else None,
        "findings": ens_findings,
        "findings_per_case": round(ens_findings / n, 1) if n else None,
        "precision": round(ens_hits / ens_findings, 3) if ens_findings else None,
        "off_target": sum(r["off_target"] for r in all_rows),
        "cost_usd": round(sum(r["cost_usd"] for r in all_rows), 4),
        "cost_per_hit": None,
    }
    if ens_hits:
        out["ENSEMBLE"]["cost_per_hit"] = round(out["ENSEMBLE"]["cost_usd"] / ens_hits, 4)
    return out


def render_report(agg: dict[str, dict], scores: list[CaseScore], cases: dict[str, dict]) -> str:
    lines = ["# MVUR bug-replay eval — report", "",
             "Hit = a finding landed in the same file within ±5 lines of where the fixing commit "
             "removed the faulty lines; the review ran on the diff of the commit that introduced "
             "the bug (`intro~1..intro`).", "",
             "| finder | cases | recall@top5 | recall (line) | recall (file) | findings/case | precision | off-target | cost $ | $/hit |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, a in agg.items():
        lines.append(f"| {name} | {a['cases']}{' (+' + str(a['failed']) + ' fail)' if a['failed'] else ''} | "
                     f"{a['recall_top']} ({a['hits_top']}) | {a['recall_line']} ({a['hits_line']}) | "
                     f"{a['recall_file']} ({a['hits_file']}) | {a['findings_per_case']} ({a['findings']}) | "
                     f"{a['precision']} | {a['off_target']} | {a['cost_usd']} | {a['cost_per_hit']} |")
    lines += ["", "recall@top5 = hit among the finder's 5 strongest findings per case (severity, "
              "confidence) — a guard against shotgun output. precision = line hits / all findings."]
    lines += ["", "## Cases", "", "| case | repo | fix | hit | finders with a hit |", "|---|---|---|---|---|"]
    for s in scores:
        c = cases.get(s.case_id, {})
        hitters = [n for n, r in s.per_finder.items() if r["hit_line"]]
        lines.append(f"| {s.case_id} | {c.get('repo', '')} | {str(c.get('fix_subject', ''))[:60]} | "
                     f"{'✅' if s.hit_any_line else ('📄' if s.hit_any_file else '—')} | {', '.join(hitters)} |")
    lines += ["", "Legend: ✅ line hit · 📄 same file only · — nothing. \"off-target\" = findings elsewhere "
              "than the fixed bug (FP candidates — sample-check them; some may be real other bugs)."]
    return "\n".join(lines) + "\n"
