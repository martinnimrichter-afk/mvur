# MVUR bug-replay eval

Calibrate finders on public repos **with the answer key in hand**: from a fix commit
we know which lines were faulty; `git blame` tells us which commit introduced them;
MVUR reviews that commit's diff (`intro~1..intro`) — exactly the situation of
"review the PR that introduced the bug".

```
.venv\Scripts\python eval\replay_select.py --urls repos.txt --limit-repos 15 --per-repo 3   # -> cases.jsonl
.venv\Scripts\python eval\replay_run.py --budget 30                                          # -> results.jsonl, REPORT.md
.venv\Scripts\python -m pytest tests/test_replay_lib.py -q
```

- `config/models.json` = a copy of the production one with a $1/run cap (the production
  config is left untouched).
- `repos/` clones (`--filter=blob:none`), `out/<case>/` findings+context+run_meta, all gitignored.
- Hit = a finding in the same file within ±5 lines of the introduced faulty lines.
  "Off-target" = FP candidates (sample-check them — some may be real other bugs).
- Metrics per finder + ENSEMBLE: recall (line/file), finding count, off-target, cost, $/hit.
