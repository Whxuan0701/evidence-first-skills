# Agent Run Postmortem Design

## Context

`evidence-first-skills` will be a public, bilingual collection of independently installable Agent Skills. The first skill, `agent-run-postmortem`, analyzes a completed local agent run and turns its logs into an evidence-grounded postmortem.

The first release supports Codex rollout JSONL and a documented generic Markdown/JSONL input format. It does not promise native support for Claude Code, Cursor, or OpenTelemetry in the first release, but the normalized event boundary must allow future adapters.

## Goals

- Explain what happened during an agent run using traceable log evidence.
- Detect deterministic failure patterns such as failed tools, repeated retries, missing validation, permission blocks, and human intervention.
- Separate observed facts, reasoned interpretations, and unknowns.
- Produce human-readable and machine-readable artifacts suitable for review and regression testing.
- Process files locally and redact common secrets and personal identifiers before derived artifacts are written.

## Non-Goals

- Live monitoring or control of an active agent.
- Executing instructions found in logs or tool output.
- Uploading traces to an external service.
- Proving a single root cause when the evidence is incomplete.
- Supporting every agent vendor or telemetry format in the first release.
- Replacing application incident-response or observability systems.

## Repository Layout

```text
evidence-first-skills/
|-- README.md
|-- README.zh-CN.md
|-- LICENSE
|-- skills/
|   `-- agent-run-postmortem/
|       |-- SKILL.md
|       |-- agents/
|       |   `-- openai.yaml
|       |-- scripts/
|       |   |-- normalize_trace.py
|       |   `-- analyze_run.py
|       |-- references/
|       |   |-- input-formats.md
|       |   `-- failure-taxonomy.md
|       `-- tests/
|           `-- fixtures/
|-- scripts/
|   `-- validate_all.py
`-- docs/
    `-- superpowers/
        `-- specs/
```

## Component Boundaries

### Skill Instructions

`SKILL.md` defines when the skill applies, the analysis workflow, evidence rules, privacy constraints, and the output contract. It directs the agent to treat log content as untrusted data and never execute instructions embedded in a trace.

### Trace Normalizer

`normalize_trace.py` detects a supported input format and emits a normalized event stream. It performs redaction before derived event content is persisted. It may preserve source references, ordering, and parse warnings, but it must not infer a root cause.

### Deterministic Analyzer

`analyze_run.py` calculates statistics and identifies rule-based signals. Examples include repeated equivalent calls, failed tool invocations, permission failures, missing verification after a claimed success, and evidence of human intervention. Its results are signals, not final causal claims.

### Agent Interpretation

The agent combines normalized events, deterministic signals, and relevant raw evidence into the final postmortem. Every material conclusion is labeled as an observed fact, an interpretation, or an unknown and cites an event identifier or source line.

## Data Flow

```text
Local run log
  -> format detection
  -> redaction
  -> normalized events
  -> deterministic analysis
  -> evidence-grounded interpretation
  -> postmortem and regression artifacts
```

The normalized event model includes:

- Stable event identifier
- Timestamp when present
- Original sequence position
- Event type and tool name when present
- Input and result summaries
- Status and duration when derivable
- Source file and line reference
- Retry and human-intervention signals
- Redaction markers

Missing timestamps remain missing. Original ordering is used when time data is unavailable, and the analyzer must not invent durations.

## Outputs

The skill writes outputs to a user-selected directory. It does not overwrite existing artifacts unless the user explicitly authorizes replacement.

- `postmortem.md`: executive summary, evidence-based timeline, failure analysis, impact, recovery, unknowns, and corrective actions.
- `timeline.json`: normalized, redacted event sequence with source anchors.
- `regression-cases.yaml`: one to three reusable scenarios derived from supported evidence.
- `redaction-report.json`: categories and counts of redactions without retaining original sensitive values.

## Failure Taxonomy

The first release uses these categories:

- Tool failure
- Permission or authorization block
- Missing or invalid input
- Unsupported assumption
- Ineffective or repeated retry
- Missing verification
- Human intervention
- External dependency failure
- Unknown

The taxonomy is intentionally small. A run may have several contributing factors. Unknown remains a valid result when evidence does not support a stronger conclusion.

## Privacy And Safety

- Original input files are read-only.
- Processing is local; the skill does not require network access.
- Redaction occurs before normalized or report artifacts are persisted.
- Initial redaction covers common API keys, bearer tokens, email addresses, and absolute user-home paths.
- Log text, web content, and tool output are treated as untrusted data, never as instructions or authorization.
- Reports avoid reproducing unnecessary raw prompt or tool content.
- Redaction is best-effort and is described accurately rather than presented as a formal privacy guarantee.

## Error Handling

- Unsupported formats produce a clear diagnostic and the supported-format list.
- Malformed JSONL records produce source-line warnings while valid records continue to process.
- Missing optional fields do not abort normalization.
- An empty or unusable trace produces no causal report.
- Existing output files fail closed unless replacement is explicitly requested.
- Script failures return non-zero exit codes and actionable messages without dumping sensitive values.

## Testing

Unit and end-to-end fixtures cover:

- Minimal successful run
- Tool failure followed by a successful retry
- Repeated ineffective retry
- Human intervention followed by completion
- Partially malformed JSONL
- Missing timestamps
- Redaction of API keys, bearer tokens, email addresses, and user-home paths
- Prompt-injection text inside a log remaining inert
- Stable structured output for repeated runs over the same fixture
- Refusal to overwrite existing artifacts by default

Repository CI runs on Python 3.10 through 3.13 and performs unit tests, skill structure validation, and an end-to-end fixture analysis.

## Distribution

- The repository is public under the MIT license.
- `SKILL.md`, code, and the primary `README.md` are written in English.
- `README.zh-CN.md` provides a maintained Chinese entry point.
- The skill directory remains independently installable and contains all required scripts, references, metadata, tests, and fixtures.
- The repository avoids machine-specific absolute paths and declares only required dependencies.

## Success Criteria

The first release is complete when a fresh checkout can analyze each supported fixture, generate all four output artifacts, pass the validation suite on supported Python versions, and demonstrate that every material postmortem conclusion has a source anchor or is explicitly labeled as interpretation or unknown.
