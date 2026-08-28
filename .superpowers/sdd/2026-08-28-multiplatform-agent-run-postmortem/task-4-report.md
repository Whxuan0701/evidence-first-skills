# Task 4 Report: OpenTelemetry JSON Adapter

## Scope

Implemented the offline `otel-json` adapter for OTLP JSON trace and log export
requests. The adapter accepts one JSON request object or JSONL requests, maps
resource spans, spans, span events, log records, timestamps, durations, status,
trace/span IDs, and a conservative set of semantic attributes into internal
event mappings.

Unknown attributes are represented only by their key name in warnings with a
source line and JSON-like location. Raw attribute values and unsupported top-
level payloads are never retained in event mappings. Empty or non-OTLP input
fails closed.

## Files

- `skills/agent-run-postmortem/scripts/adapters/otel_json.py`
- `skills/agent-run-postmortem/tests/test_otel_adapter.py`
- `skills/agent-run-postmortem/tests/fixtures/otel-traces.json`
- `skills/agent-run-postmortem/tests/fixtures/otel-logs.jsonl`
- `skills/agent-run-postmortem/tests/fixtures/otel-unsupported.json`

## Verification

- `python3 -m unittest skills/agent-run-postmortem/tests/test_otel_adapter.py -v` -> 7 tests passed.
- `python3 -m unittest skills/agent-run-postmortem/tests/test_otel_adapter.py skills/agent-run-postmortem/tests/test_adapter_registry.py -v` -> 10 tests passed.
- `python3 -m unittest discover -s skills/agent-run-postmortem/tests -p 'test_*.py' -v` -> 62 tests passed.
- `python3 -m py_compile skills/agent-run-postmortem/scripts/adapters/otel_json.py` -> passed.

## Commit

Pending commit after controller review of the scoped diff.
