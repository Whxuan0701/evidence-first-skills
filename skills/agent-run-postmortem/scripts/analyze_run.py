"""Deterministic, evidence-bounded analysis of normalized agent-run events."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path

try:
    from normalize_trace import normalize_trace
except ModuleNotFoundError:  # Support import-by-path in the standalone test suite.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from normalize_trace import normalize_trace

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


def _yaml_scalar(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    return str(value)


def _regression_yaml(cases: object) -> str:
    if not isinstance(cases, list) or not cases:
        return "[]\n"
    lines = []
    for case in cases:
        if not isinstance(case, dict):
            continue
        lines.append("-")
        for key in sorted(case):
            value = case[key]
            if isinstance(value, list):
                lines.append("  %s:" % key)
                for item in value:
                    lines.append("    - %s" % _yaml_scalar(item))
            else:
                lines.append("  %s: %s" % (key, _yaml_scalar(value)))
    return "\n".join(lines) + "\n" if lines else "[]\n"


def _postmortem(trace: dict[str, object], analysis: dict[str, object]) -> str:
    source = trace.get("source", {}) if isinstance(trace, dict) else {}
    source_path = source.get("path", "") if isinstance(source, dict) else ""
    source_sha = source.get("sha256", "") if isinstance(source, dict) else ""
    format_name = source.get("format", "unknown") if isinstance(source, dict) else "unknown"
    summary = analysis.get("summary", {})
    mode = summary.get("completion_mode", "unknown") if isinstance(summary, dict) else "unknown"
    status = summary.get("completion_status", "unknown") if isinstance(summary, dict) else "unknown"
    events = trace.get("events", []) if isinstance(trace, dict) else []
    warnings = trace.get("warnings", []) if isinstance(trace, dict) else []
    signals = analysis.get("signals", []) if isinstance(analysis, dict) else []
    unknowns = analysis.get("unknowns", []) if isinstance(analysis, dict) else []

    lines = [
        "# Agent Run Postmortem",
        "",
        "## Scope",
        "",
        "- Input format: `%s`" % format_name,
        "- Source path (redacted): `%s`" % source_path,
        "- This report analyzes a completed or partially captured run; it is not live monitoring.",
        "",
        "## Outcome",
        "",
        "- Completion mode: `%s`" % mode,
        "- Completion status: `%s`" % status,
        "",
        "## Evidence Timeline",
        "",
    ]
    if isinstance(events, list) and events:
        for event in events:
            if not isinstance(event, dict):
                continue
            event_id = _event_id(event)
            source_line = event.get("source_line", "unknown")
            event_type = _text(event, "event_type") or "unknown"
            result = _text(event, "result_summary")
            detail = (": " + result) if result else ""
            lines.append("- `%s` (source line %s) `%s`%s" % (event_id, source_line, event_type, detail))
    else:
        lines.append("- No usable events were available.")
    lines.extend(["", "## Observed Signals", ""])
    if isinstance(signals, list) and signals:
        for signal in signals:
            if not isinstance(signal, dict):
                continue
            evidence = ", ".join("`%s`" % item for item in signal.get("evidence_event_ids", []) if isinstance(item, str))
            lines.append("- `%s` [%s, %s] %s (evidence: %s)" % (
                signal.get("category", "unknown"), signal.get("classification", "unknown"),
                signal.get("severity", "unknown"), signal.get("summary", ""), evidence or "none"))
    else:
        lines.append("- None detected by deterministic rules.")
    lines.extend([
        "",
        "## Interpretations To Review",
        "",
        "Deterministic signals are contributing evidence for human review, not proven single root causes.",
        "Do not infer causality beyond the cited event identifiers and source lines.",
        "",
        "## Unknowns",
        "",
    ])
    if isinstance(unknowns, list) and unknowns:
        for unknown in unknowns:
            lines.append("- %s" % unknown)
    else:
        lines.append("- None recorded by the parser or analyzer.")
    lines.extend([
        "",
        "## Corrective Actions",
        "",
        "- Review each observed or inferred signal against the source anchors.",
        "- Add a regression case only after confirming the failure mechanism and expected verification.",
        "",
        "## Source Integrity",
        "",
        "- SHA-256: `%s`" % source_sha,
        "- Parser warnings: %s" % (json.dumps(warnings, ensure_ascii=False, sort_keys=True) if warnings else "none"),
        "- Only the redacted source path is retained; raw trace content is not copied into this report.",
        "",
    ])
    return "\n".join(lines)


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=str(path.parent),
                prefix=".%s." % path.name, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_artifacts(trace: dict[str, object], analysis: dict[str, object], output_dir: Path, force: bool = False) -> None:
    output_dir = Path(output_dir)
    targets = {
        "postmortem.md": _postmortem(trace, analysis),
        "timeline.json": json.dumps(trace, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        "regression-cases.yaml": _regression_yaml(analysis.get("regression_cases", [])),
        "redaction-report.json": json.dumps({
            "schema_version": trace.get("schema_version"),
            "source": trace.get("source"),
            "redaction_counts": trace.get("redaction_counts", {}),
            "warnings": trace.get("warnings", []),
        }, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = [output_dir / name for name in targets]
    existing = [path for path in paths if path.exists()]
    if existing and not force:
        raise FileExistsError("output files already exist; pass --force to replace them")
    for path, content in targets.items():
        _write_atomic(output_dir / path, content)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="local offline agent trace export")
    parser.add_argument("--output-dir", required=True, type=Path, help="directory for generated artifacts")
    parser.add_argument("--force", action="store_true", help="replace existing artifact files")
    parser.add_argument(
        "--format", default="auto",
        choices=("auto", "codex", "claude-code", "cursor", "otel-json", "generic-jsonl", "markdown"),
        help="input adapter (default: auto)",
    )
    args = parser.parse_args(argv)
    try:
        if not args.input.is_file():
            raise ValueError("input trace does not exist or is not a file")
        if args.output_dir.exists() and not args.output_dir.is_dir():
            raise ValueError("output directory is not a directory")
        trace = normalize_trace(args.input, args.format)
        analysis = analyze_events(trace)
        write_artifacts(trace, analysis, args.output_dir, args.force)
    except FileExistsError as error:
        print("ERROR: %s" % error, file=sys.stderr)
        return 3
    except (OSError, ValueError, TypeError) as error:
        print("ERROR: %s" % error, file=sys.stderr)
        return 2
    print("Wrote postmortem artifacts to %s" % args.output_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
