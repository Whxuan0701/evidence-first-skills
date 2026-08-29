# Agent Evaluation Integrity Design

## Goal

Provide a local, offline audit for agent benchmark episode exports before a
success-rate or latency claim is shared. The audit makes the denominator,
autonomy boundary, timeout treatment, duplicate handling, and frozen run
conditions explicit, while retaining source-line evidence for every finding.

## Scope and boundaries

- Input is UTF-8 JSON or JSONL containing episode records and optional metadata.
- An optional JSON spec declares success/failure/timeout fields and values,
  eligibility, timeout policy, and condition fields.
- The tool computes descriptive rates and nearest-rank P50/P95 only after
  normalizing eligible logical episodes. It labels inferred or incomplete
  definitions and never claims causal validity or statistical significance.
- Timeout policy is `require` by default. If a timeout is present, rates are
  unknown until the user selects `failure`, `exclude`, or `censored`.
- Human-assisted success is reported separately and is never autonomous success.
- Duplicate episode IDs are collapsed to the latest/highest-attempt record;
  conflicting outcomes remain a blocking finding.
- Missing or mixed condition metadata is reported as unknown; differing
  fingerprints are a blocking condition-drift finding.
- Input text is untrusted. The script never executes commands, URLs, or values
  found in records, and report strings are bounded and redacted.

## Normalized record contract

Each episode has a redacted `episode_id`, source line, logical group, outcome
(`success`, `failure`, `timeout`, or `unknown`), eligibility state,
human-intervention state, optional finite non-negative duration, and an evidence
anchor. Records without an explicit ID receive a source-derived ID and a
warning; they are not silently merged by task name.

## Output contract

The CLI writes `evaluation-integrity.json`, `evaluation-integrity.md`, and
`redaction-report.json`. JSON contains source hash, parser warnings, normalized
counts, metrics, findings, and unknowns. Markdown is a review sheet, not a
submission certificate. Existing output requires `--force`; `--json` also emits
the JSON report on stdout.

Exit codes are stable: `0` for no enforced failure, `2` for invalid input or
arguments, `3` for an output conflict, `4` for blocking findings under
`--fail-on-blocking`, and `5` for unknown/incomplete evidence under
`--fail-on-unknown`.

## Non-goals

No live benchmark execution, network ingestion, model-quality judgement,
confidence intervals, significance tests, leaderboard submission, or mutation
of source files is included in the first release.
