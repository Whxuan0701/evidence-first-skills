"""Deterministic, evidence-bounded analysis of normalized agent-run events."""

import re

_TOOL_EVENT_TYPES = {"tool_call", "tool_output", "tool_result", "tool"}
_COMPLETION_EVENT_TYPES = {"completion", "completed", "done", "final_response"}
_VERIFICATION_PATTERN = re.compile(r"(?<![A-Za-z0-9])(?:test|check|status|verification|verify|verified)(?![A-Za-z0-9])")
_PERMISSION_PHRASES = ("permission denied", "not authorized", "approval required")
_DEPENDENCY_PHRASES = (
    "timeout", "timed out", "dns", "connection refused", "rate limit",
    "rate-limit", "upstream unavailable", "upstream unavailability", "service unavailable",
)
_MUTATING_TOOL_WORDS = (
    "apply", "create", "delete", "deploy", "edit", "install", "publish",
    "remove", "rename", "update", "write",
)


def _text(event: dict[str, object], key: str) -> str:
    value = event.get(key, "")
    return value if isinstance(value, str) else ""


def _is_tool(event: dict[str, object]) -> bool:
    event_type = _text(event, "event_type").lower()
    return bool(_text(event, "tool_name")) or event_type in _TOOL_EVENT_TYPES or event_type.startswith("tool_")


def _is_completion(event: dict[str, object]) -> bool:
    event_type = _text(event, "event_type").lower()
    return event_type in _COMPLETION_EVENT_TYPES


def _is_failed_tool(event: dict[str, object]) -> bool:
    return _is_tool(event) and _text(event, "status").lower() in {"error", "failed", "failure"}


def _is_human(event: dict[str, object]) -> bool:
    event_type = _text(event, "event_type").lower()
    return bool(event.get("human_intervention")) or event_type in {"human", "human_intervention", "user", "user_message"}


def _signal(number: int, category: str, severity: str, classification: str,
            summary: str, evidence: list[str]) -> dict[str, object]:
    return {
        "signal_id": "signal-%04d" % number,
        "category": category,
        "severity": severity,
        "classification": classification,
        "summary": summary,
        "evidence_event_ids": evidence,
    }


def _event_id(event: dict[str, object]) -> str:
    value = event.get("event_id")
    return value if isinstance(value, str) and value else "unknown-event"


def _is_mutating_tool(event: dict[str, object]) -> bool:
    if not _is_tool(event):
        return False
    name = _text(event, "tool_name").lower()
    return any(word in name for word in _MUTATING_TOOL_WORDS)


def analyze_events(trace: dict[str, object]) -> dict[str, object]:
    """Return deterministic signals from the normalizer's redacted event contract."""
    raw_events = trace.get("events", []) if isinstance(trace, dict) else []
    events = [event for event in raw_events if isinstance(event, dict)] if isinstance(raw_events, list) else []
    if not events:
        return {
            "summary": {"completion_mode": "unknown", "completion_status": "unknown"},
            "signals": [],
            "unknowns": ["No usable events were available for analysis."],
            "regression_cases": [],
        }

    signals = []

    for event in events:
        if _is_tool(event) and _text(event, "status").lower() == "error":
            evidence = [_event_id(event)]
            signals.append(_signal(0, "tool_failure", "error", "observed",
                                   "A tool event reported an error.", evidence))
        if _is_tool(event):
            result = _text(event, "result_summary").lower()
            if any(phrase in result for phrase in _PERMISSION_PHRASES):
                signals.append(_signal(0, "permission_block", "warning", "observed",
                                       "A tool result reported a permission or approval block.", [_event_id(event)]))
            if _text(event, "status").lower() == "error" and any(phrase in result for phrase in _DEPENDENCY_PHRASES):
                signals.append(_signal(0, "external_dependency_failure", "error", "observed",
                                       "A tool result explicitly reported an external dependency failure.", [_event_id(event)]))

    index = 0
    while index < len(events):
        event = events[index]
        if not _is_failed_tool(event):
            index += 1
            continue
        key = (_text(event, "tool_name"), _text(event, "input_summary"))
        end = index + 1
        while end < len(events):
            candidate = events[end]
            if (not _is_failed_tool(candidate)
                    or (_text(candidate, "tool_name"), _text(candidate, "input_summary")) != key):
                break
            end += 1
        group = events[index:end]
        if len(group) >= 3 and key[1]:
            signals.append(_signal(0, "ineffective_retry", "warning", "inferred",
                                   "Three or more equivalent adjacent failed tool calls were ineffective.",
                                   [_event_id(item) for item in group]))
        index = end

    completion_index = next((i for i, event in enumerate(events) if _is_completion(event)), None)
    error_indices = [i for i, event in enumerate(events) if _is_failed_tool(event)]
    human_index = next((i for i, event in enumerate(events)
                        if _is_human(event) and any(error_index < i for error_index in error_indices)), None)
    human_assisted = completion_index is not None and human_index is not None and human_index < completion_index
    if human_assisted:
        preceding_error = max(error_index for error_index in error_indices if error_index < human_index)
        signals.append(_signal(0, "human_intervention", "warning", "observed",
                               "A human or user intervention occurred after an error and before completion.",
                               [_event_id(events[preceding_error]), _event_id(events[human_index]), _event_id(events[completion_index])]))

    if completion_index is not None:
        mutating_indices = [i for i, event in enumerate(events[:completion_index]) if _is_mutating_tool(event)]
        mutating_index = mutating_indices[-1] if mutating_indices else None
        verification_index = next((i for i, event in enumerate(events[mutating_index + 1:completion_index], mutating_index + 1)
                                   if _VERIFICATION_PATTERN.search(
                                       (_text(event, "event_type") + " " + _text(event, "tool_name") + " " + _text(event, "result_summary")).lower()
                                   )), None) if mutating_index is not None else None
        if mutating_index is not None and verification_index is None:
            signals.append(_signal(0, "missing_verification", "warning", "inferred",
                                   "A completion followed a mutating tool event without a subsequent verification event.",
                                   [_event_id(events[mutating_index]), _event_id(events[completion_index])]))

    for number, signal in enumerate(signals, 1):
        signal["signal_id"] = "signal-%04d" % number

    completion_status = _text(events[completion_index], "status").lower() if completion_index is not None else "unknown"
    if completion_index is None:
        completion_mode = "incomplete"
    elif human_assisted:
        completion_mode = "human_assisted"
    elif completion_status == "success":
        completion_mode = "autonomous_success"
    else:
        completion_mode = "autonomous_failure"
    return {
        "summary": {
            "completion_mode": completion_mode,
            "completion_status": completion_status or "unknown",
        },
        "signals": signals,
        "unknowns": list(trace.get("warnings", [])) if isinstance(trace, dict) and isinstance(trace.get("warnings", []), list) else [],
        "regression_cases": [],
    }
