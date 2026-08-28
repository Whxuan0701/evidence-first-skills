"""Offline adapter for OTLP JSON trace and log export requests.

The adapter deliberately returns only small, canonicalizable mappings.  OTLP
attributes are untrusted input: values from unknown keys are never retained,
and warnings contain only the key name and a JSON-like location.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .base import AdapterResult


_TRACE_KEYS = ("resourceSpans", "resource_spans")
_LOG_KEYS = ("resourceLogs", "resource_logs")
_SCOPE_SPAN_KEYS = ("scopeSpans", "scope_spans")
_SCOPE_LOG_KEYS = ("scopeLogs", "scope_logs")
_SPAN_KEYS = ("spans",)
_LOG_RECORD_KEYS = ("logRecords", "log_records")

# Semantic fields whose values have an unambiguous meaning in an agent run.
_KNOWN_ATTRIBUTES = {
    # Common resource/log metadata is recognized so ordinary OTLP exports do
    # not produce drift warnings; values are still not copied to events.
    "service.name",
    "service.version",
    "telemetry.sdk.name",
    "telemetry.sdk.version",
    "log.record.uid",
    "gen_ai.operation.name",
    "gen_ai.tool.name",
    "tool.name",
    "code.function.name",
    "rpc.method",
    "gen_ai.agent.name",
    "gen_ai.prompt",
    "gen_ai.request.prompt",
    "gen_ai.completion",
    "gen_ai.response",
    "gen_ai.response.finish_reasons",
    "error.type",
    "error.message",
    "status.message",
    "result.status",
}
_TOOL_KEYS = ("gen_ai.tool.name", "tool.name", "code.function.name", "rpc.method")
_OPERATION_KEY = "gen_ai.operation.name"
_ACTOR_KEY = "gen_ai.agent.name"
_INPUT_KEYS = ("gen_ai.prompt", "gen_ai.request.prompt")
_OUTPUT_KEYS = ("gen_ai.completion", "gen_ai.response", "error.message", "status.message", "result.status")


def _get(mapping: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping:
            return mapping[key]
    return default


def _list(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _iso_timestamp(value: Any) -> str | None:
    """Convert OTLP Unix nanoseconds or an ISO value to a safe timestamp."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        nanos = value
    elif isinstance(value, str) and value.strip().isdigit():
        nanos = int(value.strip())
    elif isinstance(value, str) and value.strip():
        # Some exporters preserve an ISO timestamp despite the OTLP JSON spec.
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return value
    else:
        return None
    try:
        if not math.isfinite(float(nanos)) or float(nanos) < 0:
            return None
        stamp = datetime.fromtimestamp(float(nanos) / 1_000_000_000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError, TypeError):
        return None
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _duration_ms(start: Any, end: Any) -> float | None:
    def nanos(value: Any) -> int | float | None:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, float) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
        return None

    start_nanos, end_nanos = nanos(start), nanos(end)
    if start_nanos is None or end_nanos is None or end_nanos < start_nanos:
        return None
    duration = (end_nanos - start_nanos) / 1_000_000
    # Nanosecond values are commonly 19-digit integers; round away binary
    # floating-point noise while retaining sub-millisecond precision.
    duration = round(duration, 6)
    return duration if math.isfinite(duration) else None


def _value(value: Any) -> Any:
    """Extract a primitive OTLP AnyValue without recursively preserving payloads."""
    if not isinstance(value, Mapping):
        return value if isinstance(value, (str, int, float, bool)) or value is None else None
    for key in (
        "stringValue", "string_value", "boolValue", "bool_value", "intValue", "int_value",
        "doubleValue", "double_value",
    ):
        if key in value:
            return value[key]
    # Arrays and maps are intentionally reduced to a marker. Their raw values
    # are not useful for deterministic event classification and may contain PII.
    if "arrayValue" in value or "array_value" in value or "kvlistValue" in value or "kvlist_value" in value:
        return "[structured-value]"
    return None


def _text(value: Any) -> str | None:
    value = _value(value)
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    return None


def _attributes(
    attributes: Any,
    *,
    warnings: list[dict[str, object]],
    source_line: int,
    location: str,
) -> dict[str, str]:
    values: dict[str, str] = {}
    for index, attribute in enumerate(_list(attributes)):
        key = attribute.get("key")
        if not isinstance(key, str) or not key:
            warnings.append({
                "source_line": source_line,
                "location": "%s.attributes[%d]" % (location, index),
                "message": "OTLP attribute has no key",
            })
            continue
        if key not in _KNOWN_ATTRIBUTES:
            # Do not include the untrusted attribute value in this warning.
            warnings.append({
                "source_line": source_line,
                "location": "%s.attributes[%d]" % (location, index),
                "message": "unknown OTLP attribute key: %s" % key,
            })
            continue
        text = _text(attribute.get("value"))
        if text is not None:
            values[key] = text
    return values


