"""Shared adapter protocol and return types."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable


@dataclass
class AdapterResult:
    """Untrusted, adapter-local records before canonicalization."""

    events: list[dict[str, object]]
    warnings: list[dict[str, object]]


@runtime_checkable
class Adapter(Protocol):
    """The narrow interface implemented by each trace-format adapter."""

    name: str
    version: str

    def can_parse(self, path: Path, raw: bytes) -> bool:
        ...

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        ...


@dataclass(frozen=True)
class PlaceholderAdapter:
    """A registry slot reserved for an adapter implemented by a later task."""

    name: str
    version: str = "1"

    def can_parse(self, path: Path, raw: bytes) -> bool:
        return False

    def parse(self, path: Path, raw: bytes) -> AdapterResult:
        raise ValueError("Adapter %s is not implemented in this task" % self.name)
