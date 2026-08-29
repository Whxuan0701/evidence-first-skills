# Output Contract

The command writes three files under the requested output directory:

- `evaluation-integrity.json`: stable machine-readable report.
- `evaluation-integrity.md`: compact human review sheet.
- `redaction-report.json`: counts of redactions and truncated strings.

Existing named artifacts require `--force`. `--json` additionally prints the
JSON report to stdout. The input is never rewritten, and symlinked output
directories or artifacts are rejected.

## Report fields

`summary` records raw records, logical episodes, excluded eligibility, retry
groups, observed timeouts, timeout policy, and success-definition state.
`parser_warnings` retains bounded parser codes and source lines; metadata
conflicts are blocking findings.
`metrics` records the effective denominator, success/failure/timeout/unknown
counts, total and autonomous/human-assisted rates, and nearest-rank latency
P50/P95. A `null` rate means the evidence or policy does not support that
claim; it is not zero.

Every finding has a stable `finding_id`, `code`, `severity`,
`classification` (`observed`, `inferred`, or `unknown`), a bounded message, and
source-anchored evidence objects containing `episode_id` and `source_line`.
Parser warnings use a synthetic `parser-line-NNNN` episode anchor. Common codes
include:

| Code | Severity | Meaning |
| --- | --- | --- |
| `MISSING_EPISODE_ID` | warning | Records are kept separate by source line. |
| `DUPLICATE_EPISODE_CONFLICT` | blocking | A logical episode has conflicting outcomes. |
| `DUPLICATE_ELIGIBILITY_CONFLICT` | blocking | Repeated records disagree on denominator eligibility. |
| `DUPLICATE_CONDITION_CONFLICT` | blocking | Repeated records disagree on frozen conditions. |
| `RETRY_CYCLE` | blocking | Retry links contain a directed cycle. |
| `METADATA_CONFLICT` | blocking | JSONL run metadata changes across payload blocks. |
| `MISSING_ELIGIBILITY` | blocking | Mixed eligibility coverage leaves records out of the denominator. |
| `TIMEOUT_POLICY_REQUIRED` | blocking | Timeouts exist without an explicit treatment. |
| `MISSING_SUCCESS_DEFINITION` | blocking | No usable outcome definition exists. |
| `INFERRED_SUCCESS_DEFINITION` | warning | Conventional status words were used without a declared rule. |
| `MISSING_AUTONOMY_EVIDENCE` | warning | Autonomous rate cannot be separated from assisted success. |
| `CONDITION_DRIFT` | blocking | Selected frozen-condition fingerprints differ. |
| `INCOMPLETE_CONDITIONS` | warning/blocking | Condition fields are missing. |

The report calls this condition drift when the selected run-condition values
change across eligible episodes.

## Exit codes

| Code | Meaning |
| ---: | --- |
| `0` | Audit completed; no requested enforcement failed. |
| `2` | Invalid, empty, unsupported, or unreadable input/spec. |
| `3` | Output conflict or unsafe output path. |
| `4` | Blocking finding with `--fail-on-blocking`. |
| `5` | Unknown/inferred evidence with `--fail-on-unknown`. |

Exit code `4` takes precedence when both enforcement flags are supplied.
Unknown values and `null` metrics require human review. The report is not a
statistical significance test or a model-quality verdict.
