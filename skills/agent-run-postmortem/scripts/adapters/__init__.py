"""Deterministic adapter registry.

Platform-specific implementations are intentionally registered by later
tasks.  Task 1 exposes stable names and versions so the canonical builder can
attach adapter metadata without claiming support for those formats yet.
"""

from __future__ import annotations

from .base import Adapter, AdapterResult, PlaceholderAdapter
from .codex import Adapter as CodexAdapter
from .claude_code import Adapter as ClaudeCodeAdapter
from .cursor import Adapter as CursorAdapter
from .generic import Adapter as GenericAdapter
from .markdown import Adapter as MarkdownAdapter
from .otel_json import Adapter as OtelJsonAdapter


_ADAPTER_NAMES = (
    "codex",
    "claude-code",
    "cursor",
    "otel-json",
    "generic-jsonl",
    "markdown",
)


def adapter_registry() -> tuple[Adapter, ...]:
    """Return adapter slots in stable detection/registration order."""
    return (
        CodexAdapter(),
        ClaudeCodeAdapter(),
        CursorAdapter(),
        OtelJsonAdapter(),
        GenericAdapter(),
        MarkdownAdapter(),
    )


__all__ = ["Adapter", "AdapterResult", "adapter_registry"]
