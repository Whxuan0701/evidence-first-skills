#!/usr/bin/env python3
"""Audit agent benchmark episode exports without overstating the evidence.

The implementation intentionally stays offline and dependency-free. Input
records are treated as untrusted data and are reduced to a small normalized
shape before any metric or finding is rendered.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


EXIT_OK = 0
EXIT_INPUT = 2
EXIT_OUTPUT_CONFLICT = 3
EXIT_BLOCKING = 4
EXIT_UNKNOWN = 5

TIMEOUT_POLICIES = {"require", "failure", "exclude", "censored"}
OUTCOMES = {"success", "failure", "timeout", "unknown"}

DEFAULT_SUCCESS_VALUES = {"success", "succeeded", "passed", "pass", "complete", "completed", "done", "ok"}
DEFAULT_FAILURE_VALUES = {"failure", "failed", "failure", "error", "errored", "invalid", "rejected"}
DEFAULT_TIMEOUT_VALUES = {"timeout", "timed_out", "timed-out", "censored", "deadline_exceeded", "deadline-exceeded"}
DEFAULT_CONDITION_FIELDS = (
    "model",
    "model_name",
    "model_version",
    "prompt_version",
    "system_prompt_hash",
    "tool_version",
    "tools_hash",
    "dataset_version",
    "seed",
    "temperature",
    "top_p",
    "max_tokens",
    "environment_hash",
    "container_image",
    "code_commit",
)

_EPISODE_ID_FIELDS = ("episode_id", "episodeId", "id", "case_id", "caseId")
_TASK_ID_FIELDS = ("task_id", "taskId", "sample_id", "sampleId")
_ELIGIBILITY_FIELDS = ("eligible", "sample_eligible", "sampleEligible", "included", "include")
_SUCCESS_FIELDS = ("success", "passed", "pass")
_OUTCOME_FIELDS = ("outcome", "result", "status", "state")
_TIMEOUT_BOOL_FIELDS = ("timeout", "timed_out", "timedOut", "censored", "deadline_exceeded")
_HUMAN_FIELDS = (
    "human_intervention",
    "humanIntervention",
    "manual_intervention",
    "manualIntervention",
    "assisted",
    "human_assisted",
    "humanAssisted",
)
_AUTONOMOUS_FIELDS = ("autonomous", "is_autonomous", "isAutonomous")
_DURATION_FIELDS = ("duration_ms", "durationMs", "latency_ms", "latencyMs", "elapsed_ms", "elapsedMs")
_ATTEMPT_FIELDS = ("attempt", "attempt_number", "attemptNumber", "try", "retry_index")
_RETRY_FIELDS = ("retry_of", "retryOf", "parent_episode_id", "parentEpisodeId")


class InputError(ValueError):
    """Raised when an input or specification cannot be audited."""


class OutputConflictError(ValueError):
    """Raised when writing would overwrite an existing artifact."""


@dataclass
class ParsedInput:
    """Parsed records plus source metadata and parser warnings."""

    records: list[dict[str, Any]]
    warnings: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    source_path: Path | None = None
    source_sha256: str | None = None


@dataclass
class Rules:
    success_field: str | None = None
    success_values: set[str] = field(default_factory=lambda: set(DEFAULT_SUCCESS_VALUES))
    failure_field: str | None = None
    failure_values: set[str] = field(default_factory=lambda: set(DEFAULT_FAILURE_VALUES))
    timeout_field: str | None = None
    timeout_values: set[str] = field(default_factory=lambda: set(DEFAULT_TIMEOUT_VALUES))
    eligibility_field: str | None = None
    condition_fields: tuple[str, ...] = ()
    required_condition_fields: tuple[str, ...] = ()
    timeout_policy: str = "require"
    declared_success: bool = False


@dataclass
class Episode:
    """Bounded normalized episode representation.

    Fields prefixed with an underscore are internal and never emitted directly
    in reports. Keeping the raw identity internally prevents redaction from
    accidentally merging two distinct IDs.
    """

    episode_id: str
    source_line: int
    logical_id: str
    outcome: str
    outcome_source: str
    eligible: bool | None
    eligibility_present: bool
    human_intervention: bool | None
    autonomy_present: bool
    duration_ms: float | None
    task_id: str | None
    attempt: int | None
    retry_of: str | None
    condition_values: dict[str, Any]
    _identity: str = ""
    _raw_episode_id: str | None = None
    _raw_retry_of: str | None = None
    _had_explicit_success: bool = False
    _had_inferred_status: bool = False
    _invalid_duration: bool = False


class Redactor:
    """Redact common secrets and identifying paths from report strings."""

    _patterns = (
        ("token", re.compile(r"\bBearer\s+[A-Za-z0-9][A-Za-z0-9._~+/=-]{7,}", re.IGNORECASE)),
        (
            "token",
            re.compile(
                r"\b(?:api[_-]?key|x-api-key|access[_-]?token|secret[_-]?key|client[_-]?secret)"
                r"\s*[:=]\s*[\"']?[A-Za-z0-9][A-Za-z0-9._~+/=-]{7,}[\"']?",
                re.IGNORECASE,
            ),
        ),
        (
            "token",
            re.compile(
                r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]+|ghp_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|"
                r"AIza[A-Za-z0-9_-]+|xox[baprs]-[A-Za-z0-9-]+|AKIA[0-9A-Z]{16})\b"
            ),
        ),
        ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        ("user_path", re.compile(r"/(?:Users|home)/[^,;\"'\n)\]}]+")),
    )

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.truncated = 0

    def text(self, value: Any, limit: int = 300) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            try:
                value = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            except (TypeError, ValueError):
                value = str(value)
        result = value
        for category, pattern in self._patterns:
            result, count = pattern.subn("[REDACTED_%s]" % category.upper(), result)
            if count:
                self.counts[category] = self.counts.get(category, 0) + count
        result = " ".join(result.split())
        if len(result) > limit:
            self.truncated += 1
            result = result[:limit]
        return result


def _lookup(record: Mapping[str, Any], fields: Sequence[str]) -> tuple[bool, Any, str | None]:
    for field_name in fields:
        if field_name in record:
            return True, record[field_name], field_name
    return False, None, None


def _string_set(value: Any, default: Iterable[str]) -> set[str]:
    if value is None:
        return set(default)
    if isinstance(value, str):
        return {value.strip().lower()}
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray, str)):
        return {str(item).strip().lower() for item in value if str(item).strip()}
    return set(default)


def _nested_rule(spec: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    nested = spec.get(name)
    return nested if isinstance(nested, Mapping) else None


def _rule_field(spec: Mapping[str, Any], name: str, aliases: Sequence[str]) -> str | None:
    nested = _nested_rule(spec, name)
    if nested and isinstance(nested.get("field"), str) and nested["field"].strip():
        return nested["field"].strip()
    flat = spec.get("%s_field" % name)
    if isinstance(flat, str) and flat.strip():
        return flat.strip()
    return aliases[0] if name == "eligibility" else None


def _rule_values(spec: Mapping[str, Any], name: str, default: Iterable[str]) -> set[str]:
    nested = _nested_rule(spec, name)
    if nested is not None:
        value = nested.get("values")
        if value is not None:
            return _string_set(value, default)
    flat = spec.get("%s_values" % name)
    return _string_set(flat, default)


def _parse_rules(spec: Mapping[str, Any], timeout_policy: str | None) -> Rules:
    if not isinstance(spec, Mapping):
        raise InputError("spec must be a JSON object")
    policy_value = timeout_policy or spec.get("timeout_policy") or "require"
    if not isinstance(policy_value, str) or policy_value not in TIMEOUT_POLICIES:
        raise InputError("timeout policy must be one of: %s" % ", ".join(sorted(TIMEOUT_POLICIES)))
    success_nested = _nested_rule(spec, "success")
    failure_nested = _nested_rule(spec, "failure")
    timeout_nested = _nested_rule(spec, "timeout")
    success_field = _rule_field(spec, "success", _SUCCESS_FIELDS)
    failure_field = _rule_field(spec, "failure", _OUTCOME_FIELDS)
    timeout_field = _rule_field(spec, "timeout", _OUTCOME_FIELDS)
    condition_fields = spec.get("condition_fields", ())
    required_fields = spec.get("required_condition_fields", ())
    if isinstance(condition_fields, str):
        condition_fields = [condition_fields]
    if isinstance(required_fields, str):
        required_fields = [required_fields]
    if not isinstance(condition_fields, Sequence) or isinstance(condition_fields, (bytes, bytearray)):
        raise InputError("condition_fields must be a JSON list")
    if not isinstance(required_fields, Sequence) or isinstance(required_fields, (bytes, bytearray)):
        raise InputError("required_condition_fields must be a JSON list")
    fields = tuple(str(item).strip() for item in condition_fields if str(item).strip())
    required = tuple(str(item).strip() for item in required_fields if str(item).strip())
    # A nested rule with a field/value declaration is an explicit success
    # definition. An explicit boolean `success` in every record is handled
    # separately during normalization.
    declared = bool(
        success_nested
        and (isinstance(success_nested.get("field"), str) or "values" in success_nested)
    ) or isinstance(spec.get("success_field"), str) or "success_values" in spec
    return Rules(
        success_field=success_field,
        success_values=_rule_values(spec, "success", DEFAULT_SUCCESS_VALUES),
        failure_field=failure_field,
        failure_values=_rule_values(spec, "failure", DEFAULT_FAILURE_VALUES),
        timeout_field=timeout_field,
        timeout_values=_rule_values(spec, "timeout", DEFAULT_TIMEOUT_VALUES),
        eligibility_field=(
            _nested_rule(spec, "eligibility").get("field")
            if _nested_rule(spec, "eligibility") and isinstance(_nested_rule(spec, "eligibility").get("field"), str)
            else (spec.get("eligibility_field") if isinstance(spec.get("eligibility_field"), str) else None)
        ),
        condition_fields=fields,
        required_condition_fields=required,
        timeout_policy=policy_value,
        declared_success=declared,
    )


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "y", "1", "included", "eligible", "assisted", "manual"}:
            return True
        if normalized in {"false", "no", "n", "0", "excluded", "ineligible", "autonomous"}:
            return False
    return None


def _safe_identity(value: Any, fallback: str) -> tuple[str, str | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return fallback, None
    if isinstance(value, (dict, list, tuple, set)):
        try:
            raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raw = str(value)
    else:
        raw = str(value)
    return raw, raw


def _normalize_status(value: Any) -> str:
    if isinstance(value, str):
        return value.strip().lower().replace(" ", "_")
    return ""


def _duration(value: Any) -> tuple[float | None, bool]:
    if isinstance(value, bool) or value is None:
        return None, value is not None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None, True
    if not isinstance(value, (int, float)) or not math.isfinite(float(value)) or float(value) < 0:
        return None, True
    return float(value), False


def _condition_container(
    record: Mapping[str, Any],
    metadata: Mapping[str, Any],
    fields: Sequence[str] = DEFAULT_CONDITION_FIELDS,
) -> Mapping[str, Any]:
    """Merge global, nested, and per-record condition values.

    ``fields`` includes user-declared names, so custom condition keys are not
    silently dropped merely because they are not in the conservative default
    list.
    """
    selected = tuple(dict.fromkeys((*fields, *DEFAULT_CONDITION_FIELDS)))
    merged: dict[str, Any] = {}
    for container in (metadata.get("conditions"), metadata.get("run"), metadata):
        if isinstance(container, Mapping):
            merged.update({key: container[key] for key in selected if key in container})
    nested = record.get("conditions")
    if isinstance(nested, Mapping):
        merged.update(nested)
    merged.update({key: record[key] for key in selected if key in record})
    return merged


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


def _fingerprint(values: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(values).encode("utf-8")).hexdigest()


def _outcome_for(record: Mapping[str, Any], rules: Rules) -> tuple[str, str, bool, bool]:
    """Return outcome, source, explicit-success flag, inferred-status flag."""
    # Timeout has precedence over a contradictory success marker.
    for field_name in _TIMEOUT_BOOL_FIELDS:
        present, value, _ = _lookup(record, (field_name,))
        if present and _parse_bool(value) is True:
            return "timeout", "explicit", False, False
    if rules.timeout_field:
        present, value, _ = _lookup(record, (rules.timeout_field,))
        if present and _normalize_status(value) in rules.timeout_values:
            return "timeout", "declared", False, False
    for field_name in _OUTCOME_FIELDS:
        present, value, _ = _lookup(record, (field_name,))
        if present and _normalize_status(value) in DEFAULT_TIMEOUT_VALUES:
            return "timeout", "inferred", False, True

    # Boolean success is the least ambiguous per-episode signal.
    for field_name in _SUCCESS_FIELDS:
        present, value, _ = _lookup(record, (field_name,))
        if present:
            parsed = _parse_bool(value)
            if parsed is True:
                return "success", "explicit", True, False
            if parsed is False:
                return "failure", "explicit", True, False

    if rules.success_field:
        present, value, _ = _lookup(record, (rules.success_field,))
        if present:
            normalized = _normalize_status(value)
            if normalized in rules.success_values:
                return "success", "declared", False, False
            if normalized in rules.failure_values:
                return "failure", "declared", False, False
            if normalized in rules.timeout_values:
                return "timeout", "declared", False, False
    for field_name in _OUTCOME_FIELDS:
        present, value, _ = _lookup(record, (field_name,))
        if not present:
            continue
        normalized = _normalize_status(value)
        if normalized in DEFAULT_SUCCESS_VALUES:
            return "success", "inferred", False, True
        if normalized in DEFAULT_FAILURE_VALUES:
            return "failure", "inferred", False, True
    return "unknown", "unknown", False, False


def _identity_for(raw_id: str | None, source_line: int) -> str:
    return raw_id if raw_id else "__line__%d" % source_line


def parse_records(
    records: Sequence[Mapping[str, Any]],
    source_lines: Sequence[int] | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> ParsedInput:
    """Normalize in-memory records for callers and tests."""
    if not isinstance(records, Sequence) or isinstance(records, (str, bytes, bytearray)):
        raise InputError("records must be a JSON list")
    lines = list(source_lines or range(1, len(records) + 1))
    normalized: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    for index, record in enumerate(records):
        line = lines[index] if index < len(lines) else index + 1
        if not isinstance(record, Mapping):
            warnings.append({"code": "NON_OBJECT_RECORD", "source_line": line})
            continue
        item = dict(record)
        item["_source_line"] = line
        normalized.append(item)
    if not normalized:
        raise InputError("input contains no usable episode objects")
    return ParsedInput(records=normalized, warnings=warnings, metadata=dict(metadata or {}))


def _extract_json_payload(value: Any, source_line: int = 1) -> tuple[list[Mapping[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    metadata: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, Mapping)], metadata, warnings
    if not isinstance(value, Mapping):
        raise InputError("JSON root must be an object or list")
    for key in ("metadata", "meta", "run", "conditions"):
        candidate = value.get(key)
        if isinstance(candidate, Mapping):
            if key == "conditions":
                metadata.setdefault("conditions", {}).update(candidate)
            else:
                metadata[key] = dict(candidate)
    for key in ("episodes", "records", "results", "items"):
        candidate = value.get(key)
        if isinstance(candidate, list):
            return [item for item in candidate if isinstance(item, Mapping)], metadata, warnings
    if any(key in value for key in _EPISODE_ID_FIELDS + _SUCCESS_FIELDS + _OUTCOME_FIELDS + _ELIGIBILITY_FIELDS):
        return [value], metadata, warnings
    raise InputError("JSON object has no episodes/records list")


def load_input(path: Path) -> ParsedInput:
    """Load a local JSON or JSONL episode export."""
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise InputError("input must be a regular local file")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise InputError("cannot read input file") from exc
    if not raw.strip():
        raise InputError("input file is empty")
    digest = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputError("input must be UTF-8 JSON or JSONL") from exc
    records: list[Mapping[str, Any]] = []
    metadata: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []
    if path.suffix.lower() == ".json":
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InputError("invalid JSON input") from exc
        records, metadata, warnings = _extract_json_payload(value)
        lines = [1] * len(records)
    else:
        lines: list[int] = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                warnings.append({"code": "INVALID_JSON_LINE", "source_line": line_number})
                continue
            if isinstance(value, Mapping) and any(key in value for key in ("episodes", "records", "results", "items")):
                nested, nested_meta, nested_warnings = _extract_json_payload(value, line_number)
                records.extend(nested)
                lines.extend([line_number] * len(nested))
                metadata.update(nested_meta)
                warnings.extend(nested_warnings)
            elif isinstance(value, Mapping):
                records.append(value)
                lines.append(line_number)
            else:
                warnings.append({"code": "NON_OBJECT_RECORD", "source_line": line_number})
        if not records:
            raise InputError("JSONL input contains no usable episode objects")
    parsed = parse_records(records, lines, metadata)
    parsed.warnings[:0] = warnings
    parsed.source_path = path
    parsed.source_sha256 = digest
    return parsed


def _normalize_episode(
    record: Mapping[str, Any],
    rules: Rules,
    metadata: Mapping[str, Any],
    redactor: Redactor,
    source_line: int,
) -> Episode:
    present_id, value_id, _ = _lookup(record, _EPISODE_ID_FIELDS)
    raw_id = str(value_id) if present_id and value_id is not None else None
    identity = _identity_for(raw_id, source_line)
    public_id = redactor.text(raw_id or "episode-%04d" % source_line, 160)
    present_task, value_task, _ = _lookup(record, _TASK_ID_FIELDS)
    task_id = redactor.text(value_task, 160) if present_task and value_task is not None else None
    raw_retry: str | None = None
    present_retry, value_retry, _ = _lookup(record, _RETRY_FIELDS)
    if present_retry and value_retry is not None:
        raw_retry = str(value_retry)
    raw_attempt, value_attempt, _ = _lookup(record, _ATTEMPT_FIELDS)
    attempt: int | None = None
    if raw_attempt and isinstance(value_attempt, (int, float)) and not isinstance(value_attempt, bool):
        if float(value_attempt).is_integer() and value_attempt >= 0:
            attempt = int(value_attempt)
    if raw_attempt and attempt is None and value_attempt is not None:
        try:
            candidate = int(str(value_attempt).strip())
            if candidate >= 0:
                attempt = candidate
        except (TypeError, ValueError):
            pass
    outcome, outcome_source, explicit_success, inferred_status = _outcome_for(record, rules)
    present_eligible, value_eligible, eligibility_field = _lookup(
        record,
        (rules.eligibility_field,) if rules.eligibility_field else _ELIGIBILITY_FIELDS,
    )
    eligible = _parse_bool(value_eligible) if present_eligible else None
    present_human, value_human, _ = _lookup(record, _HUMAN_FIELDS)
    human = _parse_bool(value_human) if present_human else None
    autonomy_present = present_human
    if human is None:
        present_auto, value_auto, _ = _lookup(record, _AUTONOMOUS_FIELDS)
        parsed_auto = _parse_bool(value_auto) if present_auto else None
        if parsed_auto is not None:
            human = not parsed_auto
            autonomy_present = True
    if not autonomy_present:
        # A non-empty intervention event list is a useful explicit signal.
        events = record.get("intervention_events", record.get("human_events"))
        if isinstance(events, Sequence) and not isinstance(events, (str, bytes, bytearray)):
            human = bool(events)
            autonomy_present = True
    present_duration, value_duration, _ = _lookup(record, _DURATION_FIELDS)
    duration, invalid_duration = _duration(value_duration) if present_duration else (None, False)
    selected_fields = tuple(
        dict.fromkeys(
            (*rules.condition_fields, *rules.required_condition_fields, *DEFAULT_CONDITION_FIELDS)
        )
    )
    container = _condition_container(record, metadata, selected_fields)
    condition_values = {name: container[name] for name in selected_fields if name in container}
    return Episode(
        episode_id=public_id,
        source_line=source_line,
        logical_id=identity,
        outcome=outcome,
        outcome_source=outcome_source,
        eligible=eligible,
        eligibility_present=present_eligible,
        human_intervention=human,
        autonomy_present=autonomy_present,
        duration_ms=duration,
        task_id=task_id,
        attempt=attempt,
        retry_of=redactor.text(raw_retry, 160) if raw_retry else None,
        condition_values=condition_values,
        _identity=identity,
        _raw_episode_id=raw_id,
        _raw_retry_of=raw_retry,
        _had_explicit_success=explicit_success,
        _had_inferred_status=inferred_status,
        _invalid_duration=invalid_duration,
    )


def _root_for(identity: str, parent: str | None, known: set[str], cache: dict[str, str], visiting: set[str]) -> str:
    if identity in cache:
        return cache[identity]
    if not parent or parent not in known or parent == identity or parent in visiting:
        cache[identity] = identity
        return identity
    visiting.add(identity)
    root = _root_for(parent, None, known, cache, visiting)
    visiting.discard(identity)
    cache[identity] = root
    return root


def _collapse_episodes(episodes: Sequence[Episode]) -> tuple[list[Episode], list[list[Episode]], list[dict[str, Any]]]:
    """Collapse explicit duplicate IDs and retry chains deterministically."""
    known = {episode._identity for episode in episodes if episode._raw_episode_id}
    parent_by_identity = {
        episode._identity: episode._raw_retry_of
        for episode in episodes
        if episode._raw_episode_id and episode._raw_retry_of in known
    }
    cache: dict[str, str] = {}
    groups: dict[str, list[Episode]] = {}
    for episode in episodes:
        root = _root_for(episode._identity, parent_by_identity.get(episode._identity), known, cache, set())
        groups.setdefault(root, []).append(episode)
    selected: list[Episode] = []
    duplicate_groups: list[list[Episode]] = []
    warnings: list[dict[str, Any]] = []
    for members in groups.values():
        ordered = sorted(members, key=lambda item: (item.attempt is not None, item.attempt or -1, item.source_line))
        winner = ordered[-1]
        selected.append(winner)
        if len(members) > 1:
            duplicate_groups.append(ordered)
            outcomes = {member.outcome for member in members if member.outcome != "unknown"}
            if len(outcomes) > 1:
                warnings.append({"code": "DUPLICATE_EPISODE_CONFLICT", "episodes": ordered})
    selected.sort(key=lambda item: item.source_line)
    return selected, duplicate_groups, warnings


def _evidence(episode: Episode) -> dict[str, Any]:
    return {"episode_id": episode.episode_id, "source_line": episode.source_line}


def _finding(
    number: int,
    code: str,
    severity: str,
    classification: str,
    message: str,
    episodes: Sequence[Episode] = (),
    redactor: Redactor | None = None,
) -> dict[str, Any]:
    if redactor:
        message = redactor.text(message)
    return {
        "finding_id": "finding-%04d" % number,
        "code": code,
        "severity": severity,
        "classification": classification,
        "message": message,
        "evidence": [_evidence(episode) for episode in episodes],
    }


def _nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    rank = max(1, math.ceil(percentile / 100.0 * len(ordered)))
    result = ordered[rank - 1]
    return int(result) if result.is_integer() else result


def _status_for_report(findings: Sequence[Mapping[str, Any]], unknowns: Sequence[str]) -> str:
    if any(item.get("severity") == "blocking" for item in findings):
        return "BLOCKED"
    if unknowns:
        return "UNKNOWN"
    if findings:
        return "REVIEW"
    return "PASS"


def audit_evaluation(
    parsed: ParsedInput,
    spec: Mapping[str, Any] | None,
    timeout_policy: str | None = None,
) -> dict[str, Any]:
    """Audit parsed episodes and return a stable, redacted report mapping."""
    if not isinstance(parsed, ParsedInput):
        raise InputError("parsed input has an invalid type")
    rules = _parse_rules(spec or {}, timeout_policy)
    redactor = Redactor()
    episodes = [
        _normalize_episode(
            record,
            rules,
            parsed.metadata,
            redactor,
            int(record.get("_source_line", index + 1)),
        )
        for index, record in enumerate(parsed.records)
    ]
    selected, duplicate_groups, duplicate_warnings = _collapse_episodes(episodes)
    findings: list[dict[str, Any]] = []
    unknowns: list[str] = []

    def add(code: str, severity: str, classification: str, message: str, evidence: Sequence[Episode] = ()) -> None:
        findings.append(_finding(len(findings) + 1, code, severity, classification, message, evidence, redactor))

    # Carry parser/collapse warnings into bounded findings.
    for warning in parsed.warnings:
        code = str(warning.get("code", "PARSER_WARNING"))
        line = warning.get("source_line")
        suffix = " at source line %s" % line if isinstance(line, int) else ""
        add(code, "warning", "unknown", "Input warning%s; affected records were not silently repaired." % suffix)
        unknowns.append(code)
    for warning in duplicate_warnings:
        members = warning.get("episodes", [])
        add(
            str(warning.get("code", "DUPLICATE_EPISODE_CONFLICT")),
            "blocking",
            "observed",
            "Repeated logical episode records have conflicting outcomes; provisional metrics use the latest/highest attempt.",
            members,
        )

    missing_id = [episode for episode in episodes if episode._raw_episode_id is None]
    if missing_id:
        add("MISSING_EPISODE_ID", "warning", "observed", "Some records lack an episode ID and were kept separate by source line.", missing_id)
        unknowns.append("MISSING_EPISODE_ID")
    unresolved_retry = [
        episode
        for episode in episodes
        if episode._raw_retry_of and episode._raw_retry_of not in {item._raw_episode_id for item in episodes if item._raw_episode_id}
    ]
    if unresolved_retry:
        add("UNRESOLVED_RETRY_LINK", "warning", "observed", "A retry link points to an episode ID not present in the export.", unresolved_retry)
        unknowns.append("UNRESOLVED_RETRY_LINK")

    any_eligibility = any(episode.eligibility_present for episode in episodes)
    eligible_selected: list[Episode] = []
    excluded_ineligible = 0
    missing_eligibility: list[Episode] = []
    for episode in selected:
        if episode.eligible is False:
            excluded_ineligible += 1
        elif episode.eligible is True:
            eligible_selected.append(episode)
        elif not any_eligibility:
            eligible_selected.append(episode)
        else:
            missing_eligibility.append(episode)
    if missing_eligibility:
        add("MISSING_ELIGIBILITY", "blocking", "unknown", "Some logical episodes have no eligibility value while eligibility is declared for other records; they are excluded from the denominator.", missing_eligibility)
        unknowns.append("MISSING_ELIGIBILITY")
    elif not any_eligibility:
        add("ELIGIBILITY_ASSUMED", "warning", "inferred", "No eligibility field was present; all logical episodes were provisionally treated as eligible.", selected)
        unknowns.append("ELIGIBILITY_ASSUMED")

    timeout_episodes = [episode for episode in eligible_selected if episode.outcome == "timeout"]
    effective = list(eligible_selected)
    if timeout_episodes and rules.timeout_policy in {"exclude", "censored"}:
        effective = [episode for episode in effective if episode.outcome != "timeout"]
    if timeout_episodes and rules.timeout_policy == "require":
        add("TIMEOUT_POLICY_REQUIRED", "blocking", "unknown", "Timeout records are present but no explicit timeout policy was selected; rates are withheld.", timeout_episodes)
        unknowns.append("TIMEOUT_POLICY_REQUIRED")

    # Resolve the success-definition state before calculating rates.
    unknown_outcomes = [episode for episode in effective if episode.outcome == "unknown"]
    explicit_count = sum(episode._had_explicit_success for episode in effective)
    inferred_count = sum(episode._had_inferred_status for episode in effective)
    declared = rules.declared_success
    if unknown_outcomes:
        add("UNKNOWN_OUTCOME", "warning", "unknown", "Some denominator records do not expose a recognized success, failure, or timeout outcome.", unknown_outcomes)
        unknowns.append("UNKNOWN_OUTCOME")
    if not effective:
        add("EMPTY_ELIGIBLE_SET", "blocking", "unknown", "No logical episodes remain in the audited denominator.", selected)
        unknowns.append("EMPTY_ELIGIBLE_SET")
    elif not explicit_count and not inferred_count and not declared:
        add("MISSING_SUCCESS_DEFINITION", "blocking", "unknown", "No explicit or recognized success definition is available for the audited records.", effective)
        unknowns.append("MISSING_SUCCESS_DEFINITION")
    elif inferred_count and not declared and not explicit_count:
        add("INFERRED_SUCCESS_DEFINITION", "warning", "inferred", "Outcome words were mapped using conventional status values; declare a success rule for a defensible benchmark claim.", effective)
        unknowns.append("INFERRED_SUCCESS_DEFINITION")

    if timeout_episodes and rules.timeout_policy == "require":
        metric_denominator: list[Episode] = []
    else:
        metric_denominator = effective
    success = [episode for episode in metric_denominator if episode.outcome == "success"]
    failures = [episode for episode in metric_denominator if episode.outcome == "failure" or (episode.outcome == "timeout" and rules.timeout_policy == "failure")]
    timeouts = [episode for episode in metric_denominator if episode.outcome == "timeout"]
    unknown_metric = [episode for episode in metric_denominator if episode.outcome == "unknown"]
    autonomous_success = [episode for episode in success if episode.human_intervention is False]
    assisted_success = [episode for episode in success if episode.human_intervention is True]
    autonomy_unknown_success = [episode for episode in success if episode.human_intervention is None]
    if autonomy_unknown_success:
        add("MISSING_AUTONOMY_EVIDENCE", "warning", "unknown", "Successful records lack a reliable human-intervention or autonomy field; autonomous rate is withheld.", autonomy_unknown_success)
        unknowns.append("MISSING_AUTONOMY_EVIDENCE")

    denominator = len(metric_denominator)
    rates_known = bool(denominator) and not (timeout_episodes and rules.timeout_policy == "require")
    if not (explicit_count or inferred_count or declared):
        rates_known = False

    durations = [episode.duration_ms for episode in metric_denominator if episode.duration_ms is not None]
    invalid_durations = [episode for episode in selected if episode._invalid_duration]
    if invalid_durations:
        add("INVALID_DURATION", "warning", "observed", "One or more duration values were non-finite, negative, or non-numeric and were omitted from latency metrics.", invalid_durations)
        unknowns.append("INVALID_DURATION")
    missing_duration = [episode for episode in metric_denominator if episode.duration_ms is None]
    if metric_denominator and not durations:
        add("MISSING_DURATION", "warning", "unknown", "No usable duration values are available for latency percentiles.", metric_denominator)
        unknowns.append("MISSING_DURATION")

    # Conditions are compared only over the logical, eligible records.
    condition_fields = rules.condition_fields or tuple(
        field_name
        for field_name in DEFAULT_CONDITION_FIELDS
        if any(field_name in episode.condition_values for episode in eligible_selected)
    )
    condition_fingerprints: dict[str, list[Episode]] = {}
    condition_missing: list[Episode] = []
    for episode in eligible_selected:
        values = {name: episode.condition_values[name] for name in condition_fields if name in episode.condition_values}
        if rules.required_condition_fields and any(name not in values for name in rules.required_condition_fields):
            condition_missing.append(episode)
        if values:
            condition_fingerprints.setdefault(_fingerprint(values), []).append(episode)
    if rules.required_condition_fields and condition_missing:
        add("INCOMPLETE_CONDITIONS", "blocking", "unknown", "Required frozen-condition fields are missing from some eligible episodes.", condition_missing)
        unknowns.append("INCOMPLETE_CONDITIONS")
    elif condition_fields and any(not episode.condition_values for episode in eligible_selected):
        absent = [episode for episode in eligible_selected if not episode.condition_values]
        add("INCOMPLETE_CONDITIONS", "warning", "unknown", "Condition metadata is present for some episodes but absent for others.", absent)
        unknowns.append("INCOMPLETE_CONDITIONS")
    if len(condition_fingerprints) > 1:
        drift = [episode for members in condition_fingerprints.values() for episode in members]
        add("CONDITION_DRIFT", "blocking", "observed", "Selected run-condition fields differ across eligible episodes; the benchmark is not frozen.", drift)
    if not condition_fields and not rules.required_condition_fields:
        add("CONDITIONS_NOT_DECLARED", "warning", "unknown", "No condition fields were available or declared; reproducibility cannot be established.", eligible_selected)
        unknowns.append("CONDITIONS_NOT_DECLARED")

    summary = {
        "raw_record_count": len(episodes),
        "logical_episode_count": len(selected),
        "audited_episode_count": len(metric_denominator),
        "excluded_ineligible": excluded_ineligible,
        "excluded_missing_eligibility": len(missing_eligibility),
        "duplicate_or_retry_groups": len(duplicate_groups),
        "timeout_count": len(timeout_episodes),
        "timeout_policy": rules.timeout_policy,
        "success_definition": "declared" if declared else ("explicit" if explicit_count else ("inferred" if inferred_count else "missing")),
    }
    metrics: dict[str, Any] = {
        "denominator": denominator,
        "success_count": len(success),
        "failure_count": len(failures),
        "timeout_count": len(timeouts),
        "unknown_count": len(unknown_metric),
        "autonomous_success_count": len(autonomous_success),
        "human_assisted_success_count": len(assisted_success),
        "autonomy_unknown_success_count": len(autonomy_unknown_success),
        "success_rate": (len(success) / denominator if rates_known else None),
        "failure_rate": (len(failures) / denominator if rates_known else None),
        "unknown_rate": (len(unknown_metric) / denominator if rates_known else None),
        "autonomous_success_rate": (
            len(autonomous_success) / denominator
            if rates_known and not autonomy_unknown_success
            else None
        ),
        "human_assisted_success_rate": (len(assisted_success) / denominator if rates_known else None),
        "latency_p50_ms": _nearest_rank(durations, 50),
        "latency_p95_ms": _nearest_rank(durations, 95),
        "latency_sample_count": len(durations),
        "latency_missing_count": len(missing_duration),
        "latency_includes_censored": any(episode.outcome == "timeout" for episode in metric_denominator),
    }
    report = {
        "schema_version": "1",
        "status": _status_for_report(findings, unknowns),
        "source": {
            "name": redactor.text(parsed.source_path.name if parsed.source_path else "in-memory", 160),
            "sha256": parsed.source_sha256,
            "format": "json" if parsed.source_path and parsed.source_path.suffix.lower() == ".json" else "jsonl",
        },
        "summary": summary,
        "metrics": metrics,
        "findings": findings,
        "unknowns": list(dict.fromkeys(unknowns)),
        "condition_audit": {
            "fields": list(condition_fields),
            "fingerprint_count": len(condition_fingerprints),
            "fingerprints": sorted(condition_fingerprints),
            "required_fields": list(rules.required_condition_fields),
        },
        "redaction": {
            "redaction_counts": dict(sorted(redactor.counts.items())),
            "truncated_strings": redactor.truncated,
        },
    }
    return report


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _md(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("`", "'").replace("|", "\\|").replace("\n", " ")


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a compact review sheet without copying raw input records."""
    summary = report.get("summary", {})
    metrics = report.get("metrics", {})
    lines = [
        "# Agent Evaluation Integrity",
        "",
        "Status: **%s**" % _md(report.get("status", "UNKNOWN")),
        "",
        "This is an evidence-bounded audit of an offline episode export, not a quality certificate.",
        "",
        "## Source",
        "",
        "- File: `%s`" % _md(report.get("source", {}).get("name", "")),
        "- SHA-256: `%s`" % _md(report.get("source", {}).get("sha256", "")),
        "",
        "## Counts",
        "",
        "| Item | Value |",
        "| --- | ---: |",
    ]
    for key in (
        "raw_record_count",
        "logical_episode_count",
        "audited_episode_count",
        "excluded_ineligible",
        "excluded_missing_eligibility",
        "duplicate_or_retry_groups",
        "timeout_count",
    ):
        lines.append("| %s | %s |" % (_md(key.replace("_", " ")), _md(summary.get(key, ""))))
    lines.extend(["", "## Metrics", "", "| Metric | Value |", "| --- | ---: |"])
    for key in (
        "denominator",
        "success_count",
        "failure_count",
        "timeout_count",
        "unknown_count",
        "success_rate",
        "autonomous_success_rate",
        "human_assisted_success_rate",
        "latency_p50_ms",
        "latency_p95_ms",
    ):
        lines.append("| %s | %s |" % (_md(key.replace("_", " ")), _md(metrics.get(key, "UNKNOWN"))))
    lines.extend(["", "## Findings", ""])
    findings = report.get("findings", [])
    if not findings:
        lines.append("No findings.")
    else:
        lines.extend(["| Code | Severity | Classification | Message | Evidence |", "| --- | --- | --- | --- | --- |"])
        for finding in findings:
            evidence = ", ".join(
                "%s:L%s" % (_md(item.get("episode_id", "")), item.get("source_line", "?"))
                for item in finding.get("evidence", [])
            )
            lines.append(
                "| %s | %s | %s | %s | %s |"
                % (
                    _md(finding.get("code", "")),
                    _md(finding.get("severity", "")),
                    _md(finding.get("classification", "")),
                    _md(finding.get("message", "")),
                    _md(evidence),
                )
            )
    lines.extend(["", "## Unknowns", ""])
    unknowns = report.get("unknowns", [])
    if unknowns:
        lines.extend("- `%s`" % _md(item) for item in unknowns)
    else:
        lines.append("None.")
    lines.extend(
        [
            "",
            "## Boundaries",
            "",
            "- Statuses and metrics are descriptive; no causal or statistical-significance claim is made.",
            "- Review and redact this report before sharing; it may contain source identifiers.",
            "",
        ]
    )
    return "\n".join(lines)


