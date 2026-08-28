"""Adapter for structured Cursor agent/debug JSON and JSONL exports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Mapping

from .base import AdapterResult


_TOOL_CALL_TYPES = {"tool_call", "tool_use", "tool_invocation", "invocation", "tool-call"}
_TOOL_OUTPUT_TYPES = {"tool_output", "tool_result", "tool_response", "result", "tool-output"}
_COMPLETION_REASONS = {"end_turn", "stop", "completed", "complete", "done"}


def _load(path: Path, raw: bytes) -> tuple[object, list[dict[str, object]]]:
    text = raw.decode("utf-8", errors="replace")
    if path.suffix.lower() == ".json":
        try:
            return json.loads(text), []
        except json.JSONDecodeError as error:
            return None, [{"source_line": 1, "message": "invalid JSON: %s" % error.msg}]
    records: list[object] = []
    warnings: list[dict[str, object]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as error:
            warnings.append({"source_line": line_number, "message": "invalid JSON: %s" % error.msg})
    return records, warnings


def _completion(record: Mapping[str, object], parent: Mapping[str, object]) -> bool:
    for container in (record, parent):
        for key in ("is_final", "final", "completed", "done"):
            if container.get(key) is True:
                return True
        reason = container.get("stop_reason", container.get("stopReason"))
        if isinstance(reason, str) and reason.lower() in _COMPLETION_REASONS:
            return True
    return False


def _event(
    record: Mapping[str, object],
    *,
    parent: Mapping[str, object],
    source_line: int,
    event_type: str | None = None,
) -> dict[str, object] | None:
    role = record.get("role")
    explicit = record.get("event_type", record.get("type", record.get("event")))
    explicit = explicit.lower() if isinstance(explicit, str) else ""
    if event_type is None:
        if explicit in _TOOL_CALL_TYPES:
            event_type = "tool_call"
        elif explicit in _TOOL_OUTPUT_TYPES:
            event_type = "tool_output"
        elif explicit in {"user_message", "user"} or role == "user":
            event_type = "user_message"
        elif explicit in {"final_response", "completed"}:
            event_type = "final_response"
        elif explicit in {"assistant", "message"} or role == "assistant":
            event_type = "final_response" if _completion(record, parent) else "assistant"
        else:
            return None
    request_id = (
        record.get("event_id")
        or record.get("request_id")
        or record.get("requestId")
        or parent.get("request_id")
        or parent.get("requestId")
    )
    event_id = record.get("id") or request_id
    result: dict[str, object] = {
        "source_line": source_line,
        "timestamp": record.get("timestamp", record.get("created_at", parent.get("timestamp", parent.get("created_at")))),
        "event_type": event_type,
        "tool_name": record.get("tool_name", record.get("tool", record.get("name"))),
        "status": record.get("status"),
        "duration_ms": record.get("duration_ms"),
        "input_summary": record.get("input_summary", record.get("input", record.get("arguments", record.get("params", "")))),
        "result_summary": record.get("result_summary", record.get("output", record.get("result", record.get("content", record.get("text", ""))))),
        "retry_of": record.get("retry_of"),
        "human_intervention": bool(record.get("human_intervention", False)),
    }
    if isinstance(event_id, str) and event_id:
        result["event_id"] = event_id
    if isinstance(role, str):
        result["actor"] = role
    for field in ("platform", "trace_id", "span_id"):
        if field in record:
            result[field] = record[field]
    return result


def _structured_root(value: object) -> bool:
    if isinstance(value, list):
        return any(_structured_root(item) for item in value)
    if not isinstance(value, Mapping):
        return False
    marker = value.get("platform", value.get("provider"))
    has_marker = isinstance(marker, str) and marker.lower() == "cursor"
    structural = any(key in value for key in ("requests", "events", "messages", "tool_calls", "tool_results", "tool_invocations"))
    explicit = isinstance(value.get("event_type", value.get("type")), str) and (
        "role" in value or "content" in value or "text" in value or "tool_name" in value or "tool" in value
    )
    return structural and (has_marker or "request_id" in value or "requestId" in value or "export_version" in value) or (has_marker and explicit)


def _flatten(value: object, source_line: int = 1, parent: Mapping[str, object] | None = None) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    parent = parent or {}
    events: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    if isinstance(value, list):
        for item in value:
            child_events, child_warnings = _flatten(item, source_line, parent)
            events.extend(child_events)
            warnings.extend(child_warnings)
        return events, warnings
    if not isinstance(value, Mapping):
        warnings.append({"source_line": source_line, "message": "JSON record is not a structured object"})
        return events, warnings

    if isinstance(value.get("requests"), list):
        for request in value["requests"]:
            child_events, child_warnings = _flatten(request, source_line, value)
            events.extend(child_events)
            warnings.extend(child_warnings)
        return events, warnings

    # A request's arrays are kept in their exported order: messages, then
    # invocations, then results. Each nested record inherits request metadata.
    for key in ("events", "messages", "tool_calls", "tool_invocations", "tool_results"):
        items = value.get(key)
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, Mapping):
                    warnings.append({"source_line": source_line, "message": "%s item is not an object" % key})
                    continue
                child = dict(item)
                if key in {"tool_calls", "tool_invocations"} and "type" not in child and "event_type" not in child:
                    child["type"] = "tool_call"
                elif key == "tool_results" and "type" not in child and "event_type" not in child:
                    child["type"] = "tool_output"
                event = _event(child, parent=value, source_line=source_line)
                if event is None:
                    warnings.append({"source_line": source_line, "message": "unsupported Cursor record fields"})
                else:
                    events.append(event)
        if key == "events" and isinstance(items, list):
            # Explicit events are already handled above; no further fallback.
            continue
    if not any(isinstance(value.get(key), list) for key in ("events", "messages", "tool_calls", "tool_invocations", "tool_results")):
        event = _event(value, parent=parent, source_line=source_line)
        if event is None:
            warnings.append({"source_line": source_line, "message": "unsupported Cursor record fields"})
        else:
            events.append(event)
    return events, warnings


class Adapter:
    name = "cursor"
    version = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        value, _ = _load(path, raw)
        return _structured_root(value)

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        value, warnings = _load(path, raw)
        if not _structured_root(value):
            raise ValueError("Cursor input is not a supported structured export")
        events, parse_warnings = _flatten(value)
        warnings.extend(parse_warnings)
        if not events:
            raise ValueError("Cursor input contains no usable records")
        return AdapterResult(events=events, warnings=warnings)

