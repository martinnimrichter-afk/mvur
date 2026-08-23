# OUTPUT CONTRACT

You must respond with **JSONL only**: exactly one JSON object per line, one
line per finding, and nothing else. Do not wrap the output in a markdown
code fence (no ` ```json ` / ` ``` `). Do not add prose before, between, or
after the lines. Do not add trailing commas or comments.

An **empty output is a valid answer**. If you find nothing that meets the
evidence rule below, output nothing — do not invent findings to have
something to say.

## Fields (one JSON object per line)

| field | type | notes |
|---|---|---|
| `status` | string | `probable` or `needs_verification` only. **Never** `confirmed` — that status is reserved for the human/judge phase; a finder that self-confirms will be downgraded automatically. |
| `severity` | string | one of `blocker`, `critical`, `high`, `medium`, `low`, `info` |
| `confidence` | number | 0.0–1.0, your own calibrated confidence |
| `category` | string | short label for the kind of issue (e.g. `correctness`, `security`, `contracts`, `testgap`) |
| `title` | string | one line, specific to this finding, not a generic category name |
| `path` | string | file path as it appears in the diff/context |
| `start_line` | integer | first affected line |
| `end_line` | integer | last affected line (may equal `start_line`) |
| `impact` | string | what actually breaks, for whom, under what condition |
| `trigger` | string | the concrete input, call, or sequence that reaches this code |
| `evidence` | array of strings | concrete cited lines, e.g. `"a.py:42 if not x:"` — quote what you actually read |
| `fix` | string | optional; a concrete suggested fix, only if you have one worth stating |
| `dedupe_key` | string | optional; stable key if you want to help merge duplicate findings across dimensions |

## Output budget (hard limits)

- **At most 8 findings per response.** If you see more, keep the 8 with the
  highest real-world impact and drop the rest — do not append them as
  low-severity filler.
- **One finding per root cause.** Do not enumerate input-type permutations
  or call-site variants of the same defect ("X with verts as int raises
  TypeError", "X with verts as None raises TypeError", ...). If several
  lines share one cause, report it once and cite the lines in `evidence`.
- **Omit findings with `confidence` below 0.5.** A long list of 0.5-confidence
  "may" / "might" items is noise for the reviewer, not coverage.
- Anything you cannot tie to a concrete execution path belongs in one
  `needs_verification` item at most, not in many.

## Evidence rule

Create a finding **only if you can cite a concrete execution path and exact
lines** that support it. If you suspect a problem but cannot point to the
specific lines and the path that reaches them, set `status` to
`needs_verification` instead of `probable` — do not omit it, but do not
overstate your certainty either. Vague, speculative, or "this looks
risky in general" observations without a cited path are not findings.
