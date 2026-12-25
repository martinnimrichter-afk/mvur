---
name: mvur
description: MVUR (Multi-Vendor Ultra Review) — multi-vendor code review of a local git repo. Runs the finder runner (external LLM APIs), then Claude acts as judge (dedup → evidence gate → adversarial verify → report). Use on "/mvur <repo>" or any request for a multi-vendor review.
---

# MVUR — Multi-Vendor Ultra Review

MVUR is a two-phase process. **Phase 1** (the runner, Python) collects findings
from external finders (other LLMs via API) over the diff of a given repo.
**Phase 2** (the judge, you — Claude) deduplicates the findings, verifies them
against the real code and writes the report. The runner never confirms anything
on its own — only the judge phase may write the status `confirmed` into the
output.

Paths below use `$MVUR_HOME`, the directory holding MVUR's `config/`, `docs/`
and `out/` (see the README for installing the runner into a virtualenv). Run the
runner from `$MVUR_HOME` with that virtualenv active.

## Step 1 — Run the runner

```
python -m mvur <repo> [--range base..head] [--dirty] [--security] [--advance-tag] [--judge-json FILE]
```

- `<repo>` = a key in `$MVUR_HOME/config/repos.json` (not a path to the repo).
- Without `--range`/`--dirty` the runner computes the range itself, from the tag
  `mvur/last` to `HEAD` (the baseline of the last review).
- `--dirty` = review the uncommitted working tree (nothing committed yet).
- `--security` = also run the expensive finders marked `"opt_in": true` in
  `models.json`. Add it when the diff changes **login, sessions, roles/permissions,
  secrets and keys, cryptography, an interface reachable from outside (new routes,
  proxy), handling of uploaded files, or passes user input to SQL / a shell /
  templates without escaping**. Otherwise do not. Say in the report whether it ran
  and why.

**Exit codes:**
- **0 = OK.** In the summary the runner prints the path to the output directory
  (`out/<ts>-<repo>/`) holding `findings.jsonl` (the findings),
  `context.md` (diff + context, **large — load it only for verification, never
  all at once**), `run_meta.json` (per-finder statistics, cost, time, skipped
  files), and one `raw-<finder>.txt` per finder (the raw model response —
  read it only when a finder reports a parse error).
- **3 = config/git/guard error,** with a readable message on STDOUT. Typical
  cases and how to react:
  - **the `mvur/last` tag is missing** → this is the first review of that repo.
    Propose `git tag mvur/last <commit>` to the user (usually the first commit of
    the range they want reviewed) and re-run only after they confirm — **never
    create the tag without the user's OK**, it changes the baseline for every
    future review.
  - **diff over 8000 changed lines** → propose splitting the range into smaller
    chunks (for example per commit or per directory) and run the runner on each
    chunk separately.
  - any other config/git error → fix the cause (typically `repos.json` or the
    state of the repo) and run again.
- **4 = CostCeilingExceeded.** The message contains the cost estimate. **Show
  the estimate to the user and WAIT for approval** — do not continue on your
  own, and do not try a smaller range without agreeing on it first. (Exit 2 is
  reserved by argparse for argument errors, which is why CostCeilingExceeded
  uses 4, not 2.)

After success (exit 0), load `findings.jsonl` and `run_meta.json` from the output
directory. Read `context.md` only in Step 2 (adversarial verify), and where
possible in a targeted way (a specific file / line range), not the whole file.

**Checkpoint — finder failures.** Check the `failed` entries for the finders in
`run_meta.json`. If MOST finders failed (or all of them), STOP: tell the user
which finders failed and ask whether to finish the review with the remaining ones
only, or to wait and run again. Under no circumstances advance the tag (Step 4)
after a run where all finders failed or were skipped — that diff would stay unreviewed forever.

**A limit is not "no findings".** A finder that was `skipped`, timed out, ran out of
tokens or refused (`errors` in `run_meta.json`) said nothing about the diff. Its silence must not
be counted as "no findings" or as a vote against another finder's finding; list it in
the report as not having run.

## Step 2 — Judge checklist

Go through the findings in `findings.jsonl` one by one. Each finding has a
`status` (`probable` or `needs_verification` — a finder may never assign itself
`confirmed`), `severity`, `category`, `path`, `start_line`/`end_line`, `impact`,
`trigger`, `evidence`, `dedupe_key`, `finder`.

**(a) Dedup.** Group findings by `dedupe_key` and by substance (same root cause
and same impact, even when the `dedupe_key` differs). For each cluster keep the
list of finders that found it independently. Several vendors agreeing on the same
finding is interesting information — write it into the report as a note
("reported by 3 of 5 finders") — but it **never raises severity by itself** and
is not proof of correctness. One good finder with concrete evidence weighs more
than three agreeing finders without evidence.

