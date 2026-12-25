"""Runner CLI: orchestrates config -> git range -> worktree -> context ->
finders -> output files -> eval log append.

Exit codes: 0 = success (possibly with per-finder failures, graceful
degradation), 3 = config/git/context error, 4 = pre-flight cost ceiling
exceeded. (Exit 2 is reserved by argparse for its own usage errors, so a
typo'd flag doesn't get mistaken for CostCeilingExceeded.)

Modules are imported and accessed via their attribute (e.g. `gitops.get_diff`
rather than `from .gitops import get_diff`) so tests can monkeypatch the
source module and have it take effect here too.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config as config_mod
from . import context_builder
from . import finders
from . import gitops

DEFAULT_BASE_DIR = Path(__file__).parent.parent
DIFF_LINE_LIMIT = 8000


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="mvur", description="Multi-vendor code review runner")
    parser.add_argument("repo_name")
    parser.add_argument("--range", dest="range_", default=None, metavar="BASE..HEAD",
                         help="explicit base..head range")
    parser.add_argument("--dirty", action="store_true", help="review uncommitted working tree")
    parser.add_argument("--out", default=None, help="output directory (default: base_dir/out/<ts>-<repo>)")
    parser.add_argument("--advance-tag", action="store_true",
                         help="advance the mvur/last tag instead of running a review")
    parser.add_argument("--judge-json", default=None,
                         help="path to judge verdict JSON; used with --advance-tag")
    parser.add_argument("--security", action="store_true",
                         help="also run the finders marked opt_in (for security-relevant changes)")
    parser.add_argument("--base-dir", default=None,
                         help="package base dir holding config/ and eval_log.jsonl")
    return parser.parse_args(argv)


def _load_config_or_none(base_dir: Path, security: bool = False) -> config_mod.Config | None:
    try:
        return config_mod.load_config(base_dir, security=security)
    except Exception as exc:  # noqa: BLE001 - surfaced as a readable CLI error
        print(f"Error loading config: {exc}")
        return None


def _lookup_repo(cfg: config_mod.Config, repo_name: str) -> config_mod.RepoCfg | None:
    repo_cfg = cfg.repos.get(repo_name)
    if repo_cfg is None:
        known = ", ".join(sorted(cfg.repos)) or "(none configured)"
        print(f"Unknown repo {repo_name!r}. Known repos: {known}")
        return None
    return repo_cfg


def _diff_line_count(diff: str) -> int:
    count = 0
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+") or line.startswith("-"):
            count += 1
    return count


def _run_advance_tag(args: argparse.Namespace, base_dir: Path) -> int:
    cfg = _load_config_or_none(base_dir)
    if cfg is None:
        return 3
    repo_cfg = _lookup_repo(cfg, args.repo_name)
    if repo_cfg is None:
        return 3

    # Judge JSON must be written BEFORE the tag moves: if _apply_judge_json
    # fails, the tag must stay put (otherwise the just-reviewed commits are
    # silently skipped by the next review, with the verdicts lost).
    if args.judge_json:
        rc = _apply_judge_json(args, base_dir)
        if rc != 0:
            return rc

    try:
        gitops.advance_tag(repo_cfg.path)
    except RuntimeError as exc:
        print(str(exc))
        return 3
    print(f"Tag advanced for {args.repo_name!r}.")
    return 0


def _apply_judge_json(args: argparse.Namespace, base_dir: Path) -> int:
    judge_path = Path(args.judge_json)
    try:
        judge_data = json.loads(judge_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read judge JSON {judge_path!r}: {exc}")
        return 3

    eval_log_path = base_dir / "eval_log.jsonl"
    if not eval_log_path.exists():
        print(f"No eval_log.jsonl found at {eval_log_path!r}; judge not recorded.")
        return 3

    lines = [line for line in eval_log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    entries = []
    for line_no, line in enumerate(lines, start=1):
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError as exc:
            print(f"Corrupted eval_log.jsonl at {eval_log_path!r}, line {line_no}: {exc}")
            return 3

    last_idx = next(
        (i for i in range(len(entries) - 1, -1, -1) if entries[i].get("repo") == args.repo_name),
        None,
    )
    if last_idx is None:
        print(f"No eval_log entry found for repo {args.repo_name!r}; judge not recorded.")
        return 3

    entries[last_idx]["judge"] = judge_data
    tmp_path = eval_log_path.with_suffix(eval_log_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        for entry in entries:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.replace(tmp_path, eval_log_path)
    print(f"Judge results recorded for {args.repo_name!r}.")
    return 0


def _write_outputs(out_dir: Path, args: argparse.Namespace, spec, context_text: str,
                    bundle, run_result) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    with (out_dir / "findings.jsonl").open("w", encoding="utf-8") as f:
        for finder_result in run_result.results.values():
            for finding in finder_result.findings:
                f.write(json.dumps(dataclasses.asdict(finding), ensure_ascii=False) + "\n")

    (out_dir / "context.md").write_text(context_text, encoding="utf-8")

    # Raw model responses per finder — debugging aid for parse failures.
    for name, fr in run_result.results.items():
        if fr.raw:
            (out_dir / f"raw-{name}.txt").write_text(fr.raw, encoding="utf-8")

    per_finder = {
        name: {
            "findings_count": len(fr.findings),
            "errors": fr.errors,
            "failed": fr.failed,
            "skipped": fr.skipped,
            "tokens_in": fr.tokens_in,
            "tokens_out": fr.tokens_out,
            "cost_usd": fr.cost_usd,
        }
        for name, fr in run_result.results.items()
    }
    run_meta = {
        "repo": args.repo_name,
        "range": spec.description,
        "finders": per_finder,
        "total_cost_usd": run_result.total_cost_usd,
        "duration_s": run_result.duration_s,
        "skipped_files": bundle.skipped,
    }
    (out_dir / "run_meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _append_eval_log(base_dir: Path, args: argparse.Namespace, spec, run_result) -> None:
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "repo": args.repo_name,
        "range": spec.description,
        "finders": {
            name: {
                "findings": len(fr.findings),
                "errors_count": len(fr.errors),
                "failed": fr.failed,
                "skipped": bool(fr.skipped),
            }
            for name, fr in run_result.results.items()
        },
        "total_cost_usd": run_result.total_cost_usd,
        "duration_s": run_result.duration_s,
        "judge": None,
    }
    with (base_dir / "eval_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _print_summary(args: argparse.Namespace, run_result, out_dir: Path) -> None:
    print(f"mvur run for {args.repo_name!r}:")
    for name, fr in run_result.results.items():
        status = "FAILED" if fr.failed else (f"SKIPPED: {fr.skipped}" if fr.skipped else "ok")
        print(f"  {name}: {len(fr.findings)} findings ({status})")
    print(f"  total cost: ${run_result.total_cost_usd:.4f}, duration: {run_result.duration_s:.1f}s")
    print(f"  output: {out_dir}")


def _run_normal(args: argparse.Namespace, base_dir: Path) -> int:
    cfg = _load_config_or_none(base_dir, security=args.security)
    if cfg is None:
        return 3
    repo_cfg = _lookup_repo(cfg, args.repo_name)
    if repo_cfg is None:
        return 3

    try:
        spec = gitops.resolve_range(repo_cfg.path, args.range_, args.dirty)
    except (RuntimeError, ValueError) as exc:
        print(str(exc))
        return 3

    try:
        diff = gitops.get_diff(repo_cfg.path, spec)
        changed = gitops.changed_files(repo_cfg.path, spec)
        if spec.dirty:
            untracked = gitops.untracked_files(repo_cfg.path)
            if untracked:
                print(
                    "Warning: --dirty includes untracked files not covered by "
                    f"`git diff` (full content inlined instead): {', '.join(untracked)}"
                )
    except RuntimeError as exc:
        print(str(exc))
        return 3

    line_count = _diff_line_count(diff)
    if line_count > DIFF_LINE_LIMIT:
        print(
            f"Diff has {line_count} changed lines, over the {DIFF_LINE_LIMIT} limit. "
            "Split the range into smaller chunks and review separately."
        )
        return 3

    wt_path: Path | None = None
    error_code: int | None = None
    bundle = None
    context_text = None
    run_result = None
    try:
        if spec.dirty:
            src_root = Path(repo_cfg.path)
        else:
            wt_path = gitops.make_worktree(repo_cfg.path, spec.head)
            src_root = wt_path

        bundle = context_builder.build_context(src_root, diff, changed)
        context_text = context_builder.render_context(bundle)
        run_result = finders.run_finders(cfg, context_text, finders.DEFAULT_PROMPTS)
    except finders.CostCeilingExceeded as exc:
        print(f"Cost ceiling exceeded: {exc}")
        error_code = 4
    except Exception as exc:  # noqa: BLE001 - report and exit cleanly, worktree cleaned in finally
        print(f"Error building context / running finders: {type(exc).__name__}: {exc}")
        error_code = 3
    finally:
        if wt_path is not None:
            gitops.remove_worktree(repo_cfg.path, wt_path)

    if error_code is not None:
        return error_code

    if args.out:
        out_dir = Path(args.out)
    else:
        # %f (microseconds) avoids output-dir collisions on back-to-back runs
        # within the same second (e.g. scripted/batch review runs).
        ts = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        out_dir = base_dir / "out" / f"{ts}-{args.repo_name}"

    _write_outputs(out_dir, args, spec, context_text, bundle, run_result)
    _append_eval_log(base_dir, args, spec, run_result)
    _print_summary(args, run_result, out_dir)
    return 0


def run(argv: list[str]) -> int:
    args = _parse_args(argv)
    base_dir = Path(args.base_dir) if args.base_dir else DEFAULT_BASE_DIR

    if args.advance_tag:
        return _run_advance_tag(args, base_dir)
    return _run_normal(args, base_dir)


def main() -> None:
    sys.exit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
