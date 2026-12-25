# How MVUR works

Two phases with a hard separation of authority. Phase 1 (`python -m mvur`,
plain Python) collects raw findings from external models. Phase 2 (the
`skill/mvur` skill, run by Claude Code) judges them. Nothing in phase 1 may
declare a finding true.

## Phase 1 — the runner

1. **Resolve the range.** No flag means `mvur/last..HEAD`, where `mvur/last` is
   the tag left behind by the previous review. `--range base..head` overrides it;
   `--dirty` reviews the working tree against HEAD and additionally inlines
   untracked files, which `git diff` would never show. A missing `mvur/last` tag
   is an error (exit 3), not a silent fallback: the baseline decides what gets
   reviewed and what is skipped forever, so a human picks it.
2. **Guard the size.** More than 8000 added/removed lines in the diff aborts the
   run with exit 3 and the advice to split the range.
3. **Build the context bundle**, in a detached worktree at the range's head (or
   the working tree itself in `--dirty` mode):
   - the diff;
   - every changed file inlined in full, if it is at most 500 lines — longer
     files are represented by their hunks only;
   - callers: for each function or class the diff adds, or names in a hunk
     header, up to 3 other `*.py` files that mention that symbol, with a 20-line
     excerpt each;
   - tests: `*.py` files named `test_*.py` / `*_test.py` that mention a changed
     module;
   - the target repo's `CLAUDE.md`, if it has one, as project rules;
   - its `SECURITY.md` or `docs/SECURITY.md`, if it has one, as the security model:
     who the attacker is, what is already accepted. It never cancels a finding with
     a concrete exploit path.
   - **Secrets filter.** Paths that look like credentials (`.env`, `secrets/`,
     `*.pem`, `*.key`) are dropped from both the file list and the diff, and are
     reported in `run_meta.json` as `skipped_files`. Whatever survives is then
     scrubbed for key-shaped strings (`sk-...`, `AKIA...`, `ghp_...`, `xox...`,
     `AIza...`, `api_key=...` / `api-key: ...` assignments, bearer tokens, PEM
     private key headers, `password = "..."` literals, `account@domain / password`
     pairs), which are replaced with `[REDACTED-SECRET]`.
4. **Estimate the cost before calling anything.** Context tokens in, each
   finder's `max_output_tokens` out, at the configured prices. Over
   `cost_ceiling_usd` the run stops with exit 4 and no API call is made. Finders
   marked `opt_in` count, and run, only with `--security`.
5. **Fan out.** Every finder runs in its own thread with its dimension prompt
   plus the shared output contract. A retryable-looking failure (gateway
   timeout, rate limit, an empty `cursor-agent` response) is retried once after a
   backoff. A response that yields **zero** valid findings *and* parse errors
   earns one re-ask that repeats the contract — a partly malformed response is
   kept as-is, with its good lines and its errors. If a model returns one
   pretty-printed JSON object or an array instead of JSONL, the parser accepts
   that as a fallback rather than losing the findings. A finder that still fails
   is marked `failed` in `run_meta.json` and the run continues with the rest. A
   finder whose `context_tokens` the prompt would exceed is not called at all and is
   marked `skipped`; one that reports far fewer prompt tokens than it was sent
   (under one per six characters) had its prompt truncated and is marked `failed`, and
   so is one whose answer cannot be parsed even after the retry.
6. **Write the output** to `out/<timestamp>-<repo>/` — `findings.jsonl`,
   `context.md`, `run_meta.json`, `raw-<finder>.txt` — and append one line to
   `eval_log.jsonl`.

## Phase 2 — the judge

The skill walks the findings through four steps.

