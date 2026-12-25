# MVUR — Multi-Vendor Ultra Review

MVUR sends the diff of your git repo to several **different model families**
(the *finders*), then Claude Code acts as a **judge**: dedup, evidence gate,
adversarial verification against the real code, report.

Different vendors have different blind spots. On replayed real-world bugs the
ensemble found **80 %** of them where the best single model found **53 %**.

Two commands, in that order:

```
python -m mvur my-project     # phase 1: finders -> findings.jsonl
/mvur my-project              # phase 2: Claude Code judges and writes the report
```

## 1. Why multi-vendor

A single model has systematic blind spots — an entire class of bug it does not
look for, no matter how the prompt is phrased. Those blind spots are correlated
inside one model family and much less correlated across families. In the eval
below no single finder found more than 8 of the 15 bugs; together they covered
12.

**Finder to judge is the point, not the fan-out.** More models alone means more
false positives: the ensemble produced 151 findings for 15 bugs. What makes the
output usable is the second phase, where false positives die on *evidence*
rather than on prompt tuning:

- the judge reads the code at HEAD, not just the diff, so it sees the layer the
  finder could not — middleware that already validated, a DB constraint that
  already enforces the invariant, a lock that already serializes the race;
- a finding without cited lines and a concrete trigger never reaches the report;
- a finding may only be killed with counter-evidence (`file:line` or test
  output). "That is intentional" is not counter-evidence;
