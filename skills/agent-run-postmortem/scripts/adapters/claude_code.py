"""Offline adapter for Claude Code transcript JSON/JSONL exports.

Claude Code exports have appeared in a few envelope shapes.  This adapter
accepts only explicit message/role/content and tool block markers; it never
interprets arbitrary text as a tool invocation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Mapping

from .base import AdapterResult


_MESSAGE_TYPES = {"message", "user", "assistant", "tool", "tool_use", "tool_result", "tool_output"}
_TOOL_USE_TYPES = {"tool_use", "tool_call", "tool-use", "tool-call"}
_TOOL_RESULT_TYPES = {"tool_result", "tool_output", "tool-result", "tool-output"}
_COMPLETION_REASONS = {"end_turn", "stop", "completed", "complete", "done"}


def _decode_records(path: Path, raw: bytes) -> tuple[list[tuple[int, object]], list[dict[str, object]]]:
    """Load JSONL or a JSON object/list, retaining safe line anchors."""
    text = raw.decode("utf-8", errors="replace")
    warnings: list[dict[str, object]] = []
    if path.suffix.lower() == ".json":
        try:
            value = json.loads(text)
        except json.JSONDecodeError as error:
            return [], [{"source_line": 1, "message": "invalid JSON: %s" % error.msg}]
        if isinstance(value, list):
            return [(index + 1, item) for index, item in enumerate(value)], warnings
        return [(1, value)], warnings

    records: list[tuple[int, object]] = []
    for source_line, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append((source_line, json.loads(line)))
        except json.JSONDecodeError as error:
            warnings.append({"source_line": source_line, "message": "invalid JSON: %s" % error.msg})
    return records, warnings


def _message(record: Mapping[str, object]) -> Mapping[str, object]:
    nested = record.get("message")
    return nested if isinstance(nested, Mapping) else record


def _completion_marker(record: Mapping[str, object], message: Mapping[str, object]) -> bool:
    for container in (record, message):
        for key in ("is_final", "final", "completed", "completion", "done"):
            if container.get(key) is True:
                return True
        reason = container.get("stop_reason", container.get("stopReason"))
        if isinstance(reason, str) and reason.lower() in _COMPLETION_REASONS:
            return True
    event_type = record.get("event_type", record.get("type"))
    return isinstance(event_type, str) and event_type.lower() in {"final_response", "complete", "completed"}


def _base_event(
    record: Mapping[str, object],
    message: Mapping[str, object],
    *,
    event_type: str,
    source_line: int,
    block: Mapping[str, object] | None = None,
) -> dict[str, object]:
    block = block or {}
    timestamp = record.get("timestamp", record.get("created_at", message.get("timestamp", message.get("created_at"))))
    event: dict[str, object] = {
        "source_line": source_line,
        "timestamp": timestamp,
        "event_type": event_type,
        "tool_name": None,
        "status": record.get("status", message.get("status")),
        "duration_ms": record.get("duration_ms", message.get("duration_ms")),
        "input_summary": "",
        "result_summary": "",
        "retry_of": record.get("retry_of"),
        "human_intervention": bool(record.get("human_intervention", False)),
    }
    event_id = (
        block.get("id")
        or block.get("message_id")
        or block.get("messageId")
        or record.get("event_id")
        or record.get("message_id")
        or record.get("messageId")
        or message.get("id")
        or message.get("message_id")
        or message.get("messageId")
        or record.get("id")
    )
    if isinstance(event_id, str) and event_id:
        event["event_id"] = event_id
    for field in ("platform", "actor", "trace_id", "span_id"):
        if field in record:
            event[field] = record[field]
    role = message.get("role", record.get("role"))
    if "actor" not in event and isinstance(role, str):
        event["actor"] = role
    if event_type == "tool_call":
        event["tool_name"] = block.get("name", block.get("tool_name", record.get("tool_name", record.get("tool"))))
        event["input_summary"] = block.get("input", block.get("arguments", record.get("input", record.get("arguments", ""))))
    elif event_type == "tool_output":
        event["tool_name"] = block.get("name", block.get("tool_name", record.get("tool_name", record.get("tool"))))
        event["result_summary"] = block.get(
            "content",
            block.get("output", block.get("result", record.get("output", record.get("result", "")))),
        )
        if event["status"] is None:
            if block.get("is_error") is True or block.get("isError") is True:
                event["status"] = "error"
            elif "is_error" in block or "isError" in block:
                event["status"] = "success"
    return event


def _iter_blocks(record: Mapping[str, object], message: Mapping[str, object]) -> Iterable[object]:
    content = message.get("content", record.get("content"))
    if isinstance(content, list):
        return content
    if content is None and "text" in record:
        return [record.get("text")]
    return [content]


def _events_for_record(record: Mapping[str, object], source_line: int) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    message = _message(record)
    role = message.get("role", record.get("role"))
    record_type = record.get("event_type", record.get("type"))
    record_type = record_type.lower() if isinstance(record_type, str) else ""
    events: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    for block in _iter_blocks(record, message):
        if isinstance(block, Mapping):
            block_type = block.get("type", block.get("kind"))
            block_type = block_type.lower() if isinstance(block_type, str) else ""
            if block_type in _TOOL_USE_TYPES or record_type in _TOOL_USE_TYPES:
                events.append(_base_event(record, message, event_type="tool_call", source_line=source_line, block=block))
                continue
            if block_type in _TOOL_RESULT_TYPES or record_type in _TOOL_RESULT_TYPES or role == "tool":
                events.append(_base_event(record, message, event_type="tool_output", source_line=source_line, block=block))
                continue
            if block_type in {"text", "output", "message"}:
                text = block.get("text", block.get("content", ""))
                event_type = "user_message" if role == "user" else (
                    "final_response" if _completion_marker(record, message) else "assistant"
                )
                event = _base_event(record, message, event_type=event_type, source_line=source_line, block=block)
                if role == "user":
                    event["input_summary"] = text
                else:
                    event["result_summary"] = text
                events.append(event)
                continue
            warnings.append({"source_line": source_line, "message": "unknown content block type: %s" % (block_type or "missing")})
            continue

        if block is None:
            continue
        event_type = record_type
        if event_type in _TOOL_USE_TYPES:
            mapped_type = "tool_call"
        elif event_type in _TOOL_RESULT_TYPES or role == "tool":
            mapped_type = "tool_output"
        elif event_type in {"user", "user_message"} or role == "user":
            mapped_type = "user_message"
        elif event_type in {"final_response", "complete", "completed"} or role == "assistant":
            mapped_type = "final_response" if _completion_marker(record, message) else "assistant"
        else:
            warnings.append({"source_line": source_line, "message": "record has no supported role or event type"})
            continue
        event = _base_event(record, message, event_type=mapped_type, source_line=source_line)
        if mapped_type == "user_message":
            event["input_summary"] = block
        elif mapped_type == "tool_call":
            event["input_summary"] = record.get("input", record.get("arguments", block))
            event["tool_name"] = record.get("tool_name", record.get("tool", record.get("name")))
        elif mapped_type == "tool_output":
            event["result_summary"] = record.get("output", record.get("result", block))
        else:
            event["result_summary"] = block
        events.append(event)
    return events, warnings


class Adapter:
    name = "claude-code"
    version = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        records, _ = _decode_records(path, raw)
        for value in records:
            record = value[1]
            if not isinstance(record, Mapping):
                continue
            if record.get("platform") == "cursor" or record.get("provider") == "cursor":
                continue
            message = record.get("message")
            if isinstance(message, Mapping) and isinstance(message.get("role"), str) and "content" in message:
                return True
            record_type = record.get("type", record.get("event_type"))
            if isinstance(record_type, str) and record_type.lower() in _MESSAGE_TYPES and (
                "content" in record or "text" in record or isinstance(record.get("message"), Mapping)
            ):
                return True
        return False

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        records, warnings = _decode_records(path, raw)
        events: list[dict[str, object]] = []
        for source_line, value in records:
            if not isinstance(value, Mapping):
                warnings.append({"source_line": source_line, "message": "JSON record is not an object"})
                continue
            record_events, record_warnings = _events_for_record(value, source_line)
            events.extend(record_events)
            warnings.extend(record_warnings)
        if not events:
            raise ValueError("Claude Code input contains no usable records")
        return AdapterResult(events=events, warnings=warnings)

