"""Shared safety and canonical-schema helpers for trace adapters."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Mapping


REPLACEMENTS = {
    "token": "[REDACTED_TOKEN]",
    "email": "[REDACTED_EMAIL]",
    "user_path": "[REDACTED_USER_PATH]",
}
SUMMARY_LIMIT = 500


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


def summary(value: object) -> tuple[str, list[str]]:
    """Serialize an untrusted value into a redacted, bounded summary."""
    if value is None:
        return "", []
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    value, categories = redact_text(value)
    value = " ".join(value.split())
    return value[:SUMMARY_LIMIT], categories


def validate_timestamp(value: object) -> str | None:
    """Return an ISO timestamp unchanged when valid, otherwise ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value
    except ValueError:
        return None


def event_base(sequence: int, source_line: int) -> dict[str, object]:
    """Create the canonical event shape before applying field values."""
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
        "platform": None,
        "actor": None,
        "trace_id": None,
        "span_id": None,
    }


def _optional_summary(value: object) -> tuple[str | None, list[str]]:
    if value is None:
        return None, []
    text, categories = summary(value)
    return (text or None), categories


def canonical_event(
    raw_event: Mapping[str, object],
    *,
    sequence: int,
    source_line: int,
    platform: str | None = None,
) -> dict[str, object]:
    """Build one redacted v2 event from an adapter-local mapping."""
    event = event_base(sequence, source_line)
    redactions: list[str] = []

    event_id = raw_event.get("event_id")
    event_id_redactions: list[str] = []
    if isinstance(event_id, str):
        event["event_id"], event_id_redactions = summary(event_id)

    event_type = raw_event.get("event_type", "unknown")
    event_type = event_type if isinstance(event_type, str) else "unknown"
    event["event_type"], type_redactions = summary(event_type)
    redactions = type_redactions + redactions

    event["timestamp"] = validate_timestamp(raw_event.get("timestamp"))

    event["tool_name"], tool_redactions = _optional_summary(
        raw_event.get("tool_name", raw_event.get("tool"))
    )
    event["status"], status_redactions = _optional_summary(raw_event.get("status"))
    redactions.extend(tool_redactions + status_redactions)

    duration_ms = raw_event.get("duration_ms")
    if isinstance(duration_ms, (int, float)) and not isinstance(duration_ms, bool):
        try:
            if duration_ms >= 0 and math.isfinite(duration_ms):
                event["duration_ms"] = duration_ms
        except (OverflowError, TypeError, ValueError):
            pass

    event["retry_of"], retry_redactions = _optional_summary(raw_event.get("retry_of"))
    redactions.extend(retry_redactions)
    event["human_intervention"] = bool(raw_event.get("human_intervention", False))

    event["input_summary"], input_redactions = summary(raw_event.get("input_summary", ""))
    event["result_summary"], result_redactions = summary(raw_event.get("result_summary", ""))
    redactions.extend(input_redactions + result_redactions)

    event_platform = raw_event["platform"] if "platform" in raw_event else platform
    event["platform"], platform_redactions = _optional_summary(event_platform)
    event["actor"], actor_redactions = _optional_summary(raw_event.get("actor"))
    event["trace_id"], trace_redactions = _optional_summary(raw_event.get("trace_id"))
    event["span_id"], span_redactions = _optional_summary(raw_event.get("span_id"))
    redactions.extend(platform_redactions + actor_redactions + trace_redactions + span_redactions + event_id_redactions)
    event["redactions"] = redactions
    return event


def source_sha256(raw: bytes) -> str:
    """Return the deterministic digest used as the source anchor."""
    return hashlib.sha256(raw).hexdigest()


def canonical_warning(warning: Mapping[str, object]) -> dict[str, object]:
    """Redact warning text while retaining safe source anchors."""
    result: dict[str, object] = {}
    redactions: list[str] = []
    for key, value in warning.items():
        key_name = str(key)
        if key_name in {"source_line", "source_path", "location", "sequence"}:
            if isinstance(value, (int, str)) and not isinstance(value, bool):
                if isinstance(value, str):
                    result[key_name], seen = summary(value)
                    redactions.extend(seen)
                else:
                    result[key_name] = value
            continue
        if isinstance(value, str):
            result[key_name], seen = summary(value)
            redactions.extend(seen)
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            safe_values = []
            for item in value:
                safe_item, seen = summary(item)
                safe_values.append(safe_item)
                redactions.extend(seen)
            result[key_name] = safe_values
        elif isinstance(value, (int, float, bool)) or value is None:
            result[key_name] = value
        elif isinstance(value, Mapping):
            result[key_name] = {"fields": sorted(str(field) for field in value)}
        else:
            result[key_name] = type(value).__name__
    if redactions:
        result["redactions"] = redactions
    return result


def source_metadata(
    path: Path,
    raw: bytes,
    *,
    format_name: str,
    platform: str,
    adapter_version: str,
) -> dict[str, object]:
    """Build the redacted source metadata for a normalized document."""
    displayed_path, _ = redact_text(str(path))
    return {
        "path": displayed_path,
        "sha256": source_sha256(raw),
        "format": format_name,
        "platform": platform,
        "adapter_version": adapter_version,
    }
