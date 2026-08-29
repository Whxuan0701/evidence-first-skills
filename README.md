# Evidence First Skills

Small, local-first Codex skills for turning messy operational inputs into
auditable artifacts. Each package keeps its deterministic scripts, references,
tests, and interface metadata together.

## Available skills

| Package | Use it when | Main output |
| --- | --- | --- |
| `agent-run-postmortem` | A completed local agent run needs evidence-bounded diagnosis | Source-anchored postmortem and regression cases |
| `supplement-integrity` | A manuscript and its Supplementary/Extended Data upload package need a preflight | Markdown review sheet, JSON findings, and SHA-256 manifest |

New packages should include a `manifest.yaml` with top-level
`required_files` and/or `required_directories` lists. Paths must be relative to
the package; `SKILL.md` is always required. Packages without a manifest keep the
legacy validator contract for backward compatibility.

## Quick start

Clone the repository and keep the complete `skills/` tree. Copying only a
`SKILL.md` omits the scripts, references, tests, and metadata that make a
package usable.

### Agent run postmortem

```bash
python3 skills/agent-run-postmortem/scripts/analyze_run.py TRACE.jsonl \
  --output-dir ./postmortem-output --format auto
```

The command writes `postmortem.md`, `timeline.json`,
`regression-cases.yaml`, and `redaction-report.json`. Existing files require
`--force` and explicit authorization.

### Supplement integrity

```bash
python3 skills/supplement-integrity/scripts/audit_supplement_integrity.py \
  --manuscript manuscript.tex \
  --supplement-dir Supplementary \
  --output-dir ./supplement-integrity
```

Use `--fail-on-blocking --fail-on-unknown` in a fail-closed submission gate and
`--json` for machine-readable stdout. Existing reports require `--force` to
replace. The checker is read-only and rejects an output directory inside the
upload package. Bare `S1.png` names and wrapped multi-line captions are
supported; `UNKNOWN` is never a pass.

## Evidence boundaries

Generated reports can contain source excerpts, filenames, captions, absolute
paths, or other private material. Review and redact them before sharing, and
do not commit real reports from private inputs to this public repository.

These skills report observed facts, bounded interpretations, and explicit
unknowns. A failed manuscript or supplement hash is `UNKNOWN`, never a clean
integrity result. They do not execute commands found in input files, upload or rewrite
source material, prove a single root cause, infer scientific validity, or
replace human review of journal-specific policy and rendered content.

The postmortem parser supports local Codex, Claude Code, Cursor, OpenTelemetry JSON,
generic JSONL, and Markdown traces. OTLP protobuf, gzip, live collectors,
network ingestion, and plain Cursor UI text are not implemented.

## Development

```bash
python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v
python3 -m unittest discover -s skills/supplement-integrity/tests -p 'test_*.py' -v
python3 scripts/validate_all.py --root .
```

Contributions should add a failing fixture or contract test before changing
behavior, and must keep derived artifacts free of secrets and personal paths.

## Roadmap

The following are exploratory names, not implemented packages:

- `submission-preflight`
- `repro-pack`
- `editorial-status`
- `figure-provenance`
- `author-metadata-audit`
