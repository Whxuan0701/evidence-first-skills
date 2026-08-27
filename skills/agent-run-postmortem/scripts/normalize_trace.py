"""Normalize untrusted agent-run traces into a deterministic event stream."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


REPLACEMENTS = {
    "token": "[REDACTED_TOKEN]",
    "email": "[REDACTED_EMAIL]",
    "user_path": "[REDACTED_USER_PATH]",
}
SUMMARY_LIMIT = 500
SUPPORTED_FORMATS = ("codex-jsonl", "generic-jsonl", "generic-markdown")
KNOWN_CODEX_TYPES = {
    "turn_context", "assistant_commentary", "tool_call", "tool_output",
    "final_response", "user_message", "system", "assistant", "retry",
    "human_intervention",
}
RESULT_TEXT_TYPES = {"assistant_commentary", "final_response", "assistant"}


def redact_text(value: str) -> tuple[str, list[str]]:
    """Replace common secrets and identifying values, returning categories seen."""
    categories = []
    patterns = (
        ("token", re.compile(r"\bBearer\s+[A-Za-z0-9][A-Za-z0-9._~+/=-]{7,}", re.IGNORECASE)),
        ("token", re.compile(
            r"\b(?:api[_-]?key|x-api-key|access[_-]?token|secret[_-]?key|client[_-]?secret)"
            r"\s*[:=]\s*[\"']?[A-Za-z0-9][A-Za-z0-9._~+/=-]{7,}[\"']?",
            re.IGNORECASE,
        )),
        ("token", re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]+|ghp_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|"
            r"AIza[A-Za-z0-9_-]+|xox[baprs]-[A-Za-z0-9-]+|AKIA[0-9A-Z]{16})\b"
        )),
        ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        ("user_path", re.compile(r"/(?:Users|home)/[^,;\"'\n)\]}]+")),
    )
    result = value
    for category, pattern in patterns:
        result, count = pattern.subn(REPLACEMENTS[category], result)
        categories.extend([category] * count)
    return result, categories


def _summary(value) -> tuple[str, list[str]]:
    if value is None:
        return "", []
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    value, categories = redact_text(value)
    value = " ".join(value.split())
    return value[:SUMMARY_LIMIT], categories


def detect_format(path: Path) -> str:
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


def _timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value
    except ValueError:
        return None


def _event_base(sequence, source_line):
    return {
        "event_id": "event-%04d" % sequence,
        "sequence": sequence,
        "source_line": source_line,
        "timestamp": None,
        "event_type": "unknown",
        "tool_name": None,
        "status": None,
        "duration_ms": None,
        "input_summary": "",
        "result_summary": "",
        "retry_of": None,
        "human_intervention": False,
        "redactions": [],
    }


def _json_event(record, sequence, source_line, codex):
    event = _event_base(sequence, source_line)
    if codex:
        event_type = record.get("type") if record.get("type") in KNOWN_CODEX_TYPES else "unknown"
    else:
        event_type = record.get("event_type", record.get("type", "unknown"))
    event["event_type"], type_redactions = _summary(event_type if isinstance(event_type, str) else "unknown")
    event["timestamp"] = _timestamp(record.get("timestamp", record.get("created_at")))
    event["tool_name"], tool_redactions = _summary(record.get("tool_name", record.get("tool")))
    event["status"], status_redactions = _summary(record.get("status"))
    if event["tool_name"] == "":
        event["tool_name"] = None
    if event["status"] == "":
        event["status"] = None
    duration_ms = record.get("duration_ms")
    if (isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool)
            and duration_ms >= 0 and duration_ms != float("inf") and duration_ms != float("-inf")):
        event["duration_ms"] = duration_ms
    event["retry_of"], retry_redactions = _summary(record.get("retry_of"))
    if event["retry_of"] == "":
        event["retry_of"] = None
    event["human_intervention"] = bool(record.get("human_intervention", event_type == "human_intervention"))
    text_value = record.get("text", "")
    if event_type in RESULT_TEXT_TYPES:
        input_value = record.get("input_summary", record.get("input", ""))
        result_value = record.get("result_summary", record.get("output", record.get("result", text_value)))
    else:
        input_value = record.get("input_summary", record.get("input", text_value))
        result_value = record.get("result_summary", record.get("output", record.get("result", "")))
    event["input_summary"], input_redactions = _summary(input_value)
    event["result_summary"], result_redactions = _summary(result_value)
    if event_type == "unknown" and codex:
        event["result_summary"], result_redactions = _summary(record)
    event["redactions"] = (type_redactions + tool_redactions + status_redactions + retry_redactions
                            + input_redactions + result_redactions)
    if isinstance(record.get("event_id"), str):
        event["event_id"], event_id_redactions = _summary(record["event_id"])
        event["redactions"].extend(event_id_redactions)
    return event


def _markdown_event(line, sequence, source_line):
    event = _event_base(sequence, source_line)
    match = re.match(r"^\s*(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))\s*[-|:]\s*(.*)$", line)
    text = line
    if match:
        event["timestamp"] = _timestamp(match.group(1))
        text = match.group(2)
    type_match = re.match(r"([A-Za-z_]+)\s*:\s*(.*)$", text)
    if type_match:
        event["event_type"] = type_match.group(1)
        text = type_match.group(2)
    event["result_summary"], event["redactions"] = _summary(text)
    event["human_intervention"] = event["event_type"] in {"human", "human_intervention"}
    return event


def normalize_trace(path: Path) -> dict[str, object]:
    path = Path(path)
    raw = path.read_bytes()
    if not raw.strip():
        raise ValueError("empty trace input")
    format_name = detect_format(path)
    warnings = []
    events = []
    sequence = 0
    if format_name.endswith("jsonl"):
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError) as error:
                warnings.append({"source_line": source_line, "message": "invalid JSON: %s" % error.msg if isinstance(error, json.JSONDecodeError) else "invalid JSON"})
                continue
            if not isinstance(record, dict):
                warnings.append({"source_line": source_line, "message": "JSON record is not an object"})
                continue
            sequence += 1
            events.append(_json_event(record, sequence, source_line, format_name == "codex-jsonl"))
    else:
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if line.strip():
                sequence += 1
                events.append(_markdown_event(line, sequence, source_line))
    counts = {category: 0 for category in REPLACEMENTS}
    for event in events:
        for category in event["redactions"]:
            counts[category] += 1
    displayed_path, _ = redact_text(str(path))
    return {
        "schema_version": "1",
        "source": {"path": displayed_path, "sha256": hashlib.sha256(raw).hexdigest(), "format": format_name},
        "warnings": warnings,
        "redaction_counts": counts,
        "events": events,
    }