def _safe_output_dir(output_dir: Path) -> Path:
    if output_dir.exists() and output_dir.is_symlink():
        raise OutputConflictError("output directory must not be a symlink")
    return output_dir


def write_report(
    report: Mapping[str, Any],
    output_dir: Path,
    *,
    force: bool = False,
    source_path: Path | None = None,
) -> None:
    """Write all artifacts, refusing accidental overwrites and partial output."""
    output_dir = _safe_output_dir(Path(output_dir))
    if output_dir.exists() and not output_dir.is_dir():
        raise OutputConflictError("output path is not a directory")
    if source_path:
        try:
            source_resolved = Path(source_path).resolve()
            output_resolved = output_dir.resolve()
            if output_resolved == source_resolved:
                raise OutputConflictError("output directory must differ from input file")
            names = ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")
            if source_resolved.parent == output_resolved and source_resolved.name in names:
                raise OutputConflictError("output artifacts must not overwrite the input file")
        except OSError:
            pass
    names = ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")
    if output_dir.exists():
        conflicts = [name for name in names if (output_dir / name).exists() or (output_dir / name).is_symlink()]
        if conflicts and not force:
            raise OutputConflictError("output artifacts already exist; use --force")
        if any((output_dir / name).is_symlink() for name in names):
            raise OutputConflictError("output artifacts must not be symlinks")
    parent = output_dir.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    temp_path = Path(tempfile.mkdtemp(prefix=".agent-eval-integrity-", dir=str(parent)))
    try:
        (temp_path / "evaluation-integrity.json").write_text(_json_dump(report), encoding="utf-8")
        (temp_path / "evaluation-integrity.md").write_text(render_markdown(report), encoding="utf-8")
        redaction = report.get("redaction", {})
        (temp_path / "redaction-report.json").write_text(_json_dump(redaction), encoding="utf-8")
        output_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            os.replace(temp_path / name, output_dir / name)
    except OSError as exc:
        raise OutputConflictError("cannot write report artifacts") from exc
    finally:
        try:
            temp_path.rmdir()
        except OSError:
            pass


