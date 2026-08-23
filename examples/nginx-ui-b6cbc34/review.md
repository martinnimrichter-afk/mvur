# MVUR review — nginx-ui `b6cbc34e~1..b6cbc34e` 2026-08-23

Target: [0xJacky/nginx-ui](https://github.com/0xJacky/nginx-ui), commit `b6cbc34e` "fix: fail to control nginx" (2023-12-06).
This is a **bug-replay** case: the commit is known (from later history) to have introduced an
off-by-one in the nginx log-level constants, fixed upstream in `f5bf6af0` "fix(nginx): correct log
level iota off-by-one error". The finders did not know that; the judge (Claude) verified every
finding against the real code at `b6cbc34e`, not just the diff.

Finder set: `deepseek-correctness` (DeepSeek V4 flash, direct API), `gemini-correctness-cursor`
(gemini-3.1-pro), `gpt-contracts-cursor` (gpt-5.6-sol-medium), `kimi-security-cursor`
(kimi-k3-high) — the last three through the Cursor CLI — and `ollama-testgap` (a local 35B qwen).
`verify_mode: static` (judge reads code, runs nothing).

## Summary

The diff replaces shell invocations with direct `exec.Command` calls and adds an `Unknown = -1`
level. Two finders (gemini, gpt) independently caught the real regression: `Unknown = -1` placed
*before* `Debug = iota` shifts every named level by one while `GetLogLevel` keeps returning
zero-based slice indexes, so every `>= nginx.Warn` / `> nginx.Warn` check in the API layer stops
firing. The judge confirmed it from the call sites and the upstream fix confirms it too. One
pre-existing bug outside the diff (`exec.Command("/bin/sh -c", cmd)`) was also found and is
real, and one plausible race in the new `Restart()` stays open. Five findings were disproved
with citations; three were discarded at the evidence gate. 12 findings in, 4 confirmed
(one root cause reported by three finders in three findings, plus one pre-existing bug), 1 needs
verification, 7 disproved/discarded.

## CONFIRMED findings

### Log-level constants shifted by one; warning/error detection in the API layer silently stops working [high]

- **File:** `internal/nginx/log.go:9-18`
- **Impact:** `Unknown = -1` is the first line of the `const` block, so `Debug = iota` evaluates
  with `iota == 1`: `Debug=1 … Warn=4 … Emerg=8`. `GetLogLevel` (`log.go:24-31`) returns the
  index into `logLevel` (`debug=0 … warn=3 … emerg=7`). Every comparison against the named
  constants is now off by one: `api/config/add.go:45` and `api/config/modify.go:43`
  (`GetLogLevel(output) >= nginx.Warn`) treat a `warn` line (3) as below `Warn` (4);
  `api/sites/domain.go:258,268,302,312,351` (`> nginx.Warn`) treat an `error` line (4) as not
  above `Warn` (4). Result: configuration saves and site enable/disable that produce nginx
  warnings or errors are reported as success.
- **Trigger:** any `nginx -t` / `nginx -s reload` output containing `warn`, `error`, `crit`,
  `alert` or `emerg`, reaching one of the call sites above.
- **Evidence:** `log.go:9 Unknown = -1`, `log.go:10 Debug   = iota`, `log.go:27 return k`,
  `api/config/add.go:45 if nginx.GetLogLevel(output) >= nginx.Warn {`. Upstream fix `f5bf6af0`
  moves `Unknown` out of the block ("The values below must stay aligned with the indexes of
  logLevel") and adds `log_level_test.go`.
- **Suggested fix:** declare `const Unknown = -1` outside the iota block (as upstream did), and
  add a test that pins `GetLogLevel("warn") == Warn`.
- **Reported by:** gemini-correctness-cursor (`-001`, confidence 1.0), gpt-contracts-cursor
  (`-001`, reported as `needs_verification` because it could not see the call sites),
  ollama-testgap (`-004` — the missing-test angle of the same root cause). 3 of 5 finders;
  the judge's confirmation rests on the call sites, not on the agreement.

### `execShell` passes `"/bin/sh -c"` as the executable name — custom commands can never run [medium, pre-existing]

- **File:** `internal/nginx/nginx.go:11-18`
- **Impact:** `exec.Command("/bin/sh -c", cmd)` looks up an executable literally named
  `/bin/sh -c`; it does not exist, so every configured `TestConfigCmd` / `ReloadCmd` /
  `RestartCmd` fails with `exec: "/bin/sh -c": file does not exist`. The defaults (the new
  `execCommand` paths) are unaffected.
- **Trigger:** any non-empty `settings.NginxSettings.{TestConfigCmd,ReloadCmd,RestartCmd}`.
- **Evidence:** `nginx.go:12 bytes, err := exec.Command("/bin/sh -c", cmd).CombinedOutput()`.
  Judge note: the line is **not introduced by this diff** (present in `b6cbc34e~1`); upstream
  replaced it in the very next commit touching this file (`6fa90a15`), and today's
  `internal/nginx/exec.go:22` returns `"/bin/sh", []string{"-c", cmd}`.
- **Suggested fix:** `exec.Command("/bin/sh", "-c", cmd)`.
- **Reported by:** deepseek-correctness (`-003`). Confirmed as a real defect in the reviewed
  tree, flagged as out-of-diff so the reader can weigh it accordingly.

## PROBABLE findings (needs_verification)

### `Restart()` starts nginx immediately after `nginx -s stop` returns — possible "Address already in use" [high]

- **File:** `internal/nginx/nginx.go:59-61`
- **Why unconfirmed:** `nginx -s stop` sends a signal to the master process and returns before
  the workers have exited and the listening sockets are closed; starting `nginx` right after it
  can fail to bind. The code has no wait/poll between the two calls, so the claim is plausible
  from reading alone, but `verify_mode` is `static` and confirming it needs a running nginx.
  Nothing in the tree disproves it; the upstream history later reworked `Restart()`
  (`45a68112` "fix(docker): nginx restart always output network error"), which is consistent
  with the finding but not proof of it.
- **Reported by:** gemini-correctness-cursor (`-002`).

## Judge's own findings (not an independent voice)

None.

## Appendix: disproved + discarded

- **deepseek-correctness-001** "Restart() … if the stop command fails" — disproved. The stop
  command's output including the error text is appended to `out` (`nginx.go:21-25`) and
  returned to the API caller (`api/nginx/control.go:26-31`, surfaced through `GetLogLevel`);
  proceeding to start nginx after a failed stop (nginx not running) is the intended outcome of a
  restart. The title also contradicts its own impact text.
- **deepseek-correctness-002** / **ollama-testgap-001** "reopen → stop+start breaks graceful
  reload semantics" — disproved. The previous `nginx -s reopen` only reopens log files (nginx
  signal semantics); it never restarted anything, which is what the commit title "fix: fail to
  control nginx" fixes. Graceful reload is a separate function, `Reload()` → `nginx -s reload`
  (`nginx.go:47`), unchanged.
- **deepseek-correctness-004** "GetLogLevel() now returns -1 for empty output" — disproved. The
  `return -1` at `log.go:30` is unchanged by this diff (the diff touches only lines 9-10); the
  behaviour for empty output is identical before and after.
- **ollama-testgap-002** "execCommand() has no tests" — discarded at the evidence gate: no
  concrete regression scenario for a four-line wrapper around `exec.Command`.
- **ollama-testgap-003** "GetLogLevel() returns -1 … no test" — discarded at the evidence gate:
  the `-1` path is pre-existing and untouched by this diff, so there is no regression scenario
  tied to the change.
- **ollama-testgap-005** "output concatenation when stop has no output" — discarded at the
  evidence gate: no defect described, the concatenated output is exactly what is shown to the
  user.

## Finder failures

- `kimi-security-cursor`: 0 findings, 2 parse errors — the model answered in prose ("No findings
  meet the evidence bar in this diff") instead of an empty output. Substantively correct for a
  security pass on this diff; the contract violation is harmless here.
- `ollama-testgap`: 5 findings, 8 parse errors — blank/prose lines interleaved with valid JSONL;
  all five JSON lines parsed.

## Metrics

| Finder | Findings | Errors | Tokens in | Tokens out | Cost (USD) |
|---|---|---|---|---|---|
| deepseek-correctness | 4 | 0 | 3521 | 999 | 0.0008 |
| gemini-correctness-cursor | 2 | 0 | 3038 | 416 | 0 (Cursor plan) |
| gpt-contracts-cursor | 1 | 0 | 3070 | 290 | 0 (Cursor plan) |
| kimi-security-cursor | 0 | 2 | 6362 | 335 | 0 (Cursor plan) |
| ollama-testgap | 5 | 8 | 7223 | 2780 | 0 (local) |

**Total cost:** 0.0008 USD (plus Cursor subscription usage; Cursor token counts are estimated as `len // 4`)
**Run time:** 208 s (Cursor calls are serialized)

## Verdicts (as recorded for the eval log)

```json
{
  "verdicts": {
    "gemini-correctness-cursor-001": "confirmed",
    "gpt-contracts-cursor-001": "confirmed",
    "ollama-testgap-004": "confirmed",
    "deepseek-correctness-003": "confirmed",
    "gemini-correctness-cursor-002": "needs_verification",
    "deepseek-correctness-001": "disproved",
    "deepseek-correctness-002": "disproved",
    "ollama-testgap-001": "disproved",
    "deepseek-correctness-004": "disproved",
    "ollama-testgap-002": "disproved",
    "ollama-testgap-003": "disproved",
    "ollama-testgap-005": "disproved"
  },
  "confirmed": 4,
  "disproved": 7,
  "needs_verification": 1
}
```
