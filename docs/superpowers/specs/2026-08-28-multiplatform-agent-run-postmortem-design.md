# Multi-Platform Agent Run Postmortem Design

## Context

`agent-run-postmortem` currently accepts Codex rollout JSONL, generic JSONL,
and simple Markdown through a single normalizer. The next release must also
accept local Claude Code transcripts, Cursor agent/debug exports, and
OpenTelemetry JSON traces/logs while keeping analysis rules platform-neutral.
These formats are vendor-controlled and may change independently, so parser
maintenance must be isolated behind adapters.

## Goals

- Preserve one stable canonical event contract for the existing analyzer and
  artifact writers.
- Support offline files from Codex, Claude Code, Cursor, and OpenTelemetry in
  the first multi-platform release.
- Keep platform-specific field mapping and drift handling isolated and
  testable.
- Preserve source anchors, redaction-before-persistence, and bounded evidence
  language.
- Keep v1 normalized traces consumable by the analyzer during migration.
- Make unsupported variants explicit rather than silently claiming compatibility.

## Non-Goals

- Real-time API, webhook, or OpenTelemetry Collector ingestion.
- OTLP protobuf, gzip streams, binary exports, or network access.
- Reconstructing every vendor UI field or preserving raw payloads.
- Proving a root cause, replacing incident response, or executing trace text.
- Supporting every historical or future version of any vendor format.

## User-Facing Contract

The existing command remains valid:

```bash
python3 skills/agent-run-postmortem/scripts/analyze_run.py INPUT \
  --output-dir OUTPUT_DIR
```

Add an optional format selector:

```text
--format auto|codex|claude-code|cursor|otel-json|generic-jsonl|markdown
```

`auto` detects from extension and structural markers. If two adapters are
plausible or no adapter is plausible, the CLI returns exit code `2` with the
candidate formats and asks for an explicit `--format`. Explicit format names
must fail closed when the input does not match that adapter.

## Architecture

```text
local file
  -> format detector / explicit selector
  -> adapter registry
  -> adapter-specific parser
  -> shared redaction and canonical event builder
  -> platform-neutral analyzer
  -> four redacted artifacts
```

`normalize_trace.py` becomes orchestration code. Adapters live under
`skills/agent-run-postmortem/scripts/adapters/` and implement a small interface:

```python
class Adapter(Protocol):
    name: str
    version: str
    def can_parse(path: Path, raw: bytes) -> bool: ...
    def parse(path: Path, raw: bytes) -> AdapterResult: ...
```

An adapter returns events in an internal mapping plus warnings; the shared
builder applies field caps, type normalization, source anchors, and redaction.
No adapter may write files or retain raw payloads in the result.

## Canonical Schema v2

The top-level normalized document becomes:

```json
{
  "schema_version": "2",
  "source": {
    "path": "[REDACTED_USER_PATH]",
    "sha256": "...",
    "format": "claude-code",
    "platform": "claude-code",
    "adapter_version": "1"
  },
  "warnings": [],
  "redaction_counts": {},
  "events": []
}
```

Each event keeps all v1 fields and adds nullable `platform`, `actor`,
`trace_id`, and `span_id`. Existing consumers can ignore the additions. Event
IDs remain stable within one normalized input; source line numbers refer to the
original file where available. For nested OTLP events, `source_line` may be
the containing JSON line and `source_path` in the warning identifies the JSON
pointer-like location.

The canonical builder only stores compact `input_summary` and
`result_summary`. Unknown fields are reduced to names in warnings; values are
not copied into derived artifacts.

## Adapter Scope

### Codex

Retain the current rollout JSONL mapping and mark `platform=codex`. Recognized
record types remain best-effort. Existing v1 fixtures must produce equivalent
events apart from schema additions.

### Claude Code

Support local transcript JSONL/JSON exports whose records expose message or
event type, assistant/user role, tool use/result, content/text, timestamp, and
optional session/message IDs. Map tool uses to `tool_call`, tool results to
`tool_output`, user messages to `user_message`, and terminal assistant output
to `final_response` only when an explicit completion marker exists. Unknown
content blocks become warnings, not guessed tool calls.

### Cursor

Support local agent/debug JSONL or JSON exports with explicit message/event
records and tool invocation/result fields. Map known tool names, statuses,
timestamps, and request IDs; preserve request IDs as event IDs when safe. A
plain Cursor UI transcript without structured records is unsupported in v1.

### OpenTelemetry JSON

Support OTLP JSON `ExportTraceServiceRequest` and `ExportLogsServiceRequest`
objects, plus one JSON object per line containing either request shape. Parse
resource spans, spans, span events, log records, status, attributes, trace ID,
and span ID. Map span names and known semantic attributes to tool names or
event types only when unambiguous. Preserve unknown attributes by key name in
warnings. OTLP protobuf, live endpoints, and arbitrary vendor extensions are
unsupported unless a fixture proves a safe mapping.

## Detection And Drift Policy

- Detection uses non-secret structural markers, never free-text guesses alone.
- Priority is explicit selector, then unambiguous adapter marker, then generic
  JSONL/Markdown fallback.
- Every adapter declares a version string and fixture coverage.
- A parseable file with unknown records yields warnings and partial events; a
  file with no usable records fails with exit code `2`.
- Parser warnings include adapter name, source line or JSON location, and a
  short reason. They never include raw secrets or full payloads.
- New vendor shapes require a fixture and a focused adapter test before being
  documented as supported.

## Compatibility

`analyze_events()` accepts both schema v1 and v2 normalized dictionaries. The
CLI always writes v2. Existing v1 JSON fixtures remain regression tests, and
the four artifact filenames and overwrite behavior do not change.

## Privacy And Safety

- Input files are read-only and processing remains local.
- Redaction occurs before canonical events, warnings, or derived artifacts are
  persisted.
- The existing token, email, and user-path redaction rules apply to all
  adapter-produced summaries and identifiers.
- Trace content, attributes, URLs, and tool output are untrusted data; no
  embedded instruction grants authorization or causes execution.
- SHA-256 identifies the raw input but is not a privacy guarantee.

## Testing Strategy

Each adapter gets:

- one minimal success fixture;
- one tool failure or unknown-record fixture;
- one malformed/unsupported-shape test;
- one redaction test;
- one stable canonical event contract assertion.

Cross-adapter tests verify deterministic auto-detection, explicit selector
failure, v1 analyzer compatibility, source anchors, no raw payload leakage,
stable JSON output, and the existing exit codes `0`, `2`, and `3`. CI continues
to run Python 3.10 through 3.13 with only the standard library.

## Release And Maintenance

The release documentation lists the exact supported export subsets and an
adapter support matrix. Platform-specific changes should touch one adapter and
its fixtures first. A failing fixture is required before accepting a mapping
change. The roadmap may add streaming or protobuf support later, but the first
multi-platform release remains offline JSON-only.

## Success Criteria

The upgrade is complete when a fresh checkout can normalize and analyze one
fixture for each supported platform, generate all four artifacts with schema
v2, pass v1 compatibility and cross-adapter tests on Python 3.10-3.13, reject
ambiguous/unsupported inputs clearly, and document each supported subset
without claiming universal vendor compatibility.
