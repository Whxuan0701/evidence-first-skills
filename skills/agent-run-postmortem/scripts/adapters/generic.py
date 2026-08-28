"""Adapter for generic JSONL event records."""

from __future__ import annotations

import json
from pathlib import Path

from .base import AdapterResult


def _event(record: dict[str, object], sequence: int, source_line: int) -> dict[str, object]:
    event_type = record.get("event_type", record.get("type", "unknown"))
    if not isinstance(event_type, str):
        event_type = "unknown"
    text_value = record.get("text", "")
    result: dict[str, object] = {
        "sequence": sequence,
        "source_line": source_line,
        "timestamp": record.get("timestamp", record.get("created_at")),
        "event_type": event_type,
        "tool_name": record.get("tool_name", record.get("tool")),
        "status": record.get("status"),
        "duration_ms": record.get("duration_ms"),
        "input_summary": record.get("input_summary", record.get("input", text_value)),
        "result_summary": record.get("result_summary", record.get("output", record.get("result", ""))),
        "retry_of": record.get("retry_of"),
        "human_intervention": bool(record.get("human_intervention", False)),
    }
    if isinstance(record.get("event_id"), str):
        result["event_id"] = record["event_id"]
    for field in ("platform", "actor", "trace_id", "span_id"):
        if field in record:
            result[field] = record[field]
    return result


class Adapter:
    name = "generic-jsonl"
    version = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        if path.suffix.lower() in {".md", ".markdown"}:
            return False
        for line in raw.decode("utf-8", errors="replace").splitlines():
            record = self._load(line)
            if not isinstance(record, dict):
                continue
            # OTLP envelopes belong to the dedicated adapter, including
            # unsupported signal families such as resourceMetrics.
            if any(key in record for key in ("resourceSpans", "resource_spans", "resourceLogs", "resource_logs", "resourceMetrics", "resource_metrics")):
                continue
            return True
        return False

    @staticmethod
    def _load(line: str) -> object:
        try:
            return json.loads(line)
        except (json.JSONDecodeError, TypeError):
            return None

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
            raise ValueError("Generic JSONL input contains no usable records")
        return AdapterResult(events=events, warnings=warnings)
