"""Normalize untrusted agent-run traces through format adapters."""

from __future__ import annotations

from pathlib import Path

try:
    from adapters import AdapterResult, adapter_registry
    from adapters.common import REPLACEMENTS, canonical_event, canonical_warning, redact_text, source_metadata
except ModuleNotFoundError:
    from .adapters import AdapterResult, adapter_registry
    from .adapters.common import REPLACEMENTS, canonical_event, canonical_warning, redact_text, source_metadata

SUPPORTED_FORMATS = ("codex", "claude-code", "cursor", "otel-json", "generic-jsonl", "markdown")
_ALIASES = {
    "codex-jsonl": "codex", "codex": "codex", "claude-code": "claude-code",
    "cursor": "cursor", "otel-json": "otel-json", "generic": "generic-jsonl",
    "generic-jsonl": "generic-jsonl", "generic-markdown": "markdown", "markdown": "markdown",
}


def _read(path: Path) -> bytes:
    raw = Path(path).read_bytes()
    if not raw.strip():
        raise ValueError("empty trace input")
    return raw


def detect_format(path: Path) -> str:
    """Detect a legacy format name for compatibility with existing callers."""
    path = Path(path)
    raw = _read(path)
    candidates = [adapter for adapter in adapter_registry() if adapter.can_parse(path, raw)]
    if path.suffix.lower() in {".md", ".markdown"} and any(a.name == "markdown" for a in candidates):
        return "generic-markdown"
    for preferred in ("otel-json", "cursor", "claude-code"):
        if any(a.name == preferred for a in candidates):
            return preferred
    if any(a.name == "codex" for a in candidates):
        return "codex-jsonl"
    if any(a.name == "generic-jsonl" for a in candidates):
        return "generic-jsonl"
    raise ValueError(
        "Unsupported or ambiguous trace format; supported formats: %s (legacy aliases: codex-jsonl, generic-markdown)"
        % ", ".join(SUPPORTED_FORMATS)
    )


def _select_adapter(path: Path, raw: bytes, format_name: str):
    adapters = {adapter.name: adapter for adapter in adapter_registry()}
    if format_name == "auto":
        detected = detect_format(path)
        name = _ALIASES[detected]
    else:
        detected = None
        name = _ALIASES.get(format_name)
        if name is None:
            raise ValueError("unsupported format %s; supported formats: %s" % (format_name, ", ".join(SUPPORTED_FORMATS)))
    adapter = adapters.get(name)
    if adapter is None or not adapter.can_parse(path, raw):
        raise ValueError("input does not match requested format %s" % format_name)
    if format_name == "auto":
        source_format = detected
    elif name == "markdown":
        source_format = "generic-markdown"
    elif name == "codex":
        source_format = "codex-jsonl"
    else:
        source_format = name
    return adapter, source_format


def normalize_trace(path: Path, format_name: str = "auto") -> dict[str, object]:
    """Return a redacted schema-v2 trace while preserving v1 event semantics."""
    path = Path(path)
    raw = _read(path)
    adapter, source_format = _select_adapter(path, raw, format_name)
    result = adapter.parse(path, raw)
    if not isinstance(result, AdapterResult):
        raise TypeError("adapter returned an invalid result")
    platform = "generic" if adapter.name == "generic-jsonl" else ("markdown" if adapter.name == "markdown" else adapter.name)
    events = [
        canonical_event(event, sequence=index, source_line=int(event.get("source_line", index)), platform=platform)
        for index, event in enumerate(result.events, 1)
    ]
    warnings = [canonical_warning(warning) for warning in result.warnings]
    counts = {category: 0 for category in REPLACEMENTS}
    for item in [*events, *warnings]:
        for category in item.get("redactions", []):
            if category in counts:
                counts[category] += 1
    return {
        "schema_version": "2",
        "source": source_metadata(path, raw, format_name=source_format, platform=platform, adapter_version=adapter.version),
        "warnings": warnings,
        "redaction_counts": counts,
        "events": events,
    }


__all__ = ["normalize_trace", "detect_format", "redact_text"]
