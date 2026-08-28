"""Normalize untrusted agent-run traces into a deterministic event stream."""

from __future__ import annotations

import json
import re
from pathlib import Path

try:
    from adapters import AdapterResult, adapter_registry
    from adapters.common import (
        REPLACEMENTS,
        SUMMARY_LIMIT,
        canonical_event,
        canonical_warning,
        redact_text,
        source_metadata,
    )
except ModuleNotFoundError:  # Support package imports as well as import-by-path tests.
    from .adapters import AdapterResult, adapter_registry
    from .adapters.common import (
        REPLACEMENTS,
        SUMMARY_LIMIT,
        canonical_event,
        canonical_warning,
        redact_text,
        source_metadata,
    )


SUPPORTED_FORMATS = ("codex-jsonl", "generic-jsonl", "generic-markdown")
KNOWN_CODEX_TYPES = {
    "turn_context", "assistant_commentary", "tool_call", "tool_output",
    "final_response", "user_message", "system", "assistant", "retry",
    "human_intervention",
}
RESULT_TEXT_TYPES = {"assistant_commentary", "final_response", "assistant"}
FORMAT_ALIASES = {
    "codex": "codex-jsonl",
    "generic": "generic-jsonl",
    "markdown": "generic-markdown",
}
FORMAT_METADATA = {
    "codex-jsonl": ("codex", "codex"),
    "generic-jsonl": ("generic-jsonl", "generic"),
    "generic-markdown": ("markdown", "markdown"),
}


def detect_format(path: Path) -> str:
    """Detect one of the legacy formats without guessing from free text."""
    path = Path(path)
    if path.suffix.lower() in {".md", ".markdown"}:
        return "generic-markdown"
    found_json_object = False
    found_codex_record = False
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                found_json_object = True
                if record.get("type") in KNOWN_CODEX_TYPES:
                    found_codex_record = True
    if found_codex_record:
        return "codex-jsonl"
    if found_json_object:
        return "generic-jsonl"
    raise ValueError("Unsupported trace format; supported formats: %s" % ", ".join(SUPPORTED_FORMATS))


def _raw_json_event(record: dict[str, object], sequence: int, source_line: int, codex: bool) -> dict[str, object]:
    """Map a legacy JSON record into an internal, not-yet-redacted mapping."""
    if codex:
        event_type = record.get("type") if record.get("type") in KNOWN_CODEX_TYPES else "unknown"
    else:
        event_type = record.get("event_type", record.get("type", "unknown"))
    if not isinstance(event_type, str):
        event_type = "unknown"

    text_value = record.get("text", "")
    if event_type in RESULT_TEXT_TYPES:
        input_value = record.get("input_summary", record.get("input", ""))
        result_value = record.get("result_summary", record.get("output", record.get("result", text_value)))
    else:
        input_value = record.get("input_summary", record.get("input", text_value))
        result_value = record.get("result_summary", record.get("output", record.get("result", "")))
    if event_type == "unknown" and codex:
        result_value = record

    event: dict[str, object] = {
        "sequence": sequence,
        "source_line": source_line,
        "timestamp": record.get("timestamp", record.get("created_at")),
        "event_type": event_type,
        "tool_name": record.get("tool_name", record.get("tool")),
        "status": record.get("status"),
        "duration_ms": record.get("duration_ms"),
        "input_summary": input_value,
        "result_summary": result_value,
        "retry_of": record.get("retry_of"),
        "human_intervention": bool(record.get("human_intervention", event_type == "human_intervention")),
    }
    if isinstance(record.get("event_id"), str):
        event["event_id"] = record["event_id"]
    for field in ("platform", "actor", "trace_id", "span_id"):
        if field in record:
            event[field] = record[field]
    return event


def _raw_markdown_event(line: str, sequence: int, source_line: int) -> dict[str, object]:
    """Map one Markdown line into an internal, not-yet-redacted mapping."""
    timestamp = None
    text = line
    match = re.match(r"^\s*(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))\s*[-|:]\s*(.*)$", line)
    if match:
        timestamp = match.group(1)
        text = match.group(2)
    event_type = "unknown"
    type_match = re.match(r"([A-Za-z_]+)\s*:\s*(.*)$", text)
    if type_match:
        event_type = type_match.group(1)
        text = type_match.group(2)
    return {
        "sequence": sequence,
        "source_line": source_line,
        "timestamp": timestamp,
        "event_type": event_type,
        "result_summary": text,
        "human_intervention": event_type in {"human", "human_intervention"},
    }


def _resolve_format(path: Path, format_name: str) -> str:
    if format_name == "auto":
        return detect_format(path)
    selected = FORMAT_ALIASES.get(format_name, format_name)
    if selected not in FORMAT_METADATA:
        registered = ", ".join(adapter.name for adapter in adapter_registry())
        raise ValueError("Adapter %s is not available in this task; registered adapters: %s" % (format_name, registered))
    detected = detect_format(path)
    if selected != detected:
        raise ValueError("Input format %s does not match requested format %s" % (detected, format_name))
    return selected


def _adapter_metadata(format_name: str) -> tuple[str, str, str]:
    adapter_name, platform = FORMAT_METADATA[format_name]
    adapter = next((item for item in adapter_registry() if item.name == adapter_name), None)
    if adapter is None:
        raise ValueError("No registry entry exists for adapter %s" % adapter_name)
    return adapter_name, platform, adapter.version


def normalize_trace(path: Path, format_name: str = "auto") -> dict[str, object]:
    """Return a redacted schema-v2 trace while preserving v1 event semantics."""
    path = Path(path)
    raw = path.read_bytes()
    if not raw.strip():
        raise ValueError("empty trace input")

    selected_format = _resolve_format(path, format_name)
    _, platform, adapter_version = _adapter_metadata(selected_format)

    warnings: list[dict[str, object]] = []
    events: list[dict[str, object]] = []
    sequence = 0
    if selected_format.endswith("jsonl"):
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError) as error:
                warnings.append({
                    "source_line": source_line,
                    "message": "invalid JSON: %s" % error.msg if isinstance(error, json.JSONDecodeError) else "invalid JSON",
                })
                continue
            if not isinstance(record, dict):
                warnings.append({"source_line": source_line, "message": "JSON record is not an object"})
                continue
            sequence += 1
            events.append(_raw_json_event(record, sequence, source_line, selected_format == "codex-jsonl"))
    else:
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if line.strip():
                sequence += 1
                events.append(_raw_markdown_event(line, sequence, source_line))

    adapter_result = AdapterResult(events=events, warnings=warnings)
    canonical_events = [
        canonical_event(
            event,
            sequence=sequence_number,
            source_line=source_line,
            platform=platform,
        )
        for sequence_number, (event, source_line) in enumerate(
            ((event, event["source_line"]) for event in adapter_result.events), 1
        )
    ]
    canonical_warnings = [canonical_warning(warning) for warning in adapter_result.warnings]

    counts = {category: 0 for category in REPLACEMENTS}
    for item in [*canonical_events, *canonical_warnings]:
        for category in item.get("redactions", []):
            if category in counts:
                counts[category] += 1

    return {
        "schema_version": "2",
        "source": source_metadata(
            path,
            raw,
            format_name=selected_format,
            platform=platform,
            adapter_version=adapter_version,
        ),
        "warnings": canonical_warnings,
        "redaction_counts": counts,
        "events": canonical_events,
    }
