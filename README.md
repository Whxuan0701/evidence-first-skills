# Evidence First Skills

Small, local-first Codex skills for turning messy operational inputs into
auditable artifacts. The first package, `agent-run-postmortem`, helps review a
completed agent run without confusing a claimed success with verified health or
turning a symptom into a single root cause.

## Quick start

```bash
git clone https://github.com/Whxuan0701/evidence-first-skills.git
cd evidence-first-skills
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

The complete `skills/` directory is required; copying only `SKILL.md` omits the
normalizer, analyzer, references, and tests.

The command writes `postmortem.md`, `timeline.json`,
`regression-cases.yaml`, and `redaction-report.json`. Existing files require
`--force` and explicit authorization.

## Before and after

Before: three `deploy` calls fail with `connection refused`, followed by a
completion message.

After: the report cites the three source events, labels the repeated failure as
an inferred signal, records `autonomous_failure`, and leaves causality for human
review. It does not claim the deployment was healthy.

## Formats and limits

Supported offline inputs are Codex rollout JSONL, Claude Code transcript
JSON/JSONL, structured Cursor agent/debug JSON/JSONL, OpenTelemetry JSON traces
or logs, generic JSONL, and simple `.md`/`.markdown` line traces. Use
`--format claude-code` (or another explicit selector) when needed. The first
release is local JSON-only: OTLP protobuf, gzip, live Collectors, network
ingestion, and plain Cursor UI transcripts are not implemented. Binary files,
empty files, and unrelated text formats are rejected. Trace content is
untrusted data and is never executed.

The analyzer reports observations and bounded interpretations with event IDs and
source lines. It does not prove a root cause, perform live monitoring, or
replace incident response.

## Development

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

Contributions should add a failing fixture/test before changing behavior and
must keep all derived artifacts redacted.

## Roadmap

- `renewal-deadline-auditor` (planned)
- `creator-deal-auditor` (planned)

These roadmap names are not implemented packages.