def _load_spec(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise InputError("spec must be a regular local JSON file")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InputError("invalid JSON spec") from exc
    if not isinstance(value, Mapping):
        raise InputError("spec must be a JSON object")
    return dict(value)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="local JSON or JSONL episode export")
    parser.add_argument("--spec", type=Path, help="optional local JSON success/condition specification")
    parser.add_argument("--output-dir", type=Path, default=Path("evaluation-integrity-output"))
    parser.add_argument("--timeout-policy", choices=sorted(TIMEOUT_POLICIES), help="override the spec timeout policy")
    parser.add_argument("--fail-on-unknown", action="store_true", help="return 5 when evidence is incomplete or inferred")
    parser.add_argument("--fail-on-blocking", action="store_true", help="return 4 when blocking findings exist")
    parser.add_argument("--force", action="store_true", help="replace existing named artifacts")
    parser.add_argument("--json", action="store_true", dest="json_output", help="also print the JSON report to stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        parsed = load_input(args.input)
        spec = _load_spec(args.spec)
        report = audit_evaluation(parsed, spec, args.timeout_policy)
        # Keep the source path internal for the overwrite guard, then remove it
        # before serializing so reports do not disclose personal directories.
        report_for_write = json.loads(_json_dump(report))
        write_report(report_for_write, args.output_dir, force=args.force, source_path=args.input)
        if args.json_output:
            sys.stdout.write(_json_dump(report_for_write))
        else:
            print("%s: %s" % (report_for_write["status"], args.output_dir))
        if args.fail_on_blocking and any(item.get("severity") == "blocking" for item in report_for_write["findings"]):
            return EXIT_BLOCKING
        if args.fail_on_unknown and report_for_write["unknowns"]:
            return EXIT_UNKNOWN
        return EXIT_OK
    except OutputConflictError as exc:
        print("output error: %s" % exc, file=sys.stderr)
        return EXIT_OUTPUT_CONFLICT
    except (InputError, OSError) as exc:
        print("input error: %s" % exc, file=sys.stderr)
        return EXIT_INPUT
    except KeyboardInterrupt:
        return EXIT_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
