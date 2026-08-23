"""Run the MVUR runner over the cases in cases.jsonl, score them, and produce REPORT.md.

Each case = a review of the diff `intro~1..intro` (the commit that introduced the
bug). The runner runs with --base-dir eval/ (its own config/models.json with a
$1/run cap, its own repos.json with clones, its own eval_log). The production
MVUR config is untouched.

  .venv\\Scripts\\python eval\\replay_run.py --budget 30 [--limit 10] [--only id]
  .venv\\Scripts\\python eval\\replay_run.py --report-only

Results: eval/results.jsonl (1 line/case, idempotent — done cases are skipped),
eval/out/<case_id>/ (findings, context, run_meta), eval/REPORT.md.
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
MVUR_DIR = EVAL_DIR.parent
PY = MVUR_DIR / ".venv" / "Scripts" / "python.exe"
CASES = EVAL_DIR / "cases.jsonl"
RESULTS = EVAL_DIR / "results.jsonl"
REPOS_JSON = EVAL_DIR / "config" / "repos.json"
MODELS_JSON = EVAL_DIR / "config" / "models.json"
REPORT = EVAL_DIR / "REPORT.md"


def read_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def finder_names() -> list[str]:
    models = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    return [f["name"] for f in models["finders"] if f.get("enabled", True)]


def register_repo(case: dict) -> None:
    data = json.loads(REPOS_JSON.read_text(encoding="utf-8")) if REPOS_JSON.exists() else {"repos": {}}
    data["repos"][case["id"]] = {"path": case["path"], "verify_mode": "static",
                                 "allow_commands": [], "verify_env": {}}
    REPOS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def run_case(case: dict) -> tuple[int, Path]:
    out_dir = EVAL_DIR / "out" / case["id"].replace("@", "_")
    register_repo(case)
    cmd = [str(PY), "-m", "mvur", case["id"], "--range", f"{case['intro_sha']}~1..{case['intro_sha']}",
           "--base-dir", str(EVAL_DIR), "--out", str(out_dir)]
    r = subprocess.run(cmd, cwd=MVUR_DIR, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=1800)
    if r.returncode != 0:
        (out_dir / "runner_error.txt").parent.mkdir(parents=True, exist_ok=True)
        (out_dir / "runner_error.txt").write_text(r.stdout + "\n" + r.stderr, encoding="utf-8")
        print(f"  runner rc={r.returncode}: {(r.stdout.strip().splitlines() or ['?'])[-1][:160]}")
    return r.returncode, out_dir


def score_out(case: dict, out_dir: Path, names: list[str]) -> rl.CaseScore:
    findings = read_jsonl(out_dir / "findings.jsonl")
    meta_p = out_dir / "run_meta.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
    targets = [rl.Target(t["path"], tuple(t["lines"])) for t in case["targets"]]
    return rl.score_case(case["id"], findings, targets, names, meta)


def write_report() -> None:
    cases = {c["id"]: c for c in read_jsonl(CASES)}
    scores = []
    for r in read_jsonl(RESULTS):
        if r.get("rc") != 0:
            continue
        s = rl.CaseScore(r["case_id"], r["per_finder"], r["hit_any_line"], r["hit_any_file"])
        scores.append(s)
    REPORT.write_text(rl.render_report(rl.aggregate(scores), scores, cases), encoding="utf-8")
    print(f"report: {REPORT} ({len(scores)} cases)")


def rescore() -> None:
    """Recompute results.jsonl from the existing out/<case>/ without hitting the API
    (after a scoring change)."""
    names = finder_names()
    rows = []
    for case in read_jsonl(CASES):
        out_dir = EVAL_DIR / "out" / case["id"].replace("@", "_")
        if not (out_dir / "run_meta.json").exists():
            if (out_dir / "runner_error.txt").exists():
                rows.append({"case_id": case["id"], "rc": 3, "cost_usd": 0.0, "per_finder": {},
                             "hit_any_line": False, "hit_any_file": False})
            continue
        s = score_out(case, out_dir, names)
        rows.append({"case_id": case["id"], "rc": 0,
                     "cost_usd": round(sum(v["cost_usd"] for v in s.per_finder.values()), 4),
                     "per_finder": s.per_finder, "hit_any_line": s.hit_any_line, "hit_any_file": s.hit_any_file})
    RESULTS.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"rescore: {len(rows)} cases")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=20.0, help="max USD for this run")
    ap.add_argument("--limit", type=int, default=1000)
    ap.add_argument("--only", help="just this case id")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--rescore", action="store_true", help="recompute scores from out/ without hitting the API")
    args = ap.parse_args()

    if args.rescore:
        rescore()
        write_report()
        return 0
    if args.report_only:
        write_report()
        return 0

    names = finder_names()
    done = {r["case_id"] for r in read_jsonl(RESULTS)}
    spent = 0.0
    ran = 0
    for case in read_jsonl(CASES):
        if case["id"] in done or (args.only and case["id"] != args.only):
            continue
        if ran >= args.limit:
            break
        if spent >= args.budget:
            print(f"budget {args.budget} USD exhausted ({spent:.2f}), stopping")
            break
        print(f"== {case['id']}  {case['fix_subject'][:70]}")
        rc, out_dir = run_case(case)
        score = score_out(case, out_dir, names) if rc == 0 else None
        cost = sum(v["cost_usd"] for v in score.per_finder.values()) if score else 0.0
        spent += cost
        ran += 1
        row = {"case_id": case["id"], "rc": rc, "cost_usd": round(cost, 4),
               "per_finder": score.per_finder if score else {},
               "hit_any_line": bool(score and score.hit_any_line),
               "hit_any_file": bool(score and score.hit_any_file)}
        with RESULTS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if score:
            hits = [n for n, v in score.per_finder.items() if v["hit_line"]]
            print(f"  ${cost:.3f}  hit={'✅ ' + ','.join(hits) if hits else ('📄 file' if score.hit_any_file else '—')}"
                  f"  findings={sum(v['findings'] for v in score.per_finder.values())}")
    print(f"\nrun: {ran} cases, ${spent:.2f}")
    write_report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