def _status(status: Any) -> str | None:
    if not isinstance(status, Mapping):
        return None
    code = _get(status, "code")
    if isinstance(code, str):
        upper = code.upper()
        if "ERROR" in upper:
            return "error"
        if "OK" in upper or upper in {"1", "STATUS_CODE_OK"}:
            return "success"
        if upper == "2":
            return "error"
        if "UNSET" in upper or upper in {"0"}:
            return "unset"
    elif isinstance(code, (int, float)) and not isinstance(code, bool):
        if code == 2:
            return "error"
        if code == 1:
            return "success"
        if code == 0:
            return "unset"
    return None


def _event_type(name: Any, attrs: Mapping[str, str], *, is_log: bool = False) -> str:
    if is_log:
        return "log"
    operation = attrs.get(_OPERATION_KEY, "").lower()
    tool_name = next((attrs[key] for key in _TOOL_KEYS if attrs.get(key)), None)
    marker = "%s %s" % (str(name or "").lower(), operation)
    if tool_name and any(token in marker for token in ("tool", "execute", "invoke", "function")):
        return "tool_call"
    if any(token in operation for token in ("execute_tool", "tool_call", "invoke_tool", "function_call")):
        return "tool_call"
    return "span"


def _span_event_type(name: Any) -> str:
    """Classify only explicit tool lifecycle markers; keep other events generic."""
    marker = str(name or "").lower()
    if any(token in marker for token in ("tool.completed", "tool.result", "tool.output")):
        return "tool_output"
    if any(token in marker for token in ("tool.started", "tool.call", "tool.invoked")):
        return "tool_call"
    return "span_event"


def _common_fields(
    record: Mapping[str, Any],
    *,
    attrs: Mapping[str, str],
    trace_id: Any,
    span_id: Any,
    event_type: str,
    source_line: int,
    result_default: Any = None,
) -> dict[str, object]:
    output = next((attrs[key] for key in _OUTPUT_KEYS if attrs.get(key)), result_default)
    input_summary = next((attrs[key] for key in _INPUT_KEYS if attrs.get(key)), "")
    status = _status(record.get("status"))
    status_message = _get(record.get("status", {}), "message") if isinstance(record.get("status"), Mapping) else None
    if status_message and not output:
        output = status_message
    result: dict[str, object] = {
        "source_line": source_line,
        "timestamp": _iso_timestamp(_get(record, "startTimeUnixNano", "start_time_unix_nano", "timeUnixNano", "time_unix_nano", "timestamp")),
        "event_type": event_type,
        "tool_name": next((attrs[key] for key in _TOOL_KEYS if attrs.get(key)), None),
        "status": status,
        "duration_ms": _duration_ms(_get(record, "startTimeUnixNano", "start_time_unix_nano"), _get(record, "endTimeUnixNano", "end_time_unix_nano")),
        "input_summary": input_summary,
        "result_summary": output or "",
        "human_intervention": False,
        "trace_id": trace_id if isinstance(trace_id, str) else None,
        "span_id": span_id if isinstance(span_id, str) else None,
    }
    if attrs.get(_ACTOR_KEY):
        result["actor"] = attrs[_ACTOR_KEY]
    return result


def _parse_trace_request(document: Mapping[str, Any], source_line: int) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    events: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    resources = _get(document, *_TRACE_KEYS)
    if not isinstance(resources, list):
        raise ValueError("OTLP trace request has invalid resourceSpans")
    for resource_index, resource_span in enumerate(_list(resources)):
        resource = _get(resource_span, "resource", default={})
        resource_attrs = _attributes(
            _get(resource, "attributes", default=[]), warnings=warnings,
            source_line=source_line, location="resourceSpans[%d].resource" % resource_index,
        ) if isinstance(resource, Mapping) else {}
        for scope_index, scope_span in enumerate(_list(_get(resource_span, *_SCOPE_SPAN_KEYS))):
            for span_index, span in enumerate(_list(_get(scope_span, *_SPAN_KEYS))):
                location = "resourceSpans[%d].%s[%d].spans[%d]" % (resource_index, _SCOPE_SPAN_KEYS[0], scope_index, span_index)
                attrs = dict(resource_attrs)
                attrs.update(_attributes(_get(span, "attributes", default=[]), warnings=warnings, source_line=source_line, location=location))
                trace_id = _get(span, "traceId", "trace_id")
                span_id = _get(span, "spanId", "span_id")
                name = _get(span, "name")
                event = _common_fields(span, attrs=attrs, trace_id=trace_id, span_id=span_id,
                                       event_type=_event_type(name, attrs), source_line=source_line,
                                       result_default=name if isinstance(name, str) else "")
                events.append(event)
                for event_index, span_event in enumerate(_list(_get(span, "events", default=[]))):
                    event_location = "%s.events[%d]" % (location, event_index)
                    event_attrs = _attributes(_get(span_event, "attributes", default=[]), warnings=warnings,
                                              source_line=source_line, location=event_location)
                    event_name = _get(span_event, "name")
                    nested = _common_fields(
                        span_event, attrs=event_attrs, trace_id=trace_id, span_id=span_id,
                        event_type=_span_event_type(event_name), source_line=source_line,
                        result_default=event_name if isinstance(event_name, str) else "",
                    )
                    # OTLP span events have no start/end range; use their own time.
                    nested["timestamp"] = _iso_timestamp(_get(span_event, "timeUnixNano", "time_unix_nano", "timestamp"))
                    nested["tool_name"] = event.get("tool_name")
                    nested["actor"] = event.get("actor")
                    events.append(nested)
    return events, warnings


