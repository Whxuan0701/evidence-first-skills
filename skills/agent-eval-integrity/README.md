# Agent Evaluation Integrity

Audit an agent benchmark export before publishing a success-rate or latency
claim. The package is local-first and read-only: it makes the denominator,
autonomous versus human-assisted success, timeout/censoring policy, retry
deduplication, latency percentile scope, and frozen run conditions visible.

## Quick start

```bash
python3 skills/agent-eval-integrity/scripts/audit_eval_integrity.py episodes.jsonl \
  --spec evaluation-spec.json --output-dir ./evaluation-integrity \
  --fail-on-blocking --fail-on-unknown
```

Without a spec, explicit boolean `success` values are accepted. Conventional
status words are marked inferred. A timeout without `--timeout-policy` (or a
spec policy) is blocking and rates are withheld. Use `--json` for a machine
consumer and `--force` only when replacing named artifacts is authorized.

## What it checks

- logical episode IDs, explicit eligibility, duplicate attempts, and retry chains;
- success/failure/timeout/unknown outcomes and denominator counts;
- autonomous, human-assisted, and autonomy-unknown successes;
- nearest-rank P50/P95 from finite non-negative millisecond durations;
- condition fingerprints and missing/drifting model, prompt, dataset, or seed fields;
- source-line evidence, bounded secret/path redaction, and safe artifact writes.

The report distinguishes observed facts, inferred mappings, and unknowns. A
`null` metric is not zero. It never runs input commands, accesses the network,
reruns an evaluation, computes confidence intervals, or submits a leaderboard
result.

Read `references/input-schema.md` for accepted JSON shapes and
`references/output-contract.md` for finding and exit-code details.
