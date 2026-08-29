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
import shutil
import stat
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
# Keep parser behavior consistent across Python versions. Python 3.11 applies
# its own limit to ``int`` conversion, while older runtimes do not.
MAX_JSON_INTEGER_DIGITS = 4096
_MAX_JSON_INTEGER_BOUND = 10**MAX_JSON_INTEGER_DIGITS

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
    # An explicit values list makes even a built-in timeout alias categorical.
    timeout_values_declared: bool = False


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
    _invalid_eligibility: bool = False
    _invalid_autonomy: bool = False
    _invalid_timeout: bool = False
    _field_conflicts: tuple[str, ...] = ()


class Redactor:
    """Redact common secrets and identifying paths from report strings."""

    _patterns = (
        ("token", re.compile(r"\bBearer\s+[A-Za-z0-9][A-Za-z0-9._~+/=-]{7,}", re.IGNORECASE)),
        (
            "token",
            re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE),
        ),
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
                r"([?&](?:token|api[_-]?key|access[_-]?token|secret|password|sig|signature)="
                r")[^&#\s]+",
                re.IGNORECASE,
            ),
        ),
        (
            "token",
            re.compile(
                r"\b(?:token|api[_-]?key|access[_-]?token|secret|password|sig|signature)"
                r"\s*[:=]\s*[\"']?[^\"'\s,;}\]]+",
                re.IGNORECASE,
            ),
        ),
        (
            "token",
            re.compile(
                r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]+|ghp_[A-Za-z0-9_]+|gho_[A-Za-z0-9_]+|"
                r"ghs_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|npm_[A-Za-z0-9_]+|"
                r"AIza[A-Za-z0-9_-]+|xox[baprs]-[A-Za-z0-9-]+|AKIA[0-9A-Z]{16})\b"
            ),
        ),
        ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        (
            "user_path",
            re.compile(
                r"(?i)(?:[A-Za-z]:[\\/](?:Users|home|Temp|tmp)[\\/]|"
                r"\\\\(?:Users|home|Temp|tmp)[\\/]|/(?:Users|home|tmp|private/tmp|var/folders)/)"
                r"[^,;\"'\n)\]}]+"
            ),
        ),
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
                try:
                    value = str(value)
                except (TypeError, ValueError, OverflowError):
                    value = "<unrepresentable:%s>" % type(value).__name__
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


def _alias_conflicts(
    record: Mapping[str, Any],
    fields: Sequence[str],
    normalize: Any,
) -> bool:
    """Detect contradictory values when one semantic field has aliases."""
    values = [normalize(record[field_name]) for field_name in fields if field_name in record]
    if len(values) < 2:
        return False
    return len({_canonical_json(value) for value in values}) > 1


def _optional_text_key(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
    else:
        try:
            text = str(value).strip()
        except (TypeError, ValueError, OverflowError):
            text = "<unrepresentable:%s>" % type(value).__name__
    return text or None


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
    # An absent declaration means "auto-detect accepted aliases" for
    # eligibility. Returning the first alias here would silently ignore
    # records that use ``included`` or ``include`` and would turn missing
    # eligibility into a false blocking condition.
    return None


def _rule_values(spec: Mapping[str, Any], name: str, default: Iterable[str]) -> set[str]:
    nested = _nested_rule(spec, name)
    if nested is not None:
        value = nested.get("values")
        if value is not None:
            return _string_set(value, default)
    flat = spec.get("%s_values" % name)
    return _string_set(flat, default)


def _valid_rule_field(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_rule_values(value: Any) -> bool:
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return bool(value) and all(isinstance(item, str) and item.strip() for item in value)
    return False


def _validate_rule_spec(spec: Mapping[str, Any], name: str, nested: Mapping[str, Any] | None) -> None:
    """Reject ambiguous declarations instead of silently falling back."""
    flat_field = "%s_field" % name
    flat_values = "%s_values" % name
    if flat_field in spec and not _valid_rule_field(spec.get(flat_field)):
        raise InputError("%s_field must be a non-empty string" % name)
    if flat_values in spec and not _valid_rule_values(spec.get(flat_values)):
        raise InputError("%s_values must contain non-empty strings" % name)
    if nested is None:
        if flat_values in spec and flat_field not in spec:
            raise InputError("%s_values requires %s_field" % (name, name))
        return
    if "field" in nested and not _valid_rule_field(nested.get("field")):
        raise InputError("%s rule field must be a non-empty string" % name)
    if "values" in nested and not _valid_rule_values(nested.get("values")):
        raise InputError("%s rule values must contain non-empty strings" % name)
    if "values" in nested and not _valid_rule_field(nested.get("field")):
        raise InputError("%s rule with values must declare a non-empty field" % name)


def _validate_nested_flat_consistency(
    spec: Mapping[str, Any],
    name: str,
    nested: Mapping[str, Any] | None,
) -> None:
    """Do not let two syntaxes silently select different rule semantics."""
    if nested is None:
        return
    nested_keys = {key for key in ("field", "values") if key in nested}
    flat_keys = {
        key
        for key in ("field", "values")
        if "%s_%s" % (name, key) in spec
    }
    if not nested_keys or not flat_keys:
        return
    if nested_keys != flat_keys:
        raise InputError("%s nested and flat declarations must specify the same fields" % name)
    nested_field = str(nested.get("field")).strip()
    flat_field = str(spec.get("%s_field" % name)).strip()
    if nested_field != flat_field:
        raise InputError("%s nested and flat field declarations conflict" % name)
    nested_values = _string_set(nested.get("values"), ())
    flat_values = _string_set(spec.get("%s_values" % name), ())
    if nested_values != flat_values:
        raise InputError("%s nested and flat value declarations conflict" % name)


def _validate_rule_overlaps(
    declarations: Sequence[tuple[str, str | None, set[str]]],
) -> None:
    """Reject a value that could simultaneously mean two different outcomes."""
    for index, (left_name, left_field, left_values) in enumerate(declarations):
        if not left_field:
            continue
        for right_name, right_field, right_values in declarations[index + 1 :]:
            if left_field == right_field and left_values.intersection(right_values):
                raise InputError(
                    "%s and %s rules overlap on field %s" % (left_name, right_name, left_field)
                )


def _parse_rules(spec: Mapping[str, Any], timeout_policy: str | None) -> Rules:
    if not isinstance(spec, Mapping):
        raise InputError("spec must be a JSON object")
    policy_value = timeout_policy or spec.get("timeout_policy") or "require"
    if not isinstance(policy_value, str) or policy_value not in TIMEOUT_POLICIES:
        raise InputError("timeout policy must be one of: %s" % ", ".join(sorted(TIMEOUT_POLICIES)))
    success_nested = _nested_rule(spec, "success")
    failure_nested = _nested_rule(spec, "failure")
    timeout_nested = _nested_rule(spec, "timeout")
    for name, nested in (("success", success_nested), ("failure", failure_nested), ("timeout", timeout_nested)):
        if name in spec and spec.get(name) is not None and nested is None:
            raise InputError("%s rule must be a JSON object" % name)
        _validate_rule_spec(spec, name, nested)
        _validate_nested_flat_consistency(spec, name, nested)
    eligibility_nested = _nested_rule(spec, "eligibility")
    if "eligibility" in spec and spec.get("eligibility") is not None and eligibility_nested is None:
        raise InputError("eligibility rule must be a JSON object")
    if eligibility_nested is not None:
        if "field" not in eligibility_nested or not _valid_rule_field(eligibility_nested.get("field")):
            raise InputError("eligibility rule must declare a non-empty field")
    if "eligibility_field" in spec and not _valid_rule_field(spec.get("eligibility_field")):
        raise InputError("eligibility_field must be a non-empty string")
    if eligibility_nested is not None and "eligibility_field" in spec:
        nested_field = str(eligibility_nested.get("field")).strip()
        flat_field = str(spec.get("eligibility_field")).strip()
        if nested_field != flat_field:
            raise InputError("eligibility nested and flat field declarations conflict")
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
    def normalize_field_names(values: Sequence[Any], label: str) -> tuple[str, ...]:
        normalized: list[str] = []
        for item in values:
            if not isinstance(item, str) or not item.strip() or len(item.strip()) > 256:
                raise InputError("%s entries must be non-empty strings up to 256 characters" % label)
            name = item.strip()
            if any(ord(character) < 32 for character in name):
                raise InputError("%s entries must not contain control characters" % label)
            if name not in normalized:
                normalized.append(name)
        return tuple(normalized)

    fields = normalize_field_names(condition_fields, "condition_fields")
    required = normalize_field_names(required_fields, "required_condition_fields")
    fields = tuple(dict.fromkeys((*fields, *required)))
    success_declared = bool(
        (success_nested and ("field" in success_nested or "values" in success_nested))
        or "success_field" in spec
        or "success_values" in spec
    )
    _validate_rule_overlaps(
        (
            ("success", success_field, _rule_values(spec, "success", DEFAULT_SUCCESS_VALUES)),
            ("failure", failure_field, _rule_values(spec, "failure", DEFAULT_FAILURE_VALUES)),
            ("timeout", timeout_field, _rule_values(spec, "timeout", DEFAULT_TIMEOUT_VALUES)),
        )
    )
    declared = bool(
        success_declared
    )
    timeout_values_declared = bool(
        (timeout_nested is not None and "values" in timeout_nested)
        or "timeout_values" in spec
    )
    return Rules(
        success_field=success_field,
        success_values=_rule_values(spec, "success", DEFAULT_SUCCESS_VALUES),
        failure_field=failure_field,
        failure_values=_rule_values(spec, "failure", DEFAULT_FAILURE_VALUES),
        timeout_field=timeout_field,
        timeout_values=_rule_values(spec, "timeout", DEFAULT_TIMEOUT_VALUES),
        eligibility_field=_rule_field(spec, "eligibility", _ELIGIBILITY_FIELDS),
        condition_fields=fields,
        required_condition_fields=required,
        timeout_policy=policy_value,
        declared_success=declared,
        timeout_values_declared=timeout_values_declared,
    )


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "y", "1", "included", "eligible", "assisted", "manual"}:
            return True
        if normalized in {"false", "no", "n", "0", "excluded", "ineligible", "autonomous"}:
            return False
    return None


def _parse_outcome_bool(value: Any) -> bool | None:
    """Parse only boolean spellings for success and timeout fields.

    Eligibility and intervention fields intentionally accept domain words such
    as ``included`` or ``manual``. Those words have no boolean meaning for an
    outcome field and must remain unknown instead of becoming a fabricated
    success, failure, or timeout.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "y", "1"}:
            return True
        if normalized in {"false", "no", "n", "0"}:
            return False
    return None


def _parse_autonomous(value: Any) -> bool | None:
    """Parse an autonomy field whose natural true value is 'autonomous'."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value == 1:
            return True
        if value == 0:
            return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "yes", "y", "1", "autonomous", "auto"}:
            return True
        if normalized in {"false", "no", "n", "0", "assisted", "manual", "human"}:
            return False
    return None