**(a) Dedup.** Group by `dedupe_key` and by substance: the same root cause with
the same impact is one cluster even when the keys differ. Keep the list of
finders per cluster. Several vendors agreeing is a note in the report ("reported
by 3 of 5 finders"), never a severity bump and never proof — one finder with
concrete evidence outweighs three agreeing ones without.

**(b) Evidence gate.** A finding without cited lines and without a concrete
execution path that reaches them is not worth chasing. It goes to the report
appendix with a one-line reason, or stays `needs_verification` if it has a
partial basis but no detail. The judge never invents the evidence the finder
failed to supply. In the verdict JSON such a finding is recorded as `disproved`:
for scoring purposes, an unusable finding is the same as a wrong one.

**(c) Adversarial verify.** Every surviving finding is approached with the goal
of *disproving* it. The judge reads the real code at HEAD — not just the diff —
looking for the layer above that the finder could not see: middleware that
already authenticated or validated, a NOT NULL / FK / unique constraint that
already enforces the invariant, a lock or transaction that already serializes the
supposed race, an allow-list or sanitizer higher up the call chain.

> **Author-judge safeguard.** A finding may be declared `disproved` **only** with
> concrete counter-evidence: a `file:line` citation of what is actually there, or
> test output. "That is intentional" or "that is probably fine" does not count,
> and the finding stays `probable` / `needs_verification`. The judge must not
> kill findings for convenience.

Security findings (auth, injection, secrets, SSRF and friends) are stricter
still: `disproved` requires a test or a reproduction, never a reading of the
code. Under `verify_mode: static` an untestable security finding stays
`needs_verification`.

**(d) Verdict.** Exactly one of three per finding:

| verdict | meaning |
|---|---|
| `confirmed` | no counter-evidence found; evidence and trigger hold against the code at HEAD. Judge-only — see below. |
| `disproved` | killed with a citation or a test, and the reason is written into the report appendix. |
| `needs_verification` | genuinely open. Admitted, not guessed at. |

**Why `confirmed` is judge-only.** A finder sees a diff and some context; it
cannot know what the surrounding system already guarantees, and models are
systematically overconfident about their own findings. So the schema treats
`confirmed` from a finder as invalid input and downgrades it to `probable` on
parse. The status only becomes reachable after someone has read the real code at
HEAD and actively tried to disprove the claim.

### verify_mode: static vs exec

Per repo, in `config/repos.json`:

- **`static`** (default) — the judge executes nothing. No tests, no build, no
  commands; verification is by reading code.
- **`exec`** — the judge may run **only** the commands listed in that repo's
  `allow_commands`, with the environment from `verify_env`, and only inside a
  throwaway worktree it creates for the purpose (`git worktree add --detach`),
  never in the working repo and never against production services, ports or
  databases. Anything outside `allow_commands` is forbidden even when it would be
  faster.

### The report

The judge fills `docs/report_template.md` and saves the result as
`docs/reviews/review-YYYY-MM-DD-<range>.md` **in the target repo**, together with
a copy of `findings.jsonl` for a later audit. The template has separate sections
for confirmed findings, still-unconfirmed ones, an appendix of disproved and
discarded findings with reasons, finder failures, and the per-finder metrics.

There is also a section for the judge's *own* findings, explicitly marked as not
an independent voice: by then the judge has read everybody else's output, so
those observations do not carry the weight of an independent finder.

### Closing out: eval_log.jsonl and the `useful` loop

Every run appends an entry to `eval_log.jsonl` with the repo, the range, per
finder the number of findings, error count and failure flag, plus total cost and
duration. `judge` starts as `null`.

```
python -m mvur <repo> --advance-tag --judge-json <file>
```

writes the verdict JSON into the last entry for that repo **and only then**
moves `mvur/last` to HEAD. The order matters: if recording the verdicts fails,
the tag stays put, so the reviewed commits are not silently skipped by the next
run.

At the *next* review the skill asks which findings from the previous run turned
out to be genuinely `useful` in hindsight. That backfilled judgement is what
makes it possible, over many runs, to tell which finders earn their place — a
finder can score well on confirmations and still never surface anything anyone
acted on.

## Output contract (what finders must return)

JSONL only: one JSON object per line, no markdown fence, no prose. Empty output
is a valid answer — a finder that sees nothing is expected to say nothing rather
than invent filler.

| field | type | notes |
|---|---|---|
| `status` | string | `probable` or `needs_verification` only; `confirmed` is downgraded on parse |
| `severity` | string | `blocker`, `critical`, `high`, `medium`, `low`, `info` |
| `confidence` | number | 0.0-1.0, the finder's own calibration |
| `category` | string | short label, e.g. `correctness`, `security`, `contracts`, `testgap` |
| `title` | string | one specific line, not a category name |
| `path` | string | file path as it appears in the context |
| `start_line` / `end_line` | integer | affected range; `end_line` may equal `start_line` |
| `impact` | string | what breaks, for whom, under what condition |
| `trigger` | string | the concrete input, call or sequence that reaches the code |
| `evidence` | array of strings | quoted lines actually read, e.g. `"a.py:42 if not x:"` |
| `fix` | string | optional, only if there is a concrete one worth stating |
| `dedupe_key` | string | optional; stable key to help merge duplicates across dimensions |
| `id` | string | optional; the parser generates `<finder>-NNN` when absent |
| `finder` | string | never sent by the model — the parser always stamps it |

Required fields are `status`, `severity`, `category`, `title`, `path`,
`start_line`, `impact`, `evidence`; a line missing any of them, or carrying an
unknown severity, is rejected with an error that ends up in `run_meta.json`. A
finding with an empty `evidence` or `trigger` is automatically downgraded to
`needs_verification` — the schema enforces the evidence rule even when a model
ignores it.

**Budget.** At most **8 findings per response**, one finding per root cause (no
enumerating the input permutations of a single defect), and nothing below
`confidence` 0.5. The cap is deliberate: a reviewer reads the top of a list, so a
finder is forced to spend its slots on real impact instead of padding.

**Evidence rule.** Create a finding only with a concrete execution path and exact
lines. A suspicion that cannot point at both is `needs_verification`, not
`probable` — and "this looks risky in general" is not a finding at all.
