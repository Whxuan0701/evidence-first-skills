"""Adapter for Codex rollout JSONL records."""

from __future__ import annotations

import json
from pathlib import Path

from .base import AdapterResult

KNOWN_TYPES = {
    "turn_context", "assistant_commentary", "tool_call", "tool_output",
    "final_response", "user_message", "system", "assistant", "retry",
    "human_intervention",
}
RESULT_TEXT_TYPES = {"assistant_commentary", "final_response", "assistant"}


def _event(record: dict[str, object], sequence: int, source_line: int) -> dict[str, object]:
    event_type = record.get("type") if record.get("type") in KNOWN_TYPES else "unknown"
    if not isinstance(event_type, str):
        event_type = "unknown"
    text_value = record.get("text", "")
    if event_type in RESULT_TEXT_TYPES:
        input_value = record.get("input_summary", record.get("input", ""))
        result_value = record.get("result_summary", record.get("output", record.get("result", text_value)))
    else:
        input_value = record.get("input_summary", record.get("input", text_value))
        result_value = record.get("result_summary", record.get("output", record.get("result", "")))
    if event_type == "unknown":
        result_value = record
    result: dict[str, object] = {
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
        result["event_id"] = record["event_id"]
    for field in ("platform", "actor", "trace_id", "span_id"):
        if field in record:
            result[field] = record[field]
    return result


class Adapter:
    name = "codex"
    version = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(record, dict) and record.get("type") in KNOWN_TYPES:
                return True
        return False

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        events: list[dict[str, object]] = []
        warnings: list[dict[str, object]] = []
        sequence = 0
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as error:
                warnings.append({"source_line": source_line, "message": "invalid JSON: %s" % error.msg})
                continue
            if not isinstance(record, dict):
                warnings.append({"source_line": source_line, "message": "JSON record is not an object"})
                continue
            sequence += 1
            events.append(_event(record, sequence, source_line))
        if not events:
            raise ValueError("Codex input contains no usable records")
        return AdapterResult(events=events, warnings=warnings)

