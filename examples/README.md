# Examples

## `nginx-ui-b6cbc34/` — a real MVUR review of a bug-introducing commit

Target: [0xJacky/nginx-ui](https://github.com/0xJacky/nginx-ui) commit `b6cbc34e` ("fix: fail to
control nginx", Dec 2023). Later history shows it introduced an off-by-one in the nginx log-level
constants, fixed upstream in `f5bf6af0` — so the "answer" is known and you can check the judge's work.

Produced with the shipped example config (DeepSeek direct API + three models through the Cursor
CLI + a local Ollama model), `verify_mode: static`:

```
git -C nginx-ui checkout b6cbc34e
python -m mvur nginx-ui-demo --range b6cbc34e~1..b6cbc34e --out examples/nginx-ui-b6cbc34
```

then the judge phase in Claude Code (`/mvur nginx-ui-demo`, following `skill/mvur/SKILL.md`).

- `review.md` — the judge's report (4 confirmed verdicts across 2 root causes, 1 needs verification,
  7 disproved/discarded, with the citations for every verdict)
- `findings.jsonl` — the 12 raw finder outputs, untouched
- `run_meta.json` — per-finder tokens, cost, parse errors

`context.md` and the `raw-<finder>.txt` files a real run also writes were removed from the
shipped example — they are bulky and add nothing once the findings are in.

Finder run: 208 s, $0.0008 of metered API plus Cursor subscription usage. The confirmed finding
matches the upstream fix; two finders (gemini, gpt) found it independently, and the judge confirmed
it from the API call sites rather than from their agreement.
