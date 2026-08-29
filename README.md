# Evidence First Skills

Small, local-first Codex skills for turning messy operational inputs into
auditable artifacts. Each package keeps its scripts, references, tests, and
interface metadata together.

## Available skills

| Package | Use it when | Main output |
| --- | --- | --- |
| `agent-run-postmortem` | A completed local agent run needs evidence-bounded diagnosis | Source-anchored postmortem and regression cases |
| `agent-eval-integrity` | A benchmark export needs denominator, autonomy, timeout, retry, latency, or condition-drift review | Integrity JSON, Markdown review sheet, and redaction report |

## Quick start

```bash
git clone https://github.com/Whxuan0701/evidence-first-skills.git
cd evidence-first-skills
```

Keep the complete `skills/` tree. Copying only `SKILL.md` omits the scripts,
references, tests, and interface metadata that make a package usable.

### Agent run postmortem

```bash
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

The command writes `postmortem.md`, `timeline.json`,
`regression-cases.yaml`, and `redaction-report.json`. Existing files require
`--force` and explicit authorization.

### Agent evaluation integrity

```bash
python3 skills/agent-eval-integrity/scripts/audit_eval_integrity.py episodes.jsonl \
  --spec evaluation-spec.json --output-dir ./evaluation-integrity \
  --fail-on-blocking --fail-on-unknown
```

The audit separates autonomous from human-assisted success, makes timeout and
censored records explicit, collapses declared retries, and checks frozen
condition fingerprints. Retry cycles and conflicting duplicate metadata block
the audit. It never executes untrusted input. When timeouts are
present, choose one explicit policy such as `--timeout-policy failure`,
`--timeout-policy exclude`, or `--timeout-policy censored`; use `--force` only
when replacing named output artifacts is authorized.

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

Both skills report observations, bounded interpretations, and explicit
unknowns. They do not prove a root cause, statistical significance, model
quality, or autonomous capability when human intervention was required.

## Development

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 -m unittest discover -s skills/agent-eval-integrity/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

Contributions should add a failing fixture/test before changing behavior and
must keep all derived artifacts redacted.

## Roadmap

- `renewal-deadline-auditor` (planned)
- `creator-deal-auditor` (planned)

These roadmap names are not implemented packages.