def _parse_log_request(document: Mapping[str, Any], source_line: int) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    events: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    resources = _get(document, *_LOG_KEYS)
    if not isinstance(resources, list):
        raise ValueError("OTLP log request has invalid resourceLogs")
    for resource_index, resource_log in enumerate(_list(resources)):
        resource = _get(resource_log, "resource", default={})
        resource_attrs = _attributes(
            _get(resource, "attributes", default=[]), warnings=warnings,
            source_line=source_line, location="resourceLogs[%d].resource" % resource_index,
        ) if isinstance(resource, Mapping) else {}
        for scope_index, scope_log in enumerate(_list(_get(resource_log, *_SCOPE_LOG_KEYS))):
            for log_index, record in enumerate(_list(_get(scope_log, *_LOG_RECORD_KEYS))):
                location = "resourceLogs[%d].%s[%d].logRecords[%d]" % (resource_index, _SCOPE_LOG_KEYS[0], scope_index, log_index)
                attrs = dict(resource_attrs)
                attrs.update(_attributes(_get(record, "attributes", default=[]), warnings=warnings, source_line=source_line, location=location))
                severity = str(_get(record, "severityText", "severity_text", default="")).upper()
                severity_number = _get(record, "severityNumber", "severity_number")
                status = "error" if severity in {"ERROR", "FATAL"} or (
                    isinstance(severity_number, (int, float)) and not isinstance(severity_number, bool)
                    and severity_number >= 17
                ) else None
                body = _text(_get(record, "body")) or ""
                event = _common_fields(record, attrs=attrs,
                                       trace_id=_get(record, "traceId", "trace_id"),
                                       span_id=_get(record, "spanId", "span_id"),
                                       event_type="log", source_line=source_line,
                                       result_default=body)
                event["status"] = status
                event["timestamp"] = _iso_timestamp(_get(record, "timeUnixNano", "time_unix_nano", "observedTimeUnixNano", "observed_time_unix_nano"))
                events.append(event)
    return events, warnings


def _documents(raw: bytes) -> tuple[list[tuple[Mapping[str, Any], int]], list[dict[str, object]]]:
    text = raw.decode("utf-8", errors="replace")
    if not text.strip():
        raise ValueError("OTLP JSON input is empty")
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        documents: list[tuple[Mapping[str, Any], int]] = []
        warnings: list[dict[str, object]] = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as error:
                warnings.append({"source_line": line_number, "message": "invalid OTLP JSON: %s" % error.msg})
                continue
            if not isinstance(value, Mapping):
                warnings.append({"source_line": line_number, "message": "OTLP JSON record is not an object"})
                continue
            documents.append((value, line_number))
        if not documents:
            raise ValueError("OTLP JSON input contains no JSON objects")
        return documents, warnings
    if not isinstance(document, Mapping):
        raise ValueError("OTLP JSON top-level value must be an object")
    return [(document, 1)], []


class Adapter:
    name = "otel-json"
    version = "1"

    @staticmethod
    def _is_request(document: Mapping[str, Any]) -> bool:
        return any(key in document for key in (*_TRACE_KEYS, *_LOG_KEYS))

    def can_parse(self, path: Path, raw: bytes) -> bool:
        try:
            documents, _ = _documents(raw)
        except ValueError:
            return False
        return any(self._is_request(document) for document, _ in documents)

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        documents, warnings = _documents(raw)
        events: list[dict[str, object]] = []
        for document, source_line in documents:
            has_trace = any(key in document for key in _TRACE_KEYS)
            has_logs = any(key in document for key in _LOG_KEYS)
            if not has_trace and not has_logs:
                warnings.append({"source_line": source_line, "message": "unsupported OTLP top-level shape"})
                continue
            if has_trace:
                parsed_events, parsed_warnings = _parse_trace_request(document, source_line)
            else:
                parsed_events, parsed_warnings = _parse_log_request(document, source_line)
            events.extend(parsed_events)
            warnings.extend(parsed_warnings)
        if not events:
            raise ValueError("OTLP JSON request contains no usable spans or log records")
        return AdapterResult(events=events, warnings=warnings)


__all__ = ["Adapter"]