**(b) Evidence gate.** A finding without concrete lines of code and without a
clear execution path (how you actually reach the bug — the trigger) is not worth
investigating further: **drop it into the report appendix** (Step 3, the
disproved/discarded section) with a one-line reason, or leave it as
`needs_verification` if it has at least a partial basis but lacks detail. Never
invent evidence the finder did not supply. A finding dropped at the evidence gate
is written into the verdicts JSON in Step 4 as `"disproved"` (with that one-line
reason in the report appendix) — for eval precision, an unusable finding is the
equivalent of a disproved one.

**(c) Adversarial verify.** Approach every finding that survived the evidence
gate with the goal of **disproving** it — not confirming it. Read the real code
at HEAD (worktree/repo, not just the diff) and look for the typical false
positives one layer up that the finder could not see from the diff alone:
middleware (auth/validation already ran earlier), DB constraints (NOT NULL / FK /
unique already enforce it), locks/transactions (the race condition is in fact
serialized), allow-lists or sanitization at a higher layer.

**AUTHOR-JUDGE SAFEGUARD:** you may declare a finding `disproved` **only** with
concrete counter-evidence — a citation of a line of code (`file:line` plus what
is actually there) or test output. A sentence like "that is intentional" or "that
is probably fine" **does not count without a citation**, and the finding must
stay `probable`/`needs_verification`. The judge must not kill a finding out of
convenience.

**(d) `verify_mode` from `repos.json`** (per repo, field `verify_mode`):
- **`static`** (the default) — **do not execute anything.** Verify by reading
  code only: no tests, no commands, no build.
- **`exec`** — you may run **only** the commands listed in that repo's
  `allow_commands`, with the environment from `verify_env`, and only **in an
  isolated worktree** (not directly in the working repo, and never against
  production services / ports / databases). Anything outside `allow_commands` is
  forbidden, even if it would verify the finding faster. The runner deletes its
  own worktree after the run, so for exec verification **create your own
  throwaway worktree**: `git -C <repo> worktree add --detach <tmp> HEAD` — run
  the `allow_commands` with that worktree as the working directory (cwd), and
  remove it when done: `git -C <repo> worktree remove --force <tmp>`.

**(e) Security findings** (a security `category` — auth, injection, secrets, SSRF
and similar): here safeguard (c) is especially strict — **`disproved` is allowed
only with a test or a reproduction**, never on the basis of reading the code
("looks handled to me"). If `verify_mode` is `static` and a security finding
cannot be tested, it stays `needs_verification` — do not kill it by reading.

**(f) A verdict per finding** — one of three, nothing else:
- `confirmed` — no counter-evidence found, evidence + trigger hold against the
  HEAD code.
- `disproved` — with a concrete justification (citation/test) in the report
  appendix.
- `needs_verification` — admit the uncertainty; **do not guess**, rather leave it
  open.

## Step 3 — Report

Fill in `$MVUR_HOME/docs/report_template.md` and save the result to
`docs/reviews/review-YYYY-MM-DD-<range>.md` **in the target repo**
(`repo_cfg.path` from `repos.json`, not under `$MVUR_HOME`). Write the report in
the language you are working in with the user. The date = today's date, the date
the review was run; `<range>` = the range description from `run_meta.json` (for
example `mvur-last..HEAD`, or the explicit `base..head`), with characters that
are unsuitable for a file name replaced by a dash.

Copy `findings.jsonl` from the runner's output directory into the same
`docs/reviews/` directory (the raw data, for a future audit / re-review).

Commit in the **target repo** (not in `$MVUR_HOME`):
```
docs(review): MVUR <range>
```

## Step 4 — Closing out

Build a JSON with the verdicts of every finding you judged in Step 2:

```json
{
  "verdicts": {"<finding_id>": "confirmed|disproved|needs_verification", "...": "..."},
  "confirmed": N,
  "disproved": N,
  "needs_verification": N
}
```

Save it to a file (a scratch directory is fine) and run:

```
python -m mvur <repo> --advance-tag --judge-json <file>
```

This advances the `mvur/last` tag to the current HEAD (the baseline for the next
review) and records the judge verdicts into the last `eval_log.jsonl` entry for
that repo.

Finally, give the user a **summary**: the confirmed findings by severity (highest
first), plus the total cost and run time from `run_meta.json`. At the **next**
review, ask the user to mark, in hindsight, which findings from this run were
`useful` (recorded in `eval_log.jsonl`) — that is what makes it possible to judge
over time which finders really add value.
