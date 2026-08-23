# MVUR bug-replay eval

Calibrate finders on public repos **with the answer key in hand**: from a fix commit
we know which lines were faulty; `git blame` tells us which commit introduced them;
MVUR reviews that commit's diff (`intro~1..intro`) — exactly the situation of
"review the PR that introduced the bug".

```
python eval/replay_select.py --urls repos.txt --limit-repos 15 --per-repo 3   # -> cases.jsonl
python eval/replay_run.py --budget 30                                        # -> results.jsonl, REPORT.md
python eval/replay_run.py --report-only                                      # re-render REPORT.md only
python eval/replay_run.py --rescore                                          # re-score out/ after a scoring change
python -m pytest tests/test_replay_lib.py -q
```

Both scripts run the runner with the interpreter that runs them, so use the same
Python (or virtualenv) you installed MVUR into.

## Setup

- `repos.txt` is a file **you create**: one GitHub repo URL per line, nothing else.
- `eval/config/models.json` must be **created too** — a copy of `config/models.json`
  with a lower `cost_ceiling_usd` (we use $1/run). The eval runs with
  `--base-dir eval/`, so the production config is left untouched.
- `eval/config/repos.json` is written by `replay_run.py` itself, one entry per case.
- `repos/` clones (`--filter=blob:none`), `out/<case>/` findings+context+run_meta,
  `results.jsonl`, `cases.jsonl` and `REPORT.md` are all gitignored.

## Scoring

- Hit = a finding in the same file within ±5 lines of the introduced faulty lines.
  "Off-target" = FP candidates (sample-check them — some may be real other bugs).
- Metrics per finder + ENSEMBLE: recall (line/file/top5), finding count, off-target, cost, $/hit.
- The eval keeps findings down to confidence 0.3 (`MIN_CONFIDENCE` in `replay_lib.py`)
  even though the finder prompt asks for ≥0.5: the point is to measure the recall of
  what the model **actually emits**, not of what it was told to emit — a real hit
  reported at 0.4 is still a hit the judge would have seen, and silently dropping it
  would flatter the prompt instead of measuring the model.