def _safe_identity(value: Any, fallback: str) -> tuple[str, str | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return fallback, None
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and abs(value) >= _MAX_JSON_INTEGER_BOUND
    ):
        return fallback, None
    if isinstance(value, (dict, list, tuple, set)):
        try:
            raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            try:
                raw = str(value)
            except (TypeError, ValueError, OverflowError):
                return fallback, None
    else:
        try:
            raw = str(value)
        except (TypeError, ValueError, OverflowError):
            return fallback, None
    raw = raw.strip()
    if not raw:
        return fallback, None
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
        except (OverflowError, TypeError, ValueError):
            return None, True
    if not isinstance(value, (int, float)):
        return None, True
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError):
        return None, True
    if not math.isfinite(normalized) or normalized < 0:
        return None, True
    return normalized, False


def _attempt(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            if math.isfinite(float(value)) and float(value).is_integer() and value >= 0:
                return int(value)
        except (OverflowError, ValueError):
            return None
    try:
        candidate = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return candidate if candidate >= 0 else None


def _attempt_alias_key(value: Any) -> tuple[str, Any]:
    parsed = _attempt(value)
    return ("value", parsed) if parsed is not None else ("invalid", _optional_text_key(value))


def _duration_alias_key(value: Any) -> tuple[str, Any]:
    parsed, invalid = _duration(value)
    return ("invalid", _optional_text_key(value)) if invalid else ("value", parsed)


def _condition_container(
    record: Mapping[str, Any],
    metadata: Mapping[str, Any],
    fields: Sequence[str] = DEFAULT_CONDITION_FIELDS,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Merge global, nested, and per-record condition values.

    ``fields`` includes user-declared names, so custom condition keys are not
    silently dropped merely because they are not in the conservative default
    list.
    """
    selected = tuple(dict.fromkeys((*fields, *DEFAULT_CONDITION_FIELDS)))
    merged: dict[str, Any] = {}
    observed: dict[str, set[str]] = {}
    visited: set[int] = set()

    def merge_values(container: Any) -> None:
        if not isinstance(container, Mapping):
            return
        for key in selected:
            if key in container:
                value = container[key]
                observed.setdefault(key, set()).add(_canonical_json(value))
                merged[key] = value

    def merge_tree(container: Any) -> None:
        if isinstance(container, Mapping):
            identity = id(container)
            if identity in visited:
                return
            visited.add(identity)
            merge_values(container)
            for alias in ("conditions", "run", "metadata", "meta"):
                merge_tree(container.get(alias))

    merge_tree(metadata)
    merge_tree(record)
    conflicts = tuple(sorted(key for key, values in observed.items() if len(values) > 1))
    return merged, conflicts


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        try:
            return str(value)
        except (TypeError, ValueError, OverflowError):
            return "<unrepresentable:%s>" % type(value).__name__


def _parse_json_int(raw: str) -> int:
    """Parse JSON integers with a portable resource bound."""
    digits = raw[1:] if raw.startswith("-") else raw
    if len(digits) > MAX_JSON_INTEGER_DIGITS:
        raise ValueError("JSON integer exceeds the %d digit limit" % MAX_JSON_INTEGER_DIGITS)
    return int(raw)


def _json_loads_with_duplicate_detection(text: str) -> tuple[Any, bool]:
    """Decode JSON while retaining whether any object key was repeated."""
    duplicate = False

    def object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                duplicate = True
            result[key] = value
        return result

    value = json.loads(
        text,
        object_pairs_hook=object_pairs_hook,
        parse_int=_parse_json_int,
    )
    return value, duplicate


def _fingerprint(values: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(values).encode("utf-8")).hexdigest()


def _outcome_for(
    record: Mapping[str, Any],
    rules: Rules,
) -> tuple[str, str, bool, bool, bool, bool]:
    """Return normalized outcome evidence without using silent precedence."""
    signals: list[tuple[str, str, str]] = []
    unrecognized_fields: list[str] = []
    timeout_states: list[bool] = []
    timeout_candidates: list[tuple[str, Any, str]] = []
    categorical_timeout_marker = bool(
        rules.timeout_values_declared
        and rules.timeout_field in _TIMEOUT_BOOL_FIELDS
    )
    timeout_marker_fields = list(_TIMEOUT_BOOL_FIELDS)
    if (
        rules.timeout_field
        and not rules.timeout_values_declared
        and rules.timeout_field not in timeout_marker_fields
    ):
        # A custom timeout field without a values list is a boolean marker,
        # and must receive the same strict validation as built-in aliases.
        timeout_marker_fields.append(rules.timeout_field)

    def add(outcome: str, source: str, field_name: str) -> None:
        signal = (outcome, source, field_name)
        if signal not in signals:
            signals.append(signal)

    for field_name in timeout_marker_fields:
        if field_name in record:
            if categorical_timeout_marker and field_name == rules.timeout_field:
                continue
            value = record[field_name]
            timeout_candidates.append((field_name, value, "boolean"))
            parsed = _parse_outcome_bool(value)
            if parsed is True:
                timeout_states.append(True)
                add("timeout", "explicit", field_name)
            elif parsed is False:
                timeout_states.append(False)
            elif parsed is None and _normalize_status(value) in DEFAULT_TIMEOUT_VALUES:
                timeout_states.append(True)
                add("timeout", "inferred", field_name)

    for field_name in _SUCCESS_FIELDS:
        if field_name not in record:
            continue
        value = record[field_name]
        parsed = _parse_outcome_bool(value)
        if parsed is True:
            add("success", "explicit", field_name)
        elif parsed is False:
            add("failure", "explicit", field_name)
        else:
            # These aliases are documented as boolean outcome fields. Keep a
            # malformed value visible when another outcome signal would
            # otherwise let it disappear.
            unrecognized_fields.append(field_name)

    declared_rules = (
        ("success", rules.success_field, rules.success_values),
        ("failure", rules.failure_field, rules.failure_values),
        ("timeout", rules.timeout_field, rules.timeout_values),
    )
    for outcome, field_name, values in declared_rules:
        if not field_name or field_name not in record:
            continue
        value = record[field_name]
        if (
            outcome == "timeout"
            and not (categorical_timeout_marker and field_name == rules.timeout_field)
            and not rules.timeout_values_declared
            and _parse_outcome_bool(value) is True
        ):
            timeout_states.append(True)
            add("timeout", "declared", field_name)
        elif _normalize_status(value) in values:
            add(outcome, "declared", field_name)
        # A declared categorical timeout field describes the values that mean
        # timeout; other values are ordinary non-timeout outcomes. Only the
        # dedicated boolean marker aliases above are strict-validated.

    recognized_outcome_fields = {field_name for _, _, field_name in signals}
    for field_name in _OUTCOME_FIELDS:
        if field_name not in record:
            continue
        value = record[field_name]
        normalized = _normalize_status(record[field_name])
        if normalized in DEFAULT_SUCCESS_VALUES:
            add("success", "inferred", field_name)
        elif normalized in DEFAULT_FAILURE_VALUES:
            add("failure", "inferred", field_name)
        elif normalized in DEFAULT_TIMEOUT_VALUES:
            add("timeout", "inferred", field_name)
        elif field_name not in recognized_outcome_fields and not (
            # A timeout-only categorical declaration explicitly defines the
            # non-timeout values as ordinary values for that field.
            field_name == rules.timeout_field
            and rules.timeout_values_declared
            and field_name != rules.success_field
            and field_name != rules.failure_field
            and isinstance(value, str)
            and bool(normalized)
        ):
            unrecognized_fields.append(field_name)

    invalid_timeout = False
    for _, value, _ in timeout_candidates:
        parsed = _parse_outcome_bool(value)
        normalized = _normalize_status(value)
        if value is None:
            invalid_timeout = True
        elif parsed is not None:
            continue
        elif normalized not in DEFAULT_TIMEOUT_VALUES:
            invalid_timeout = True
    # Presence of a null declared marker is always ambiguous, even though a
    # non-null categorical value outside the timeout set is valid.
    if (
        rules.timeout_field
        and rules.timeout_field in record
        and record[rules.timeout_field] is None
    ):
        invalid_timeout = True
    outcomes = {outcome for outcome, _, _ in signals}
    timeout_conflict = bool(
        False in timeout_states
        and (True in timeout_states or "timeout" in outcomes)
    )
    if (unrecognized_fields or timeout_conflict) and signals:
        # An explicit/declared outcome must not mask a second malformed
        # outcome alias in the same record.
        return "unknown", "conflict", False, False, True, invalid_timeout
    if timeout_conflict:
        return "unknown", "conflict", False, False, True, invalid_timeout
    if len(outcomes) > 1:
        return "unknown", "conflict", False, False, True, invalid_timeout
    if not signals:
        return "unknown", "unknown", False, False, False, invalid_timeout

    outcome = next(iter(outcomes))
    source_order = {"explicit": 0, "declared": 1, "inferred": 2}
    source = min((signal_source for _, signal_source, _ in signals), key=source_order.__getitem__)
    explicit_success = source == "explicit" and outcome in {"success", "failure"}
    inferred_status = source == "inferred"
    return outcome, source, explicit_success, inferred_status, False, invalid_timeout


def _identity_for(raw_id: str | None, source_line: int, record_index: int | None = None) -> str:
    if raw_id:
        return raw_id
    if record_index is not None:
        return "__record__%d" % record_index
    return "__line__%d" % source_line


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
        # Source lines are not unique for compact JSON arrays or nested
        # payloads. Keep a stable ordinal for missing-ID identity grouping;
        # the source line remains the evidence anchor shown to reviewers.
        item["_record_index"] = index
        normalized.append(item)
    if not normalized:
        raise InputError("input contains no usable episode objects")
    return ParsedInput(records=normalized, warnings=warnings, metadata=dict(metadata or {}))


def _extract_json_payload(value: Any, source_line: int = 1) -> tuple[list[Any], dict[str, Any], list[dict[str, Any]]]:
    metadata: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []
    if isinstance(value, list):
        # Preserve non-object entries so ``parse_records`` can emit a bounded
        # warning instead of silently changing the supplied denominator.
        return list(value), metadata, warnings
    if not isinstance(value, Mapping):
        raise InputError("JSON root must be an object or list")
    invalid_metadata_shape = False

    def inspect_metadata_shape(container: Any) -> None:
        nonlocal invalid_metadata_shape
        if not isinstance(container, Mapping):
            return
        for alias in ("metadata", "meta", "run", "conditions"):
            if alias not in container:
                continue
            candidate = container[alias]
            if not isinstance(candidate, Mapping):
                invalid_metadata_shape = True
            elif alias != "conditions":
                inspect_metadata_shape(candidate)

    inspect_metadata_shape(value)
    if invalid_metadata_shape:
        warnings.append({"code": "INVALID_METADATA_SHAPE", "source_line": source_line})
    for key in ("metadata", "meta", "run", "conditions"):
        candidate = value.get(key)
        if isinstance(candidate, Mapping):
            if key == "conditions":
                metadata.setdefault("conditions", {}).update(candidate)
            else:
                metadata[key] = dict(candidate)
    if any(len(values) > 1 for values in _metadata_condition_observations(metadata).values()):
        warnings.append({"code": "METADATA_ALIAS_CONFLICT", "source_line": source_line})
    for key in ("episodes", "records", "results", "items"):
        candidate = value.get(key)
        if isinstance(candidate, list):
            return list(candidate), metadata, warnings
    if any(key in value for key in _EPISODE_ID_FIELDS + _SUCCESS_FIELDS + _OUTCOME_FIELDS + _ELIGIBILITY_FIELDS):
        return [value], metadata, warnings
    raise InputError("JSON object has no episodes/records list")


def _metadata_condition_observations(metadata: Mapping[str, Any]) -> dict[str, set[str]]:
    """Collect canonical values without hiding conflicts behind alias order."""
    values: dict[str, set[str]] = {}
    visited: set[int] = set()

    def collect(container: Any, allow_custom: bool = False) -> None:
        if not isinstance(container, Mapping):
            return
        identity = id(container)
        if identity in visited:
            return
        visited.add(identity)
        for key, value in container.items():
            if key in {"conditions", "metadata", "meta", "run"}:
                collect(value, allow_custom or key == "conditions")
            elif allow_custom or key in DEFAULT_CONDITION_FIELDS:
                values.setdefault(str(key), set()).add(_canonical_json(value))

    collect(metadata)
    return values


def _merge_metadata(base: dict[str, Any], incoming: Mapping[str, Any]) -> bool:
    """Merge metadata and report whether condition values conflict."""
    existing_conditions = _metadata_condition_observations(base)
    incoming_conditions = _metadata_condition_observations(incoming)
    conflict = any(len(values) > 1 for values in (*existing_conditions.values(), *incoming_conditions.values()))
    conflict = conflict or any(
        key in existing_conditions and len(existing_conditions[key].union(values)) > 1
        for key, values in incoming_conditions.items()
    )

    def merge(target: dict[str, Any], source: Mapping[str, Any]) -> None:
        for key, value in source.items():
            if isinstance(target.get(key), Mapping) and isinstance(value, Mapping):
                merge(target[key], value)  # type: ignore[arg-type]
            else:
                target[key] = value

    merge(base, incoming)
    return conflict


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
    records: list[Any] = []
    metadata: dict[str, Any] = {}
    warnings: list[dict[str, Any]] = []
    if path.suffix.lower() == ".json":
        try:
            value, duplicate_keys = _json_loads_with_duplicate_detection(text)
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise InputError("invalid JSON input") from exc
        records, metadata, extracted_warnings = _extract_json_payload(value)
        warnings.extend(extracted_warnings)
        if duplicate_keys:
            warnings.append({"code": "DUPLICATE_JSON_KEY", "source_line": 1})
        # A compact JSON document does not expose reliable per-item line
        # offsets; anchor all records to the document line rather than
        # inventing source locations.
        lines = [1] * len(records)
    else:
        lines: list[int] = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                value, duplicate_keys = _json_loads_with_duplicate_detection(line)
            except (json.JSONDecodeError, ValueError):
                warnings.append({"code": "INVALID_JSON_LINE", "source_line": line_number})
                continue
            if duplicate_keys:
                warnings.append({"code": "DUPLICATE_JSON_KEY", "source_line": line_number})
            if isinstance(value, Mapping) and any(key in value for key in ("episodes", "records", "results", "items")):
                nested, nested_meta, nested_warnings = _extract_json_payload(value, line_number)
                records.extend(nested)
                lines.extend([line_number] * len(nested))
                if _merge_metadata(metadata, nested_meta):
                    warnings.append({"code": "METADATA_CONFLICT", "source_line": line_number})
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
    record_index = record.get("_record_index")
    if not isinstance(record_index, int) or isinstance(record_index, bool) or record_index < 0:
        record_index = None
    present_id, value_id, _ = _lookup(record, _EPISODE_ID_FIELDS)
    fallback_identity = _identity_for(None, source_line, record_index)
    identity, raw_id = _safe_identity(value_id if present_id else None, fallback_identity)
    public_id = redactor.text(raw_id or "episode-%04d" % source_line, 160)
    present_task, value_task, _ = _lookup(record, _TASK_ID_FIELDS)
    task_id = redactor.text(value_task, 160) if present_task and value_task is not None else None
    raw_retry: str | None = None
    present_retry, value_retry, _ = _lookup(record, _RETRY_FIELDS)
    if present_retry and value_retry is not None:
        _, raw_retry = _safe_identity(value_retry, "")
    raw_attempt, value_attempt, _ = _lookup(record, _ATTEMPT_FIELDS)
    attempt = _attempt(value_attempt) if raw_attempt else None
    (
        outcome,
        outcome_source,
        explicit_success,
        inferred_status,
        outcome_conflict,
        invalid_timeout,
    ) = _outcome_for(record, rules)
    field_conflicts: list[str] = ["outcome"] if outcome_conflict else []
    if _alias_conflicts(record, _EPISODE_ID_FIELDS, _optional_text_key):
        field_conflicts.append("identity")
    if _alias_conflicts(record, _TASK_ID_FIELDS, _optional_text_key):
        field_conflicts.append("task")
    if _alias_conflicts(record, _RETRY_FIELDS, _optional_text_key):
        field_conflicts.append("retry")
    if _alias_conflicts(record, _ATTEMPT_FIELDS, _attempt_alias_key):
        field_conflicts.append("attempt")
    if _alias_conflicts(record, _DURATION_FIELDS, _duration_alias_key):
        field_conflicts.append("duration")

    if rules.eligibility_field:
        present_eligible = rules.eligibility_field in record
        value_eligible = record.get(rules.eligibility_field)
        eligibility_fields = tuple(dict.fromkeys((rules.eligibility_field, *_ELIGIBILITY_FIELDS)))
    else:
        eligibility_fields = _ELIGIBILITY_FIELDS
        present_eligible = any(field_name in record for field_name in eligibility_fields)
        value_eligible = next(
            (record[field_name] for field_name in eligibility_fields if field_name in record),
            None,
        )
    eligible = _parse_bool(value_eligible) if present_eligible else None
    eligibility_signals = [
        _parse_bool(record[field_name])
        for field_name in eligibility_fields
        if field_name in record and (not rules.eligibility_field or present_eligible)
    ]
    valid_eligibility = {value for value in eligibility_signals if value is not None}
    invalid_eligibility = present_eligible and (
        value_eligible is not None and eligible is None
        or any(value is None for value in eligibility_signals)
    )
    if len(valid_eligibility) > 1 or (valid_eligibility and any(value is None for value in eligibility_signals)):
        eligible = None
        field_conflicts.append("eligibility")

    human_signals: list[bool | None] = []
    for field_name in _HUMAN_FIELDS:
        if field_name in record:
            human_signals.append(_parse_bool(record[field_name]))
    for field_name in _AUTONOMOUS_FIELDS:
        if field_name in record:
            autonomous = _parse_autonomous(record[field_name])
            human_signals.append(None if autonomous is None else not autonomous)
    for field_name in ("intervention_events", "human_events"):
        events = record.get(field_name)
        if isinstance(events, Sequence) and not isinstance(events, (str, bytes, bytearray)):
            human_signals.append(bool(events))
    autonomy_present = bool(human_signals)
    valid_human = {value for value in human_signals if value is not None}
    invalid_autonomy = bool(human_signals) and any(value is None for value in human_signals)
    if len(valid_human) > 1 or (valid_human and invalid_autonomy):
        human = None
        field_conflicts.append("autonomy")
    else:
        human = next(iter(valid_human)) if valid_human else None
    present_duration, value_duration, _ = _lookup(record, _DURATION_FIELDS)
    duration, invalid_duration = _duration(value_duration) if present_duration else (None, False)
    selected_fields = tuple(
        dict.fromkeys(
            (*rules.condition_fields, *rules.required_condition_fields, *DEFAULT_CONDITION_FIELDS)
        )
    )
    container, condition_conflicts = _condition_container(record, metadata, selected_fields)
    if condition_conflicts:
        field_conflicts.append("condition")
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
        _invalid_eligibility=invalid_eligibility,
        _invalid_autonomy=invalid_autonomy,
        _invalid_timeout=invalid_timeout,
        _field_conflicts=tuple(dict.fromkeys(field_conflicts)),
    )


def _collapse_episodes(episodes: Sequence[Episode]) -> tuple[list[Episode], list[list[Episode]], list[dict[str, Any]]]:
    """Collapse explicit duplicate IDs and retry chains deterministically."""
    known = {episode._raw_episode_id for episode in episodes if episode._raw_episode_id}
    all_parent_links: dict[str, set[str]] = {}
    parent_links: dict[str, set[str]] = {}
    for episode in episodes:
        child = episode._raw_episode_id
        parent = episode._raw_retry_of
        if child and parent:
            all_parent_links.setdefault(child, set()).add(parent)
            if parent in known:
                parent_links.setdefault(child, set()).add(parent)

    # Union linked IDs rather than following a single predecessor. This keeps
    # retry grouping independent of record order and handles branches/cycles.
    union_parent = {identity: identity for identity in known}

    def find(identity: str) -> str:
        root = identity
        while union_parent[root] != root:
            root = union_parent[root]
        while union_parent[identity] != identity:
            next_identity = union_parent[identity]
            union_parent[identity] = root
            identity = next_identity
        return root

    def union(left: str, right: str) -> None:
        left_root, right_root = find(left), find(right)
        if left_root == right_root:
            return
        # Lexicographic canonicalization makes the component key stable.
        if left_root < right_root:
            union_parent[right_root] = left_root
        else:
            union_parent[left_root] = right_root

    for child, parents in parent_links.items():
        for parent in sorted(parents):
            union(child, parent)

    # Detect directed retry cycles separately from component collapse. A cycle
    # is never treated as a valid retry history, even though its members share
    # one provisional component for denominator accounting.
    cycle_id_sets: list[frozenset[str]] = []
    visit_state: dict[str, int] = {}
    visit_stack: list[str] = []

    def visit(identity: str) -> None:
        state = visit_state.get(identity, 0)
        if state == 1:
            try:
                start = visit_stack.index(identity)
            except ValueError:
                start = 0
            cycle = frozenset(visit_stack[start:])
            if cycle and cycle not in cycle_id_sets:
                cycle_id_sets.append(cycle)
            return
        if state == 2:
            return
        visit_state[identity] = 1
        visit_stack.append(identity)
        for parent in sorted(parent_links.get(identity, ())):
            visit(parent)
        visit_stack.pop()
        visit_state[identity] = 2

    for identity in sorted(parent_links):
        visit(identity)

    groups: dict[tuple[str, str], list[Episode]] = {}
    for episode in episodes:
        if episode._raw_episode_id:
            key = ("id", find(episode._raw_episode_id))
        else:
            key = ("line", episode._identity)
        groups.setdefault(key, []).append(episode)
    selected: list[Episode] = []
    duplicate_groups: list[list[Episode]] = []
    warnings: list[dict[str, Any]] = []
    for members in groups.values():
        ordered = sorted(members, key=lambda item: (item.attempt is not None, item.attempt or -1, item.source_line))
        winner = ordered[-1]
        selected.append(winner)
        if len(members) > 1:
            duplicate_groups.append(ordered)
            outcomes = {member.outcome for member in members}
            if len(outcomes) > 1:
                warnings.append({"code": "DUPLICATE_EPISODE_CONFLICT", "episodes": ordered})
            eligibilities = {member.eligible for member in members}
            if len(eligibilities) > 1:
                warnings.append({"code": "DUPLICATE_ELIGIBILITY_CONFLICT", "episodes": ordered})
            condition_snapshots = {
                _canonical_json(member.condition_values)
                for member in members
            }
            if len(condition_snapshots) > 1:
                warnings.append({"code": "DUPLICATE_CONDITION_CONFLICT", "episodes": ordered})
    id_to_episodes: dict[str, list[Episode]] = {}
    for episode in episodes:
        if episode._raw_episode_id:
            id_to_episodes.setdefault(episode._raw_episode_id, []).append(episode)
    for child, parents in sorted(all_parent_links.items()):
        if len(parents) > 1:
            members = sorted(id_to_episodes.get(child, []), key=lambda item: item.source_line)
            if members:
                warnings.append({"code": "DUPLICATE_RETRY_LINK_CONFLICT", "episodes": members})
    for cycle_ids in cycle_id_sets:
        cycle_members = [
            episode
            for identity in sorted(cycle_ids)
            for episode in id_to_episodes.get(identity, [])
        ]
        cycle_members.sort(key=lambda item: item.source_line)
        if cycle_members:
            warnings.append({"code": "RETRY_CYCLE", "episodes": cycle_members})
    selected.sort(key=lambda item: item.source_line)
    return selected, duplicate_groups, warnings


def _evidence(item: Episode | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(item, Episode):
        return {"episode_id": item.episode_id, "source_line": item.source_line}
    evidence: dict[str, Any] = {}
    if isinstance(item.get("episode_id"), str):
        evidence["episode_id"] = item["episode_id"][:160]
    if isinstance(item.get("source_line"), int):
        evidence["source_line"] = item["source_line"]
    return evidence


def _finding(
    number: int,
    code: str,
    severity: str,
    classification: str,
    message: str,
    episodes: Sequence[Episode | Mapping[str, Any]] = (),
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
        "evidence": [_evidence(episode) for episode in episodes if _evidence(episode)],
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
    rules = _parse_rules(spec if spec is not None else {}, timeout_policy)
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

    def add(
        code: str,
        severity: str,
        classification: str,
        message: str,
        evidence: Sequence[Episode | Mapping[str, Any]] = (),
    ) -> None:
        findings.append(_finding(len(findings) + 1, code, severity, classification, message, evidence, redactor))

    # Carry parser/collapse warnings into bounded findings.
    parser_warnings: list[dict[str, Any]] = []
    parser_blocking = False
    for warning in parsed.warnings:
        code = str(warning.get("code", "PARSER_WARNING"))
        line = warning.get("source_line")
        suffix = " at source line %s" % line if isinstance(line, int) else ""
        safe_warning: dict[str, Any] = {"code": redactor.text(code, 80)}
        if isinstance(line, int) and line >= 1:
            safe_warning["source_line"] = line
        parser_warnings.append(safe_warning)
        evidence = (
            [{"episode_id": "parser-line-%04d" % line, "source_line": line}]
            if isinstance(line, int) and line >= 1
            else []
        )
        blocking_parser_warning = code in {
            "METADATA_CONFLICT",
            "METADATA_ALIAS_CONFLICT",
            "DUPLICATE_JSON_KEY",
        }
        parser_blocking = parser_blocking or blocking_parser_warning
        add(
            code,
            "blocking" if blocking_parser_warning else "warning",
            "observed" if code in {"METADATA_CONFLICT", "METADATA_ALIAS_CONFLICT"} else "unknown",
            "Conflicting run metadata aliases block a single frozen-condition interpretation."
            if code == "METADATA_ALIAS_CONFLICT"
            else "Conflicting run metadata blocks a single frozen-condition interpretation."
            if code == "METADATA_CONFLICT"
            else "Input warning%s; affected records were not silently repaired." % suffix,
            evidence,
        )
        unknowns.append(code)
    for warning in duplicate_warnings:
        members = warning.get("episodes", [])
        code = str(warning.get("code", "DUPLICATE_EPISODE_CONFLICT"))
        if code == "RETRY_CYCLE":
            message = "Retry links contain a directed cycle; no valid retry order can be established."
        elif code == "DUPLICATE_RETRY_LINK_CONFLICT":
            message = "A logical episode points to multiple retry parents; retry lineage is ambiguous."
        elif code == "DUPLICATE_ELIGIBILITY_CONFLICT":
            message = "Repeated logical episode records disagree on eligibility; denominator membership is ambiguous."
        elif code == "DUPLICATE_CONDITION_CONFLICT":
            message = "Repeated logical episode records disagree on frozen-condition metadata."
        else:
            message = "Repeated logical episode records have conflicting outcomes; provisional metrics use the latest/highest attempt."
        add(
            code,
            "blocking",
            "observed",
            message,
            members,
        )
        if code in {
            "DUPLICATE_EPISODE_CONFLICT",
            "DUPLICATE_RETRY_LINK_CONFLICT",
            "DUPLICATE_ELIGIBILITY_CONFLICT",
            "DUPLICATE_CONDITION_CONFLICT",
            "RETRY_CYCLE",
        }:
            unknowns.append(code)

    field_conflicts = [episode for episode in episodes if episode._field_conflicts]
    if field_conflicts:
        conflict_groups = sorted(
            {group for episode in field_conflicts for group in episode._field_conflicts}
        )
        add(
            "FIELD_CONFLICT",
            "blocking",
            "observed",
            "A record contains contradictory %s fields; affected claims are withheld."
            % ", ".join(conflict_groups),
            field_conflicts,
        )
        unknowns.append("FIELD_CONFLICT")

    invalid_timeout = [episode for episode in episodes if episode._invalid_timeout]
    if invalid_timeout:
        add(
            "INVALID_TIMEOUT_MARKER",
            "blocking",
            "unknown",
            "One or more timeout markers contain an unrecognized value; timeout treatment is ambiguous.",
            invalid_timeout,
        )
        unknowns.append("INVALID_TIMEOUT_MARKER")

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
    eligibility_declared = bool(rules.eligibility_field)
    eligible_selected: list[Episode] = []
    excluded_ineligible = 0
    missing_eligibility: list[Episode] = []
    invalid_eligibility: list[Episode] = []
    for episode in selected:
        if episode.eligible is False:
            excluded_ineligible += 1
        elif episode.eligible is True:
            eligible_selected.append(episode)
        elif episode._invalid_eligibility:
            invalid_eligibility.append(episode)
        elif not any_eligibility and not eligibility_declared:
            eligible_selected.append(episode)
        else:
            missing_eligibility.append(episode)
    if invalid_eligibility:
        add("INVALID_ELIGIBILITY", "blocking", "unknown", "Some eligibility values are not recognizable booleans and were excluded from the denominator.", invalid_eligibility)
        unknowns.append("INVALID_ELIGIBILITY")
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
    inferred_count = sum(
        episode._had_inferred_status and episode.outcome != "timeout"
        for episode in effective
    )
    declared_count = sum(episode.outcome_source == "declared" for episode in effective)
    # A failure/timeout-only spec is sufficient only when every observed
    # outcome is covered by that declared mapping. A nonmatching status must
    # remain inferred rather than being silently promoted to a formal success.
    declared_complete = bool(
        declared_count
        and not unknown_outcomes
        and not inferred_count
    )
    # A spec is a declaration only when it actually accounts for the observed
    # categorical outcomes. Explicit booleans remain explicit even if a spec
    # was supplied alongside them.
    declared = bool(
        declared_complete
        or (
            rules.declared_success
            and not unknown_outcomes
            and not inferred_count
            and not explicit_count
        )
    )
    mixed_with_inferred = bool(inferred_count and (explicit_count or declared_count))
    mixed_definition = bool(
        (explicit_count and declared_count)
        or mixed_with_inferred
    )
    if unknown_outcomes:
        add("UNKNOWN_OUTCOME", "warning", "unknown", "Some denominator records do not expose a recognized success, failure, or timeout outcome.", unknown_outcomes)
        unknowns.append("UNKNOWN_OUTCOME")
    if not effective:
        add("EMPTY_ELIGIBLE_SET", "blocking", "unknown", "No logical episodes remain in the audited denominator.", selected)
        unknowns.append("EMPTY_ELIGIBLE_SET")
    elif not explicit_count and not inferred_count and not declared:
        add("MISSING_SUCCESS_DEFINITION", "blocking", "unknown", "No explicit or recognized success definition is available for the audited records.", effective)
        unknowns.append("MISSING_SUCCESS_DEFINITION")
    elif mixed_with_inferred and explicit_count:
        add("MIXED_SUCCESS_DEFINITION", "warning", "unknown", "Some outcomes use explicit booleans or declared values while others use inferred status words; declare every outcome value before publishing a rate.", effective)
        unknowns.append("MIXED_SUCCESS_DEFINITION")
    elif inferred_count:
        add("INFERRED_SUCCESS_DEFINITION", "warning", "inferred", "One or more outcome words were mapped using conventional status values; declare every outcome value for a defensible benchmark claim.", effective)
        unknowns.append("INFERRED_SUCCESS_DEFINITION")

    # Keep the observed denominator and counts even when rates are withheld by
    # the fail-closed `require` policy. A null rate is more informative than a
    # fabricated zero-sized sample.
    metric_denominator = effective
    success = [episode for episode in metric_denominator if episode.outcome == "success"]
    failures = [episode for episode in metric_denominator if episode.outcome == "failure" or (episode.outcome == "timeout" and rules.timeout_policy == "failure")]
    # Keep timeout counts observable even when the selected policy excludes
    # them from the effective rate denominator.
    timeouts = [episode for episode in eligible_selected if episode.outcome == "timeout"]
    unknown_metric = [episode for episode in metric_denominator if episode.outcome == "unknown"]
    autonomous_success = [episode for episode in success if episode.human_intervention is False]
    assisted_success = [episode for episode in success if episode.human_intervention is True]
    autonomy_unknown_success = [episode for episode in success if episode.human_intervention is None]
    if autonomy_unknown_success:
        add("MISSING_AUTONOMY_EVIDENCE", "warning", "unknown", "Successful records lack a reliable human-intervention or autonomy field; autonomous rate is withheld.", autonomy_unknown_success)
        unknowns.append("MISSING_AUTONOMY_EVIDENCE")
    invalid_autonomy = [episode for episode in success if episode._invalid_autonomy]
    if invalid_autonomy:
        add("INVALID_AUTONOMY_EVIDENCE", "warning", "unknown", "Some intervention values are not recognizable booleans and cannot support an autonomy claim.", invalid_autonomy)
        unknowns.append("INVALID_AUTONOMY_EVIDENCE")

    denominator = len(metric_denominator)
    rates_known = (
        bool(denominator)
        and not (timeout_episodes and rules.timeout_policy == "require")
        and not unknown_metric
        and not invalid_timeout
        and not field_conflicts
        and not parser_blocking
        # Explicit + declared values are independently unambiguous. Inferred
        # values become rate-unsafe when mixed with either formal source.
        and not (inferred_count and (explicit_count or declared_count))
    )
    if not (explicit_count or inferred_count or declared):
        rates_known = False

    latency_pool = (
        eligible_selected
        if rules.timeout_policy == "censored" and timeout_episodes
        else metric_denominator
    )
    durations = [episode.duration_ms for episode in latency_pool if episode.duration_ms is not None]
    invalid_durations = [episode for episode in selected if episode._invalid_duration]
    if invalid_durations:
        add("INVALID_DURATION", "warning", "observed", "One or more duration values were non-finite, negative, or non-numeric and were omitted from latency metrics.", invalid_durations)
        unknowns.append("INVALID_DURATION")
    missing_duration = [episode for episode in latency_pool if episode.duration_ms is None]
    if missing_duration:
        add("MISSING_DURATION", "warning", "unknown", "Some records lack a usable duration; latency percentiles cover only the observed duration subset.", missing_duration)
        unknowns.append("MISSING_DURATION")
    latency_known = (
        bool(durations)
        and not (timeout_episodes and rules.timeout_policy == "require")
        and not field_conflicts
        and not parser_blocking
    )

    # Conditions are compared only over the logical, eligible records.
    condition_fields = rules.condition_fields or tuple(
        field_name
        for field_name in DEFAULT_CONDITION_FIELDS
        if any(field_name in episode.condition_values for episode in eligible_selected)
    )
    condition_fingerprints: dict[str, list[Episode]] = {}
    condition_missing: list[Episode] = []
    condition_missing_required: list[Episode] = []

    def condition_value_present(value: Any) -> bool:
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
        if isinstance(value, (list, tuple, set, dict)) and not value:
            return False
        if isinstance(value, float) and not math.isfinite(value):
            return False
        return True

    for episode in eligible_selected:
        missing_names = [
            name
            for name in condition_fields
            if name not in episode.condition_values or not condition_value_present(episode.condition_values[name])
        ]
        values = {
            name: episode.condition_values[name]
            for name in condition_fields
            if name in episode.condition_values and condition_value_present(episode.condition_values[name])
        }
        if missing_names:
            condition_missing.append(episode)
        if any(name in rules.required_condition_fields for name in missing_names):
            condition_missing_required.append(episode)
        if condition_fields and not missing_names:
            condition_fingerprints.setdefault(_fingerprint(values), []).append(episode)
    if condition_missing_required:
        add("INCOMPLETE_CONDITIONS", "blocking", "unknown", "Required frozen-condition fields are missing from some eligible episodes.", condition_missing)
        unknowns.append("INCOMPLETE_CONDITIONS")
    elif condition_missing:
        absent = condition_missing
        add("INCOMPLETE_CONDITIONS", "warning", "unknown", "One or more selected frozen-condition fields are missing from eligible episodes.", absent)
        unknowns.append("INCOMPLETE_CONDITIONS")
    if len(condition_fingerprints) > 1:
        drift = [episode for members in condition_fingerprints.values() for episode in members]
        add("CONDITION_DRIFT", "blocking", "observed", "Selected run-condition fields differ across eligible episodes; the benchmark is not frozen.", drift)
        unknowns.append("CONDITION_DRIFT")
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
        "success_definition": (
            "mixed"
            if mixed_definition
            else ("declared" if declared else ("explicit" if explicit_count else ("inferred" if inferred_count else "missing")))
        ),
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
        "latency_p50_ms": (_nearest_rank(durations, 50) if latency_known else None),
        "latency_p95_ms": (_nearest_rank(durations, 95) if latency_known else None),
        "latency_sample_count": len(durations),
        "latency_missing_count": len(missing_duration),
        "effective_timeout_count": len([episode for episode in metric_denominator if episode.outcome == "timeout"]),
        "latency_includes_timeouts": any(episode.outcome == "timeout" for episode in latency_pool),
        "latency_includes_censored": rules.timeout_policy == "censored" and bool(timeout_episodes),
    }
    report = {
        "schema_version": "1",
        "status": _status_for_report(findings, unknowns),
        "source": {
            "name": redactor.text(parsed.source_path.name if parsed.source_path else "in-memory", 160),
            "sha256": parsed.source_sha256,
            "format": "json" if parsed.source_path and parsed.source_path.suffix.lower() == ".json" else "jsonl",
        },
        "parser_warnings": parser_warnings,
        "summary": summary,
        "metrics": metrics,
        "findings": findings,
        "unknowns": list(dict.fromkeys(unknowns)),
        "condition_audit": {
            "fields": [redactor.text(field_name, 128) for field_name in condition_fields],
            "fingerprint_count": len(condition_fingerprints),
            "fingerprints": sorted(condition_fingerprints),
            "required_fields": [redactor.text(field_name, 128) for field_name in rules.required_condition_fields],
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
    text = str(value if value is not None else "UNKNOWN")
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
    if output_dir.is_symlink():
        raise OutputConflictError("output directory must not be a symlink")
    return output_dir


def _regular_artifact_exists(target: Path) -> bool:
    """Return whether target is a regular file; reject nodes we must not move."""
    try:
        mode = target.lstat().st_mode
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise OutputConflictError("cannot inspect output artifact") from exc
    if stat.S_ISLNK(mode):
        raise OutputConflictError("output artifacts must not be symlinks")
    if not stat.S_ISREG(mode):
        raise OutputConflictError("output artifacts must be regular files")
    return True


def _error_label(error: BaseException) -> str:
    """Describe an I/O error without copying paths or payload text to stderr."""
    errno = getattr(error, "errno", None)
    return "%s%s" % (
        type(error).__name__,
        "/errno=%s" % errno if isinstance(errno, int) else "",
    )


def _restore_artifact(
    name: str,
    target: Path,
    backup: Path | None,
) -> tuple[list[str], bool]:
    """Restore one target and return (safe diagnostics, used_copy_fallback)."""
    errors: list[str] = []
    try:
        mode = target.lstat().st_mode
    except FileNotFoundError:
        mode = None
    except OSError as exc:
        return ["%s: cannot inspect target (%s)" % (name, _error_label(exc))], False

    if mode is not None and not stat.S_ISREG(mode):
        # Never remove or replace a node that may have been created by a user
        # while the transaction was in flight.
        return ["%s: target became non-regular; left untouched" % name], False

    if backup is not None:
        try:
            backup_mode = backup.lstat().st_mode
        except FileNotFoundError:
            return ["%s: rollback backup is missing" % name], False
        except OSError as exc:
            return ["%s: cannot inspect rollback backup (%s)" % (name, _error_label(exc))], False
        if not stat.S_ISREG(backup_mode):
            return ["%s: rollback backup is not a regular file" % name], False
        try:
            os.replace(backup, target)
            return errors, False
        except OSError as exc:
            errors.append("%s: restore replace failed (%s)" % (name, _error_label(exc)))

        # os.replace() should be atomic, but a mocked or unusual filesystem
        # can fail after touching the target. Re-check both paths before the
        # copy fallback so a symlink or special node is never followed.
        try:
            current_mode = target.lstat().st_mode
        except FileNotFoundError:
            current_mode = None
        except OSError as exc:
            errors.append("%s: cannot inspect target for copy fallback (%s)" % (name, _error_label(exc)))
            return errors, False
        if current_mode is not None and not stat.S_ISREG(current_mode):
            errors.append("%s: copy fallback refused non-regular target" % name)
            return errors, False
        try:
            backup_mode = backup.lstat().st_mode
        except (FileNotFoundError, OSError) as exc:
            errors.append("%s: copy fallback backup unavailable (%s)" % (name, _error_label(exc)))
            return errors, False
        if not stat.S_ISREG(backup_mode):
            errors.append("%s: copy fallback refused non-regular backup" % name)
            return errors, False
        try:
            shutil.copy2(backup, target)
            _regular_artifact_exists(target)
            return errors, True
        except (OSError, OutputConflictError) as exc:
            errors.append("%s: copy fallback failed (%s)" % (name, _error_label(exc)))
            return errors, False

    if mode is not None:
        try:
            target.unlink()
        except OSError as exc:
            errors.append("%s: remove newly-created artifact failed (%s)" % (name, _error_label(exc)))
    return errors, False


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
        except (OSError, RuntimeError, ValueError) as exc:
            raise OutputConflictError("cannot safely resolve input/output paths") from exc
    names = ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")
    if output_dir.exists():
        conflicts = [name for name in names if (output_dir / name).exists() or (output_dir / name).is_symlink()]
        if conflicts and not force:
            raise OutputConflictError("output artifacts already exist; use --force")
        for name in conflicts:
            _regular_artifact_exists(output_dir / name)
    try:
        parent = output_dir.parent.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise OutputConflictError("cannot safely resolve output parent") from exc
    temp_path: Path | None = None
    output_created = not output_dir.exists()
    try:
        parent.mkdir(parents=True, exist_ok=True)
        temp_path = Path(tempfile.mkdtemp(prefix=".agent-eval-integrity-", dir=str(parent)))
        (temp_path / "evaluation-integrity.json").write_text(_json_dump(report), encoding="utf-8")
        (temp_path / "evaluation-integrity.md").write_text(render_markdown(report), encoding="utf-8")
        redaction = report.get("redaction", {})
        (temp_path / "redaction-report.json").write_text(_json_dump(redaction), encoding="utf-8")
        output_dir.mkdir(parents=True, exist_ok=True)
        backups: dict[str, Path] = {}
        installed: list[str] = []
        try:
            for name in names:
                target = output_dir / name
                if _regular_artifact_exists(target):
                    backup = temp_path / (name + ".previous")
                    # Copy the old regular file instead of moving it. Moving a
                    # directory, FIFO, or other special node into temp_path
                    # would make cleanup capable of deleting user data.
                    shutil.copy2(target, backup)
                    backups[name] = backup
                # Mark the target before replace so a filesystem failure that
                # occurs after touching the destination is also rolled back.
                installed.append(name)
                os.replace(temp_path / name, target)
            for backup in backups.values():
                try:
                    backup.unlink()
                except OSError:
                    pass
        except BaseException as exc:
            # Restore every artifact touched in this transaction before
            # surfacing the output error. This prevents mixed old/new reports.
            rollback_errors: list[str] = []
            rollback_fallbacks: list[str] = []
            for name in reversed(installed):
                target = output_dir / name
                backup = backups.get(name)
                errors, used_fallback = _restore_artifact(name, target, backup)
                rollback_errors.extend(errors)
                if used_fallback:
                    rollback_fallbacks.append(name)
            if output_created:
                try:
                    output_dir.rmdir()
                except OSError:
                    pass
            if isinstance(exc, KeyboardInterrupt):
                raise
            message = "cannot atomically write report artifacts"
            if rollback_fallbacks:
                message += "; rollback fallback used for %s" % ", ".join(rollback_fallbacks)
            if rollback_errors:
                message += "; rollback errors: %s" % "; ".join(rollback_errors)
            raise OutputConflictError(message) from exc
    except OSError as exc:
        raise OutputConflictError("cannot write report artifacts") from exc
    finally:
        if temp_path is not None:
            shutil.rmtree(temp_path, ignore_errors=True)


def _load_spec(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise InputError("spec must be a regular local JSON file")
    try:
        value, duplicate_keys = _json_loads_with_duplicate_detection(
            path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise InputError("invalid JSON spec") from exc
    if duplicate_keys:
        raise InputError("spec contains duplicate JSON keys")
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
    except (InputError, OSError, RecursionError) as exc:
        print("input error: %s" % exc, file=sys.stderr)
        return EXIT_INPUT
    except KeyboardInterrupt:
        return EXIT_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