- agreement between finders is written into the report as a note ("reported by
  3 of 5"), but it never raises severity and is never proof. One finder with
  evidence beats three without.

Finders are deliberately not allowed to mark their own findings `confirmed` —
the schema downgrades that status on parse. Only the judge phase confirms.

## 2. How it works

```
git range (mvur/last..HEAD | base..head | --dirty)
        |
        v
context bundle = diff + changed files + callers of changed symbols
                 + related tests + CLAUDE.md + SECURITY.md, secrets redacted
        |
        v
N finders in parallel (one prompt dimension each: correctness, security,
contracts, testgap) -> JSONL, max 8 findings each, evidence rule enforced
        |
        v
out/<ts>-<repo>/ findings.jsonl + context.md + run_meta.json + raw-<finder>.txt
        |
        v
Claude judge (skill/mvur): dedup -> evidence gate -> adversarial verify
        |
        v
docs/reviews/review-<date>-<range>.md in the target repo + verdict JSON
        |
        v
python -m mvur <repo> --advance-tag --judge-json <file>   (mvur/last moves to HEAD)
```

Judge protocol and output contract in detail: [docs/how-it-works.md](docs/how-it-works.md).

## 3. Results (bug-replay eval)

Batch 4, 15 cases, August 2026 models:

| finder | cases | recall@top5 | recall (line) | recall (file) | findings/case | precision | off-target | cost $ | $/hit |
|---|---|---|---|---|---|---|---|---|---|
| deepseek-correctness | 15 | 0.533 (8) | 0.533 (8) | 0.933 (14) | 4.7 (70) | 0.114 | 28 | 0.0262 | 0.0033 |
| gemini-correctness (Cursor) | 14 (+1 fail) | 0.429 (6) | 0.429 (6) | 0.643 (9) | 2.0 (28) | 0.214 | 13 | 0.0 | 0.0 |
| gpt-contracts (Cursor) | 14 (+1 fail) | 0.357 (5) | 0.357 (5) | 0.571 (8) | 1.3 (18) | 0.278 | 7 | 0.0 | 0.0 |
| kimi-security [^1] | 15 | 0.2 (3) | 0.2 (3) | 0.6 (9) | 1.0 (15) | 0.2 | 6 | 0.5665 | 0.1888 |
| qwen-testgap (local Ollama) | 15 | 0.267 (4) | 0.267 (4) | 0.267 (4) | 1.3 (20) | 0.2 | 9 | 0.0 | 0.0 |
| ENSEMBLE | 15 | 0.8 (12) | 0.8 (12) | 0.933 (14) | 10.1 (151) | 0.079 | 63 | 0.5928 | 0.0494 |

[^1]: kimi-security ran through a direct API in this batch (hence the cost); the example config routes it through Cursor.

**Method.** 15 real bugs from 5 public repos (nginx-ui, 1Panel, manim, seanime,
jcode): from each fixing commit the faulty lines are known, `git blame` gives the
commit that introduced them, and MVUR reviews that commit's diff — exactly the
situation of "review the PR that introduced this bug". A hit is a finding in the
same file within 5 lines of the faulty lines; `precision` = line hits / all
findings, `off-target` = findings pointing at some other file entirely.
`recall@top5` only counts a hit among the finder's 5 strongest findings per case
(ranked by severity, then confidence) — the defence against a shotgun that hits
by volume.

**Caveats.** 15 cases is a small sample and the models are the August 2026
lineup, so treat the ordering as indicative, not as a benchmark. Finder
precision is low **by design** — the prompts ask for anything with a cited
execution path, and the judge phase is what makes the pile usable. Models used:
`deepseek-v4-flash`, `gemini-3.1-pro`, `gpt-5.6-sol-medium`, `kimi-k3-high` and
a local 35B qwen. The example config has moved on to newer models since; see the
December batch below. A cost of `0.0` in the table means the run was covered by a
Cursor subscription or ran locally, not that the model is free. The harness that
produced this table is in [eval/](eval/).

### December 2026: Ollama Cloud models

Batch 6, the same 15 cases, seven models served by Ollama Cloud. Every model ran
the `correctness` prompt with `reasoning_effort: none`:

| model | recall@top5 | recall (line) | recall (file) | findings/case | precision | off-target |
|---|---|---|---|---|---|---|
| minimax-m3 | 0.733 (11) | 0.733 (11) | 1.0 (15) | 5.4 (81) | 0.136 | 27 |
| kimi-k3.1-pro | 0.667 (10) | 0.667 (10) | 0.933 (14) | 2.3 (34) | 0.294 | 9 |
| mimo-v2.6-pro | 0.6 (9) | 0.6 (9) | 0.733 (11) | 1.9 (29) | 0.31 | 7 |
| deepseek-v4-pro | 0.467 (7) | 0.533 (8) | 0.867 (13) | 3.1 (46) | 0.174 | 15 |
| glm-5.4 | 0.467 (7) | 0.467 (7) | 0.6 (9) | 1.7 (26) | 0.269 | 13 |
| nemotron-3-ultra | 0.4 (6) | 0.467 (7) | 0.733 (11) | 2.1 (32) | 0.219 | 8 |
| mistral-large-4 | 0.4 (6) | 0.4 (6) | 0.6 (9) | 1.4 (21) | 0.286 | 8 |
| ENSEMBLE | 1.0 (15) | 1.0 (15) | 1.0 (15) | 17.9 (269) | 0.056 | 87 |

Together they hit all 15 bugs, at the price of 269 findings to judge. The example
config therefore takes only MiMo (highest precision) and Kimi (highest recall
among the precise ones). Kimi runs the `security` prompt there, a dimension this
batch did not measure. The caveats above apply here too, and the bugs come from
public repos, so a newer model may have seen the fixes in training.

## 4. Quick start

Requires Python 3.12+.

```bash
git clone <this-repo> mvur && cd mvur
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .

cp config/models.example.json config/models.json
cp config/repos.example.json  config/repos.json
```

`prompts/` and `config/` live **beside** the `mvur` package, not inside it, so the
editable install above (or simply running `python -m mvur` from the repo root) is
required — a copied-out `mvur/` directory alone will not find its prompts.

Edit `config/repos.json` so the key is the name you will type and `path` points
at your checkout. Edit `config/models.json` to keep only the finders you have
access to (`"enabled": false` switches one off). Then export the keys the enabled
finders name in `api_key_env`, for example:

```bash
export DEEPSEEK_API_KEY=...
export OLLAMA_API_KEY=...      # Ollama Cloud
export CURSOR_API_KEY=...
```

A first review needs a baseline tag — the runner refuses to guess one:

```bash
git -C /path/to/my-project tag mvur/last <baseline-commit>
python -m mvur my-project
```

```
python -m mvur <repo-name> [--range base..head] [--dirty] [--security] [--out DIR]
                           [--advance-tag --judge-json FILE] [--base-dir DIR]
```

- No range flag means `mvur/last..HEAD`. `--range base..head` reviews that
  range; `--dirty` reviews the uncommitted working tree against HEAD (untracked
  files are inlined too, with a warning).
- `--security` also runs the finders marked `"opt_in": true`. Use it when the diff
  touches login, sessions, permissions, secrets, cryptography, anything reachable
  from outside, or user input that reaches SQL, a shell or a template.
- Exit codes: **0** success (per-finder failures degrade gracefully and are
  reported in `run_meta.json`), **3** config/git/guard error with a readable
  message, **4** the pre-flight cost estimate exceeded `cost_ceiling_usd`.
- Output lands in `out/<timestamp>-<repo>/`: `findings.jsonl`, `context.md`
  (large), `run_meta.json`, and `raw-<finder>.txt` per finder for debugging
  parse failures. Every run also appends a line to `eval_log.jsonl`.

### The judge phase

```bash
cp -r skill/mvur ~/.claude/skills/mvur
export MVUR_HOME=/path/to/mvur          # the clone above, holding config/ and out/
```

Then, in Claude Code, from any project:

```
/mvur my-project
```

The skill runs the runner, judges the findings, writes
`docs/reviews/review-<date>-<range>.md` into the **target** repo and finally
advances `mvur/last` with `--advance-tag --judge-json`.

### Optional: merge reminder hook

`hooks/mvur_merge_reminder.py` prints a reminder when you are about to
`git merge`, or to `git push` something mentioning `main` or `master`, in an
MVUR-managed repo that has commits after `mvur/last` — or no `mvur/last` tag at
all, meaning it has never been reviewed. It never blocks (it always exits 0).
Register it in `.claude/settings.json`:

```json
{"hooks": {"PreToolUse": [{"matcher": "Bash",
  "hooks": [{"type": "command", "command": "python /path/to/mvur/hooks/mvur_merge_reminder.py"}]}]}}
```

Use `python3` instead of `python` on POSIX systems where `python` is not on `PATH`.

The hook looks for `config/repos.json` under `MVUR_HOME`, which defaults to the
parent of the `hooks/` directory the script sits in — the MVUR checkout, if you
leave it in place. **If you copy the hook somewhere else, set `MVUR_HOME`
explicitly** — otherwise it will not find the config and will stay silent.

## 5. Finder providers

Each entry in `config/models.json` is one finder: a model, a `dimension` (which
prompt from `prompts/` it runs — `correctness`, `security`, `contracts`,
`testgap`), and pricing used for the cost estimate and the cost ceiling. Keys are
resolved in this order: `api_key_literal` (which exists only for local endpoints
that need no auth at all), then the environment variable named by
`api_key_env`, then an optional `key_file`.

**`openai-compatible`** — any chat-completions endpoint: Ollama Cloud, OpenAI,
DeepSeek, Gemini's OpenAI-compatible API, OpenRouter, a local Ollama. Provider quirks go
into `extra_body` verbatim (the shipped DeepSeek entry disables thinking, which
otherwise eats `max_tokens` and returns empty content).

*Ollama Cloud* (`https://ollama.com/v1`, one key for models from many vendors) is
the simplest way to a multi-vendor line-up without Cursor. `GET /v1/models` lists
the IDs. Keep `"extra_body": {"reasoning_effort": "none"}`: with thinking on, our
runs came back empty. The price is 0 in the example because usage is drawn from
your plan; the cost ceiling cannot guard it.

*Local Ollama:* set `context_tokens` to the `num_ctx` the model really runs with.
Ollama truncates a longer prompt silently, and the result looks like a clean
review. With `context_tokens` set, a prompt that does not fit is **skipped** (shown
as `SKIPPED`, field `skipped` in `run_meta.json`) and a prompt the model cut to
less than about half is reported as a failure (a rough check from the token count). `timeout_s` raises the per-call timeout for slow models.

**`anthropic`** — Claude through the official SDK (`pip install -e .[anthropic]`).
The example `fable-security` finder is `opt_in`: in our use it was by far the most
expensive one, so it runs only with `--security`. `effort` sets the depth.

**`cursor-cli`** — one subscription, several model families. Check which models
your plan really includes, it changes. MVUR drives the official `cursor-agent` CLI in print mode
(`-p --output-format text --trust --model <id>`, prompt on STDIN), serializes
those calls because two concurrent agents race on the CLI config file, and
estimates token usage because the CLI does not report it — which is why the cost
column shows 0 for these finders. The binary itself is resolved via
`MVUR_CURSOR_AGENT` (a full path) or `cursor-agent` on `PATH`, falling back to
the default Windows install location. You use your own Cursor account through
the official CLI; check that your plan covers this usage. Setup:
[docs/cursor-setup.md](docs/cursor-setup.md).

## 6. Limitations

- **The judge phase requires Claude Code.** The runner alone gives you a pile of
  unverified findings; the second phase is what makes them worth reading.
- **The context builder is Python-centric.** The diff and every changed file up
  to 500 lines are inlined for any language, but the caller lookup and the
  related-test lookup only scan `*.py`. Other languages get the diff and the
  changed files, no callers.
- **8000 changed lines per run.** Above that the runner exits 3 and asks you to
  split the range — oversized bundles cost quality, not just money.
- **Windows was the first platform.** It is plain Python and git everywhere
  else; the only Windows-flavoured piece left is the `cursor-cli` provider's
  last-resort binary lookup, which falls back to the default Windows install
  path when `MVUR_CURSOR_AGENT` is unset and `cursor-agent` is not on `PATH`.
- **Local git ranges only.** No PR, forge or CI integration — MVUR reviews a
  range in a repo on your disk.
- Secrets are filtered out of the bundle (`.env`, `secrets/`, `*.pem`, `*.key`
  paths are dropped; key-shaped strings, password literals and "account / password"
  pairs are redacted). It is pattern matching, not a guarantee, and the diff still leaves
  your machine for every non-local finder. Do not point it at code you may not
  send to a third party.

## 7. Status

Published as-is from a working internal setup. Feedback and PRs welcome; no
support promise.

## License

MIT — see [LICENSE](LICENSE).
