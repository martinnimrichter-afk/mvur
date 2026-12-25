# MVUR review — {{repo}} {{range}} {{date}}

## Summary

{{summary_2_to_4_sentences}}

## CONFIRMED findings

_Sorted by severity, descending (blocker → critical → high → medium → low → info)._

### {{finding_title}} [{{severity}}]

- **File:** `{{path}}:{{start_line}}-{{end_line}}`
- **Impact:** {{impact}}
- **Trigger:** {{trigger}}
- **Evidence:** {{evidence}}
- **Suggested fix:** {{fix}}
- **Reported by:** {{finder_list}}

<!-- repeat this block per finding -->

## PROBABLE findings (needs_verification)

_Findings that passed the evidence gate but could be neither confirmed nor disproved._

### {{finding_title}} [{{severity}}]

- **File:** `{{path}}:{{start_line}}-{{end_line}}`
- **Why unconfirmed:** {{needs_verification_reason}}

<!-- repeat this block per finding -->

## Judge's own findings (not an independent voice)

_Findings I added myself, beyond verifying the vendor findings. Take them with a grain of salt — I am
not an independent extra finder, I have already seen the other finders' output, so this section does
not carry the same weight as CONFIRMED above._

### {{finding_title}} [{{severity}}]

- **File:** `{{path}}:{{start_line}}-{{end_line}}`
- **Impact:** {{impact}}
- **Evidence:** {{evidence}}

<!-- repeat this block per finding, or write "None." -->

## Appendix: disproved + discarded

_One line per finding: title — reason (with a citation of the counter-evidence when disproved)._

- {{title}} — {{reason}}

## Finder failures

_Who did not answer / failed / was skipped (from `run_meta.json`, fields `errors`, `failed`, `skipped`)._

- {{finder}}: {{error}}

## Metrics

| Finder | Findings | Errors | Tokens in | Tokens out | Cost (USD) |
|---|---|---|---|---|---|
| {{finder}} | {{findings_count}} | {{errors_count}} | {{tokens_in}} | {{tokens_out}} | {{cost_usd}} |

**Total cost:** {{total_cost_usd}} USD
**Run time:** {{duration_s}} s
