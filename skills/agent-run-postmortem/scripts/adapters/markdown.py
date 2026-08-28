"""Adapter for simple line-oriented Markdown traces."""

from __future__ import annotations

import re
from pathlib import Path

from .base import AdapterResult


_TIMESTAMP = re.compile(r"^\s*(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))\s*[-|:]\s*(.*)$")
_TYPE = re.compile(r"([A-Za-z_]+)\s*:\s*(.*)$")


class Adapter:
    name = "markdown"
    version = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        return path.suffix.lower() in {".md", ".markdown"} and bool(raw.strip())

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        events: list[dict[str, object]] = []
        for source_line, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            if not line.strip():
                continue
            timestamp = None
            text = line
            match = _TIMESTAMP.match(line)
            if match:
                timestamp, text = match.groups()
            event_type = "unknown"
            type_match = _TYPE.match(text)
            if type_match:
                event_type, text = type_match.groups()
            events.append({
                "source_line": source_line,
                "timestamp": timestamp,
                "event_type": event_type,
                "result_summary": text,
                "human_intervention": event_type in {"human", "human_intervention"},
            })
        if not events:
            raise ValueError("Markdown input contains no usable records")
        return AdapterResult(events=events, warnings=[])

