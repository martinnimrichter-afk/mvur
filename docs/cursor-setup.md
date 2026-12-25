# Cursor as a finder source

The `cursor-cli` provider runs the official `cursor-agent` CLI in print mode
instead of calling a chat-completions API — Cursor exposes no such endpoint, only
the CLI. One subscription then covers several model families at once.

You use your own Cursor account through the official CLI. Check that your plan
covers this usage before pointing a batch of reviews at it.

## 1. Install the CLI

Install `cursor-agent` from Cursor and confirm it starts. MVUR finds the CLI in
this order: the `MVUR_CURSOR_AGENT` env var (a full path to the binary), then
`cursor-agent` on `PATH`, then the default Windows install location
`%LOCALAPPDATA%\cursor-agent\agent.cmd`. On another platform, or with a custom
install path, either put `cursor-agent` on `PATH` or set `MVUR_CURSOR_AGENT`;
nothing else in the provider is platform-specific.

## 2. Authenticate

Log in once with `cursor-agent login` (check `cursor-agent --help` if it has been
renamed), and — separately — make `CURSOR_API_KEY` available to MVUR:

```bash
export CURSOR_API_KEY=...
```

MVUR resolves that variable through the finder's `api_key_env` at config load
time and passes it into the `cursor-agent` subprocess environment. A CLI login on
its own is **not** enough: if `CURSOR_API_KEY` is unset (and no `key_file` is
configured), loading `config/models.json` fails before any review starts.

## 3. Pick model ids

`cursor-agent models` lists the ids your plan can use (again, `cursor-agent
--help` if the command has moved). Whatever it prints goes verbatim into the
`model` field of a finder entry:

```json
{
  "name": "composer-contracts-cursor",
  "provider": "cursor-cli",
  "base_url": "",
  "api_key_env": "CURSOR_API_KEY",
  "model": "composer-2.5",
  "dimension": "contracts",
  "max_output_tokens": 8000,
  "price_in_per_m": 0,
  "price_out_per_m": 0,
  "enabled": true
}
```

`base_url` is unused for this provider. Keep the prices at 0: the CLI reports no
token usage, so MVUR estimates it (characters / 4) and the estimate exists only
to fill in `run_meta.json`. The resulting cost of `$0.00` means "covered by the
subscription", not "free" — and it also means the `cost_ceiling_usd` gate cannot
protect you here. Your Cursor plan is the only limit that applies.

## 4. Dimension to model mapping

Batch 4 of the bug-replay eval used this split, one model family per dimension:

| dimension | model | source |
|---|---|---|
| `correctness` | `deepseek-v4-flash` | direct API |
| `correctness` | `gemini-3.1-pro` | Cursor |
| `contracts` | `gpt-5.6-sol-medium` | Cursor |
| `security` | `kimi-k3-high` | direct API |
| `testgap` | a local 35B qwen | local Ollama |

Two finders on `correctness` is intentional: it is the dimension that produced
the most real hits, and the two models disagree often enough to be worth paying
for. See the results table in the [README](../README.md) for what each of them
actually caught, and for the newer models the example config uses now.

## 5. How the calls are made

Each finder call runs:

```
cursor-agent -p --mode ask --output-format text --trust --model <id>
```

with the assembled prompt on **STDIN** — not as an argument, because a diff
bundle blows past the Windows command-line length limit. `--trust` is required
for headless use; without it a workspace-trust prompt blocks the run forever. The
process runs with a fresh, empty temporary directory as its working directory, so
`--trust` applies to nothing in your repo. `--mode ask` keeps the agent read-only:
print mode otherwise has write and shell tools, and a reviewed diff is untrusted
input. It is not a sandbox; do not review a hostile diff on a machine that holds
secrets.

Per-call timeout is 900 s.

## 6. Serialization and retries

**Calls are serialized.** Two `cursor-agent` processes race on writing the CLI's
own config file and one of them dies with a rename error, so all `cursor-cli`
finders share a lock and run one after another. Non-Cursor finders still run in
parallel alongside them. Practical consequence: three Cursor finders make a run
roughly three times as long as one, and that is the dominant term in wall-clock
time for a typical bundle.

**Empty output is retried.** The CLI sometimes exits 0 with nothing on stdout.
MVUR treats that as a retryable error rather than "no findings" — a silent zero
would look exactly like a clean review — and retries the call once after a
backoff. A non-zero exit code is reported with the first 300 characters of
stderr and marks that finder `failed` in `run_meta.json`; the remaining finders
still produce a review. The CLI also updates itself in place: a call that hits the
launcher while it is being rewritten is recognised and retried too.

If a Cursor finder fails on every run, check in this order: the model id is still
offered by your plan, `CURSOR_API_KEY` is set in the environment MVUR runs in,
the CLI starts interactively at all, and the resolved binary (`MVUR_CURSOR_AGENT`,
else `cursor-agent` on `PATH`, else the default Windows location) matches your
install.
