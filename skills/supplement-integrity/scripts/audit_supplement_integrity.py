#!/usr/bin/env python3
"""Audit cross-references and file integrity for a manuscript supplement package."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = "1.0"
STATUS_ORDER = {"BLOCKING": 0, "WARNING": 1, "UNKNOWN": 2, "INFO": 3}
TEXT_SUFFIXES = {
    ".asc",
    ".csv",
    ".htm",
    ".html",
    ".json",
    ".latex",
    ".log",
    ".md",
    ".markdown",
    ".rst",
    ".tex",
    ".tsv",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
BINARY_NO_TEXT_SUFFIXES = {
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".ods",
    ".png",
    ".tif",
    ".tiff",
    ".xls",
    ".xlsx",
    ".zip",
}
BINARY_MAGIC_PREFIXES = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF8",
    b"\xd0\xcf\x11\xe0",
    b"\x1f\x8b",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07",
)
UNSUPPORTED_TEXT_CONTAINER_SUFFIXES = {
    ".doc",
    ".key",
    ".numbers",
    ".pages",
    ".ppt",
    ".pptx",
}

LABEL_HEAD = re.compile(
    r"\b(?P<prefix>Supplementary|Extended\s+Data)\s+"
    r"(?P<kind>fig(?:ure)?s?|tab(?:le)?s?|methods?)\.?",
    flags=re.IGNORECASE,
)
S_LABEL_HEAD = re.compile(
    r"\b(?P<kind>fig(?:ure)?s?|tab(?:le)?s?)\.?\s*[Ss](?P<number>\d+)",
    flags=re.IGNORECASE,
)
FILENAME_LABEL = re.compile(
    r"(?<![^\W_])(?P<prefix>extended[\s_.-]*data|supplementary|suppl?\.?|supp)[\s_.-]*"
    r"(?P<kind>fig(?:ure)?s?|tab(?:le)?s?|methods?)"
    r"(?:[\s_.-]*(?P<number>\d+))?",
    flags=re.IGNORECASE,
)
FILENAME_S_LABEL = re.compile(
    r"(?<![^\W_])(?P<kind>fig(?:ure)?s?|tab(?:le)?s?)"
    r"[\s_.-]+[Ss](?P<number>\d+)",
    flags=re.IGNORECASE,
)
FILENAME_EXTENDED_S_LABEL = re.compile(
    r"(?<![^\W_])extended[\s_.-]*data[\s_.-]*"
    r"(?P<kind>fig(?:ure)?s?|tab(?:le)?s?)[\s_.-]+[Ss](?P<number>\d+)",
    flags=re.IGNORECASE,
)
FILENAME_SUPPLEMENTARY_S_LABEL = re.compile(
    r"(?<![^\W_])(?:supplementary|suppl?\.?|supp)[\s_.-]*"
    r"(?P<kind>fig(?:ure)?s?|tab(?:le)?s?)[\s_.-]+[Ss](?P<number>\d+)",
    flags=re.IGNORECASE,
)
FILENAME_SI_LABEL = re.compile(
    r"(?<![^\W_])si[\s_.-]*(?P<kind>fig(?:ure)?s?|tab(?:le)?s?)"
    r"[\s_.-]*(?P<number>\d+)",
    flags=re.IGNORECASE,
)
FILENAME_BARE_S_LABEL = re.compile(
    r"^[Ss](?P<number>\d+)(?:[\s_.-]*(?P<kind>fig(?:ure)?s?|tab(?:le)?s?))?$",
    flags=re.IGNORECASE,
)
CAPTION_DELIMITER = re.compile(r"^\s*(?::|[.\-–—|｜])\s*")
MAX_CAPTION_LINES = 12
MAX_CAPTION_CHARS = 4000
CAPTION_NUMBER = re.compile(
    r"(?<![\w.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
    r"(?:\s*(?:%|[A-Za-zµμ]+))?"
)
LATEX_INCLUDE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
LATEX_SUFFIXES = {".tex", ".latex"}
AGGREGATE_CONTAINER_NAMES = {
    "si",
    "supplementary",
    "supplementary data",
    "supplementary information",
    "supplementary material",
    "supplementary materials",
    "supporting information",
    "supporting material",
    "supporting materials",
}


@dataclass(frozen=True)
class Label:
    kind: str
    number: int | None = None

    @property
    def key(self) -> tuple[str, int | None]:
        return (self.kind, self.number)

    @property
    def display(self) -> str:
        names = {
            "figure": "Supplementary Figure",
            "table": "Supplementary Table",
            "methods": "Supplementary Methods",
            "extended_data_figure": "Extended Data Figure",
            "extended_data_table": "Extended Data Table",
        }
        prefix = names.get(self.kind, self.kind.replace("_", " ").title())
        return prefix if self.number is None else f"{prefix} {self.number}"


@dataclass(frozen=True)
class Reference:
    label: Label
    source: str
    line: int
    excerpt: str


@dataclass(frozen=True)
class Caption:
    label: Label
    source: str
    line: int
    text: str
    numeric_signature: tuple[str, ...]


class SourceReadError(RuntimeError):
    """Raised when a source was expected to contain text but cannot be read."""


def normalize_kind(prefix: str, raw_kind: str) -> str:
    prefix_lower = prefix.lower()
    kind_lower = raw_kind.lower()
    is_extended = prefix_lower.startswith("extended")
    if "method" in kind_lower:
        return "methods"
    if "tab" in kind_lower:
        return "extended_data_table" if is_extended else "table"
    return "extended_data_figure" if is_extended else "figure"


def parse_number_tokens(tail: str) -> tuple[list[int], int]:
    """Parse a short label suffix such as ``1``, ``1-3`` or ``1 and 3``."""
    first = re.match(r"\s*(\d+)", tail)
    if not first:
        return [], 0

    numbers = [int(first.group(1))]
    cursor = first.end()
    while True:
        separator = re.match(
            r"\s*(?P<sep>[-–—]|to\b|and\b|&|,)\s*",
            tail[cursor:],
            flags=re.IGNORECASE,
        )
        if not separator:
            break
        next_number = re.match(r"(\d+)", tail[cursor + separator.end() :])
        if not next_number:
            break
        next_value = int(next_number.group(1))
        sep = separator.group("sep").lower()
        previous = numbers[-1]
        if sep in {"-", "–", "—", "to"} and next_value >= previous and next_value - previous <= 100:
            numbers.extend(range(previous + 1, next_value + 1))
        else:
            numbers.append(next_value)
        cursor += separator.end() + next_number.end()
    return numbers, cursor


def parse_s_number_tokens(tail: str, first_number: int) -> tuple[list[int], int]:
    """Expand an S-style suffix such as ``-S3`` or ``and S5``."""
    numbers = [first_number]
    cursor = 0
    while True:
        separator = re.match(
            r"\s*(?P<sep>[-–—]|to\b|and\b|&|,)\s*[Ss]?\s*",
            tail[cursor:],
            flags=re.IGNORECASE,
        )
        if not separator:
            break
        next_number = re.match(r"(\d+)", tail[cursor + separator.end() :])
        if not next_number:
            break
        next_value = int(next_number.group(1))
        sep = separator.group("sep").lower()
        previous = numbers[-1]
        if sep in {"-", "–", "—", "to"} and next_value >= previous and next_value - previous <= 100:
            numbers.extend(range(previous + 1, next_value + 1))
        else:
            numbers.append(next_value)
        cursor += separator.end() + next_number.end()
    return numbers, cursor


def visible_lines(
    text: str, *, strip_latex_comments: bool = False
) -> Iterable[tuple[int, str]]:
    """Yield source lines while hiding fenced code and optional LaTeX comments."""
    in_fence = False
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        if re.match(r"^\s*```", raw_line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = (
            re.sub(r"(?<!\\)%.*$", "", raw_line)
            if strip_latex_comments
            else raw_line
        )
        yield line_number, line


def _source_is_latex(source: str) -> bool:
    return Path(source).suffix.lower() in LATEX_SUFFIXES


def parse_references(
    text: str, source: str, *, strip_latex_comments: bool | None = None
) -> list[Reference]:
    references: list[Reference] = []
    if strip_latex_comments is None:
        strip_latex_comments = _source_is_latex(source)
    for line_number, line in visible_lines(
        text, strip_latex_comments=strip_latex_comments
    ):
        for match in LABEL_HEAD.finditer(line):
            label_kind = normalize_kind(match.group("prefix"), match.group("kind"))
            tail = line[match.end() :]
            if label_kind == "methods":
                references.append(
                    Reference(Label(label_kind), source, line_number, line.strip())
                )
                continue
            numbers, _ = parse_number_tokens(tail)
            if not numbers:
                s_match = re.match(r"\s*[Ss](\d+)", tail)
                if s_match:
                    numbers, _ = parse_s_number_tokens(
                        tail[s_match.end() :], int(s_match.group(1))
                    )
            for number in numbers:
                references.append(
                    Reference(Label(label_kind, number), source, line_number, line.strip())
                )
        for match in S_LABEL_HEAD.finditer(line):
            if _has_explicit_label_prefix(line, match.start()):
                continue
            raw_kind = match.group("kind").lower()
            label_kind = "table" if "tab" in raw_kind else "figure"
            numbers, _ = parse_s_number_tokens(
                line[match.end() :], int(match.group("number"))
            )
            for number in numbers:
                references.append(
                    Reference(
                        Label(label_kind, number),
                        source,
                        line_number,
                        line.strip(),
                    )
                )
    return references


def normalize_caption(text: str) -> str:
    text = re.sub(r"\\[A-Za-z@]+(?:\*|\[[^\]]*\])?", " ", text)
    text = re.sub(r"[{}*_`]+", "", text)
    return " ".join(text.lower().split()).strip(" .:;-–—")


def caption_numbers(text: str) -> tuple[str, ...]:
    values = []
    for match in CAPTION_NUMBER.finditer(text):
        token = re.sub(r"\s+", "", match.group(0)).lower()
        if token not in values:
            values.append(token)
    return tuple(values)


def _line_has_label_head(line: str) -> bool:
    return LABEL_HEAD.search(line) is not None or S_LABEL_HEAD.search(line) is not None


def _has_explicit_label_prefix(line: str, start: int) -> bool:
    return re.search(
        r"(?:Supplementary|Extended\s+Data)\s+$",
        line[:start],
        flags=re.IGNORECASE,
    ) is not None


def _collect_caption_body(
    lines: list[tuple[int, str]], line_index: int, initial: str
) -> str:
    """Join wrapped caption lines without consuming the next labeled block."""
    parts = [initial.strip()]
    for offset, (_, continuation) in enumerate(lines[line_index + 1 :], 1):
        stripped = continuation.strip()
        if not stripped or _line_has_label_head(continuation):
            break
        parts.append(stripped)
        joined = " ".join(part for part in parts if part)
        if offset >= MAX_CAPTION_LINES or len(joined) >= MAX_CAPTION_CHARS:
            break
    return " ".join(part for part in parts if part)


def extract_captions(
    text: str, source: str, *, strip_latex_comments: bool | None = None
) -> list[Caption]:
    captions: list[Caption] = []
    if strip_latex_comments is None:
        strip_latex_comments = _source_is_latex(source)
    lines = list(
        visible_lines(text, strip_latex_comments=strip_latex_comments)
    )
    for line_index, (line_number, line) in enumerate(lines):
        for match in LABEL_HEAD.finditer(line):
            label_kind = normalize_kind(match.group("prefix"), match.group("kind"))
            rest = line[match.end() :]
            if label_kind == "methods":
                numbers = [None]
                consumed = 0
            else:
                parsed, consumed = parse_number_tokens(rest)
                numbers = parsed
                if not numbers:
                    s_match = re.match(r"\s*[Ss](\d+)", rest)
                    if s_match:
                        parsed, suffix_consumed = parse_s_number_tokens(
                            rest[s_match.end() :], int(s_match.group(1))
                        )
                        numbers = parsed
                        consumed = s_match.end() + suffix_consumed
            if not numbers:
                continue
            candidate = rest[consumed:]
            delimiter = CAPTION_DELIMITER.match(candidate)
            if not delimiter:
                continue
            body = _collect_caption_body(
                lines, line_index, candidate[delimiter.end() :].strip()
            )
            if len(body) < 3:
                continue
            normalized = normalize_caption(body)
            if not normalized:
                continue
            signature = caption_numbers(body)
            for number in numbers:
                captions.append(
                    Caption(
                        Label(label_kind, number),
                        source,
                        line_number,
                        normalized,
                        signature,
                    )
                )
        for match in S_LABEL_HEAD.finditer(line):
            if _has_explicit_label_prefix(line, match.start()):
                continue
            raw_kind = match.group("kind").lower()
            label_kind = "table" if "tab" in raw_kind else "figure"
            numbers, consumed = parse_s_number_tokens(
                line[match.end() :], int(match.group("number"))
            )
            candidate = line[match.end() + consumed :]
            delimiter = CAPTION_DELIMITER.match(candidate)
            if not delimiter:
                continue
            body = _collect_caption_body(
                lines, line_index, candidate[delimiter.end() :].strip()
            )
            if len(body) < 3:
                continue
            normalized = normalize_caption(body)
            if normalized:
                for number in numbers:
                    captions.append(
                        Caption(
                            Label(label_kind, number),
                            source,
                            line_number,
                            normalized,
                            caption_numbers(body),
                        )
                    )
    return captions


def parse_filename_labels(filename: str) -> list[Label]:
    normalized = unicodedata.normalize("NFKC", filename)
    stem = Path(normalized).stem
    labels: list[Label] = []
    for match in FILENAME_LABEL.finditer(normalized):
        kind = normalize_kind(match.group("prefix"), match.group("kind"))
        number = match.group("number")
        if kind == "methods":
            label = Label(kind)
        elif number is None:
            continue
        else:
            label = Label(kind, int(number))
        if label not in labels:
            labels.append(label)
    for match in FILENAME_EXTENDED_S_LABEL.finditer(normalized):
        raw_kind = match.group("kind").lower()
        kind = "extended_data_table" if "tab" in raw_kind else "extended_data_figure"
        label = Label(kind, int(match.group("number")))
        if label not in labels:
            labels.append(label)
    for match in FILENAME_SUPPLEMENTARY_S_LABEL.finditer(normalized):
        raw_kind = match.group("kind").lower()
        kind = "table" if "tab" in raw_kind else "figure"
        label = Label(kind, int(match.group("number")))
        if label not in labels:
            labels.append(label)
    for match in FILENAME_S_LABEL.finditer(normalized):
        if _has_embedded_label_prefix(normalized, match.start()):
            continue
        raw_kind = match.group("kind").lower()
        kind = "table" if "tab" in raw_kind else "figure"
        label = Label(kind, int(match.group("number")))
        if label not in labels:
            labels.append(label)
    for match in FILENAME_SI_LABEL.finditer(normalized):
        if _has_embedded_label_prefix(normalized, match.start()):
            continue
        raw_kind = match.group("kind").lower()
        kind = "table" if "tab" in raw_kind else "figure"
        label = Label(kind, int(match.group("number")))
        if label not in labels:
            labels.append(label)
    bare_match = FILENAME_BARE_S_LABEL.fullmatch(stem)
    if bare_match:
        raw_kind = (bare_match.group("kind") or "fig").lower()
        kind = "table" if "tab" in raw_kind else "figure"
        label = Label(kind, int(bare_match.group("number")))
        if label not in labels:
            labels.append(label)
    return labels


def _has_embedded_label_prefix(value: str, start: int) -> bool:
    """Avoid recovering a label from the suffix of a malformed prefix."""
    prefix = value[:start]
    if re.search(
        r"extended[\s_.-]*data[\s_.-]*$", prefix, flags=re.IGNORECASE
    ):
        return True
    token_match = re.search(r"([\w]+)[\s_.-]+$", prefix, flags=re.UNICODE)
    if not token_match:
        return False
    token = token_match.group(1).lower()
    return token.endswith(("supplementary", "supplement", "suppl", "supp"))


def is_aggregate_container(filename: str) -> bool:
    stem = Path(filename).stem
    normalized = re.sub(r"[\s_.-]+", " ", unicodedata.normalize("NFKC", stem)).strip().lower()
    return normalized in AGGREGATE_CONTAINER_NAMES


def read_docx(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml")
    except (KeyError, OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise SourceReadError(f"cannot read DOCX XML: {exc}") from exc
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise SourceReadError(f"invalid DOCX XML: {exc}") from exc
    pieces: list[str] = []
    for element in root.iter():
        if element.tag.endswith("}t"):
            pieces.append(element.text or "")
        elif element.tag.endswith("}p"):
            pieces.append("\n")
    return "".join(pieces)


def read_source_text(path: Path) -> tuple[str | None, str | None]:
    """Return (text, error). Binary assets intentionally return (None, None)."""
    suffix = path.suffix.lower()
    if suffix in BINARY_NO_TEXT_SUFFIXES:
        return None, None
    if suffix in UNSUPPORTED_TEXT_CONTAINER_SUFFIXES:
        return None, f"unsupported binary source format: {suffix}"
    if suffix == ".docx":
        try:
            return read_docx(path), None
        except SourceReadError as exc:
            return None, str(exc)
    if suffix == ".pdf":
        try:
            result = subprocess.run(
                ["pdftotext", "-layout", str(path), "-"],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired) as exc:
            return None, f"pdftotext unavailable or failed: {exc}"
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit status {result.returncode}"
            return None, f"pdftotext failed: {detail}"
        if not result.stdout.strip():
            return None, "PDF text extraction returned no text"
        return result.stdout, None
    try:
        data = path.read_bytes()
    except OSError as exc:
        return None, str(exc)
    if suffix not in TEXT_SUFFIXES and (
        b"\x00" in data[:4096]
        or any(data.startswith(prefix) for prefix in BINARY_MAGIC_PREFIXES)
    ):
        return None, f"unsupported binary source format: {suffix or '<none>'}"
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError as exc:
        return None, f"source is not valid UTF-8: {exc}"


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def read_latex_segments(
    path: Path,
    ancestors: tuple[Path, ...] = (),
    *,
    project_root: Path | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Read a LaTeX root and static input/include files with source labels."""
    path = path.resolve()
    root = (project_root or path.parent).resolve()
    if not _is_within(path, root):
        return [], [f"LaTeX source is outside project root: {path}"]
    if path in ancestors:
        chain = " -> ".join(str(item) for item in (*ancestors, path))
        return [], [f"cyclic LaTeX include detected: {chain}"]
    text, read_error = read_source_text(path)
    if text is None:
        detail = read_error or "source did not contain readable text"
        return [], [f"cannot read LaTeX source {path}: {detail}"]

    segments = [(path.as_posix(), text)]
    errors: list[str] = []
    include_source = re.sub(r"(?<!\\)%.*$", "", text, flags=re.MULTILINE)
    for match in LATEX_INCLUDE.finditer(include_source):
        raw_target = match.group(1).strip()
        if not raw_target:
            errors.append(f"unresolved LaTeX include in {path}: empty target")
            continue
        if "\\" in raw_target:
            errors.append(
                f"unsupported dynamic LaTeX include in {path}: {raw_target}"
            )
            continue
        target = Path(raw_target)
        if not target.suffix:
            target = target.with_suffix(".tex")
        if not target.is_absolute():
            target = path.parent / target
        try:
            target = target.resolve()
        except (OSError, RuntimeError) as exc:
            errors.append(f"unresolved LaTeX include {raw_target!r} from {path}: {exc}")
            continue
        if not _is_within(target, root):
            errors.append(
                f"unresolved LaTeX include outside project root: {target}"
            )
            continue
        if not target.is_file():
            errors.append(f"unresolved LaTeX include: {target}")
            continue
        child_segments, child_errors = read_latex_segments(
            target,
            (*ancestors, path),
            project_root=root,
        )
        segments.extend(child_segments)
        errors.extend(child_errors)
    return segments, errors


def read_source_segments(
    path: Path, *, project_root: Path | None = None
) -> tuple[list[tuple[str, str]], str | None]:
    if path.suffix.lower() in {".tex", ".latex"}:
        segments, errors = read_latex_segments(path, project_root=project_root)
        return segments, "; ".join(errors) if errors else None
    text, error = read_source_text(path)
    return ([(path.as_posix(), text)] if text is not None else []), error


def sha256_file(path: Path) -> str | None:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


def relative_path(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def iter_supplement_files(root: Path) -> Iterable[Path]:
    ignored = {"supplement-integrity.json", "supplement-integrity.md"}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if path.name in ignored or any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        yield path


def finding(code: str, status: str, message: str, evidence: Iterable[str] = ()) -> dict[str, object]:
    return {
        "code": code,
        "status": status,
        "message": message,
        "evidence": list(evidence),
    }


def _number_gaps(labels: Iterable[Label]) -> list[tuple[str, list[int]]]:
    by_kind: dict[str, set[int]] = defaultdict(set)
    for label in labels:
        if label.number is not None:
            by_kind[label.kind].add(label.number)
    gaps: list[tuple[str, list[int]]] = []
    for kind, numbers in sorted(by_kind.items()):
        if len(numbers) < 2:
            continue
        expected = set(range(min(numbers), max(numbers) + 1))
        missing = sorted(expected - numbers)
        if missing:
            gaps.append((kind, missing))
    return gaps


def audit_package(manuscript_path: Path | str, supplement_dir: Path | str) -> dict[str, object]:
    manuscript = Path(manuscript_path).expanduser().resolve()
    supplement_root = Path(supplement_dir).expanduser().resolve()
    if not manuscript.is_file():
        raise FileNotFoundError(f"manuscript file not found: {manuscript}")
    if not supplement_root.is_dir():
        raise NotADirectoryError(f"supplement directory not found: {supplement_root}")

    manuscript_segments, manuscript_error = read_source_segments(
        manuscript, project_root=manuscript.parent
    )
    manuscript_text = "\n".join(text for _, text in manuscript_segments) or None
    manuscript_hash = sha256_file(manuscript)
    references: list[Reference] = []
    for source, text in manuscript_segments:
        references.extend(parse_references(text, source))
    findings: list[dict[str, object]] = []
    if manuscript_hash is None:
        findings.append(
            finding(
                "UNREADABLE_MANUSCRIPT_FILE",
                "UNKNOWN",
                "Could not read the manuscript to record its SHA-256 hash; file integrity is unverified.",
                [str(manuscript)],
            )
        )
    if manuscript_error:
        manuscript_code = (
            "UNRESOLVED_LATEX_INCLUDE"
            if manuscript.suffix.lower() in {".tex", ".latex"}
            else "UNREADABLE_MANUSCRIPT"
        )
        manuscript_message = (
            "One or more static LaTeX input/include files could not be resolved; "
            "reference checks may be incomplete."
            if manuscript_code == "UNRESOLVED_LATEX_INCLUDE"
            else "The manuscript text could not be extracted; reference checks are incomplete."
        )
        findings.append(
            finding(
                manuscript_code,
                "UNKNOWN",
                manuscript_message,
                [f"{manuscript}: {manuscript_error}"],
            )
        )
    if not references:
        findings.append(
            finding(
                "NO_SUPPLEMENT_REFERENCES",
                "UNKNOWN",
                "No Supplementary or Extended Data references were detected in the manuscript text.",
                [str(manuscript)],
            )
        )

    files: list[dict[str, object]] = []
    file_labels: dict[tuple[str, int | None], list[dict[str, object]]] = defaultdict(list)
    text_sources: list[tuple[str, str]] = []
    aggregate_containers: list[dict[str, object]] = []
    text_sources.extend(manuscript_segments)

    for path in iter_supplement_files(supplement_root):
        rel = relative_path(path, supplement_root)
        source_segments, read_error = read_source_segments(
            path, project_root=supplement_root
        )
        text = "\n".join(segment_text for _, segment_text in source_segments) or None
        labels = parse_filename_labels(path.name)
        aggregate_container = is_aggregate_container(path.name)
        file_hash = sha256_file(path)
        # Only an explicitly aggregate container may derive asset labels from
        # its body. A README or notes file mentioning a label is not the asset.
        if not labels and aggregate_container and text:
            labels = list(dict.fromkeys(ref.label for ref in parse_references(text, rel)))
        item: dict[str, object] = {
            "path": rel,
            "size_bytes": path.stat().st_size,
            "sha256": file_hash,
            "readable": text is not None,
            "labels": [label.display for label in labels],
            "aggregate_container": aggregate_container,
        }
        if file_hash is None:
            findings.append(
                finding(
                    "UNREADABLE_SUPPLEMENT_FILE",
                    "UNKNOWN",
                    f"Could not read {rel} to record its SHA-256 hash; file integrity is unverified.",
                    [rel],
                )
            )
        if item["size_bytes"] == 0:
            empty_status = "BLOCKING" if labels or aggregate_container else "UNKNOWN"
            findings.append(
                finding(
                    "EMPTY_SUPPLEMENT_FILE",
                    empty_status,
                    f"Supplement file {rel} is empty and cannot carry a reliable asset.",
                    [rel],
                )
            )
        if aggregate_container:
            aggregate_containers.append(item)
        if read_error:
            item["read_error"] = read_error
            if aggregate_container:
                findings.append(
                    finding(
                        "UNREADABLE_AGGREGATE_CONTAINER",
                        "UNKNOWN",
                        f"Aggregate supplement container {rel} could not be mapped to internal labels.",
                        [f"{rel}: {read_error}"],
                    )
                )
            elif path.suffix.lower() in {".tex", ".latex"}:
                findings.append(
                    finding(
                        "UNRESOLVED_LATEX_INCLUDE",
                        "UNKNOWN",
                        f"Static LaTeX input/include files for {rel} could not be fully resolved.",
                        [f"{rel}: {read_error}"],
                    )
                )
            elif path.suffix.lower() not in BINARY_NO_TEXT_SUFFIXES:
                findings.append(
                    finding(
                        "UNREADABLE_SUPPLEMENT_SOURCE",
                        "UNKNOWN",
                        f"Text extraction failed for {rel}; caption and numeric checks are incomplete.",
                        [f"{rel}: {read_error}"],
                    )
                )
        if not labels and aggregate_container and not read_error:
            findings.append(
                finding(
                    "UNREADABLE_AGGREGATE_CONTAINER",
                    "UNKNOWN",
                    f"Aggregate supplement container {rel} was readable but exposed no internal labels.",
                    [rel],
                )
            )
        elif not labels:
            findings.append(
                finding(
                    "UNLABELED_SUPPLEMENT_FILE",
                    "UNKNOWN",
                    f"Could not infer a Supplementary/Extended Data label from {rel}.",
                    [rel],
                )
            )
        for label in labels:
            file_labels[label.key].append(item)
        if path.suffix.lower() in {".tex", ".latex"} and (labels or aggregate_container):
            text_sources.extend(source_segments)
        elif text is not None and (labels or aggregate_container):
            text_sources.append((rel, text))
        files.append(item)

    if files:
        hashed_count = sum(item["sha256"] is not None for item in files)
        findings.append(
            finding(
                "HASH_MANIFEST_RECORDED",
                "INFO",
                f"Recorded SHA-256 hashes for {hashed_count} of {len(files)} supplement file(s).",
                [item["path"] for item in files],
            )
        )

    unverifiable_aggregates = [
        item
        for item in aggregate_containers
        if not item["readable"] or not item["labels"]
    ]
    reference_labels = [reference.label for reference in references]
    reference_keys = {label.key for label in reference_labels}
    for key in sorted(reference_keys):
        if key not in file_labels:
            label = Label(*key)
            evidence = [
                f"{reference.source}:{reference.line}"
                for reference in references
                if reference.label.key == key
            ]
            if unverifiable_aggregates:
                findings.append(
                    finding(
                        "REFERENCED_ITEM_IN_AGGREGATE_CONTAINER",
                        "UNKNOWN",
                        f"{label.display} may be inside an aggregate supplement container; internal labels could not be verified.",
                        evidence
                        + [str(item["path"]) for item in unverifiable_aggregates],
                    )
                )
            else:
                findings.append(
                    finding(
                        "MISSING_REFERENCED_ITEM",
                        "BLOCKING",
                        f"{label.display} is cited by the manuscript but no matching supplement file was found.",
                        evidence,
                    )
                )

    for key, items in sorted(file_labels.items()):
        label = Label(*key)
        if len(items) > 1:
            findings.append(
                finding(
                    "DUPLICATE_ITEM_FILE",
                    "BLOCKING",
                    f"Multiple supplement files resolve to {label.display}.",
                    [str(item["path"]) for item in items],
                )
            )
        if key not in reference_keys:
            for item in items:
                findings.append(
                    finding(
                        "ORPHAN_SUPPLEMENT_FILE",
                        "WARNING",
                        f"{item['path']} contains {label.display}, which is not cited in the manuscript.",
                        [str(item["path"])],
                    )
                )

    for kind, missing in _number_gaps(reference_labels):
        display_kind = Label(kind).display.rstrip()
        findings.append(
            finding(
                "REFERENCE_NUMBER_GAP",
                "WARNING",
                f"{display_kind} numbering skips item(s): {', '.join(map(str, missing))}.",
                [label.display for label in reference_labels if label.kind == kind],
            )
        )
    file_label_objects = [Label(*key) for key in file_labels]
    for kind, missing in _number_gaps(file_label_objects):
        display_kind = Label(kind).display.rstrip()
        findings.append(
            finding(
                "FILE_NUMBER_GAP",
                "WARNING",
                f"{display_kind} files skip item(s): {', '.join(map(str, missing))}.",
                [str(item["path"]) for item in files],
            )
        )

    captions: list[Caption] = []
    for source, text in text_sources:
        captions.extend(extract_captions(text, source))

    by_caption: dict[str, list[Caption]] = defaultdict(list)
    by_label: dict[tuple[str, int | None], list[Caption]] = defaultdict(list)
    for caption in captions:
        by_caption[caption.text].append(caption)
        by_label[caption.label.key].append(caption)
    for caption_text, records in sorted(by_caption.items()):
        keys = {record.label.key for record in records}
        if len(keys) < 2:
            continue
        findings.append(
            finding(
                "DUPLICATE_CAPTION",
                "WARNING",
                "The same normalized caption text is attached to multiple supplement labels.",
                [
                    f"{record.label.display} @ {record.source}:{record.line}: {caption_text}"
                    for record in records
                ],
            )
        )
    for key, records in sorted(by_label.items()):
        signatures = {record.numeric_signature for record in records if record.numeric_signature}
        if len(signatures) < 2:
            continue
        label = Label(*key)
        findings.append(
            finding(
                "CAPTION_NUMERIC_MISMATCH",
                "WARNING",
                f"Numeric candidates in captions for {label.display} disagree across sources.",
                [
                    f"{record.source}:{record.line}: {record.text}"
                    for record in records
                ],
            )
        )

    findings.sort(
        key=lambda item: (
            STATUS_ORDER.get(str(item["status"]), 99),
            str(item["code"]),
            str(item["message"]),
        )
    )
    counts = {status: sum(item["status"] == status for item in findings) for status in STATUS_ORDER}
    if counts["BLOCKING"]:
        overall_status = "BLOCKING"
    elif counts["UNKNOWN"]:
        overall_status = "UNKNOWN"
    elif counts["WARNING"]:
        overall_status = "REVIEW"
    else:
        overall_status = "PASS"

    return {
        "schema_version": SCHEMA_VERSION,
        "manuscript": {
            "path": manuscript.as_posix(),
            "sha256": manuscript_hash,
            "readable": manuscript_text is not None,
        },
        "supplement_dir": supplement_root.as_posix(),
        "references": [
            {
                "kind": reference.label.kind,
                "number": reference.label.number,
                "label": reference.label.display,
                "source": reference.source,
                "line": reference.line,
                "excerpt": reference.excerpt,
            }
            for reference in references
        ],
        "files": files,
        "captions": [
            {
                "kind": caption.label.kind,
                "number": caption.label.number,
                "label": caption.label.display,
                "source": caption.source,
                "line": caption.line,
                "text": caption.text,
                "numeric_signature": list(caption.numeric_signature),
            }
            for caption in captions
        ],
        "findings": findings,
        "summary": {
            "overall_status": overall_status,
            "counts": counts,
            "reference_count": len(references),
            "unique_reference_count": len(reference_keys),
            "file_count": len(files),
            "caption_count": len(captions),
        },
    }


def _markdown_escape(value: object) -> str:
    text = html.escape(str(value), quote=True).replace("\n", " ")
    # Keep arbitrary source text from becoming links, HTML, emphasis, or a
    # second table column when it is placed in a Markdown table cell.
    text = text.replace("\\", "\\\\")
    for character in "`*_{}[]()#+.!-":
        text = text.replace(character, f"\\{character}")
    return text.replace("|", "\\|")


def render_markdown(report: dict[str, object]) -> str:
    summary = report["summary"]
    assert isinstance(summary, dict)
    lines = [
        "# Supplement Integrity",
        "",
        f"- Overall status: **{summary['overall_status']}**",
        f"- Reference occurrences: {summary['reference_count']} ({summary['unique_reference_count']} unique labels)",
        f"- Supplement files: {summary['file_count']}",
        f"- Captions inspected: {summary['caption_count']}",
        "",
        "## Findings",
        "",
        "| Status | Code | Message | Evidence |",
        "|---|---|---|---|",
    ]
    findings = report["findings"]
    assert isinstance(findings, list)
    if not findings:
        lines.append("| INFO | - | No findings. | - |")
    else:
        for item in findings:
            evidence = "<br>".join(_markdown_escape(value) for value in item["evidence"])
            lines.append(
                "| "
                + " | ".join(
                    _markdown_escape(item[key]) for key in ("status", "code", "message")
                )
                + f" | {evidence or '-'} |"
            )
    lines.extend(
        [
            "",
            "## Supplement File Hashes",
            "",
            "| File | Labels | SHA-256 | Readable | Aggregate |",
            "|---|---|---|---|---|",
        ]
    )
    files = report["files"]
    assert isinstance(files, list)
    for item in files:
        lines.append(
            "| "
            + " | ".join(
                _markdown_escape(item[key])
                for key in ("path", "labels", "sha256", "readable", "aggregate_container")
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def _prepare_report_targets(
    output_dir: Path | str,
    manuscript_path: Path | str | None,
    force: bool,
) -> tuple[Path, tuple[Path, Path]]:
    raw_output = Path(output_dir).expanduser()
    if raw_output.is_symlink():
        raise ValueError("output directory must not be a symlink")
    if raw_output.exists() and not raw_output.is_dir():
        raise ValueError("output directory is not a directory")
    output = raw_output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    manuscript = (
        Path(manuscript_path).expanduser().resolve()
        if manuscript_path is not None
        else None
    )
    targets = (output / "supplement-integrity.json", output / "supplement-integrity.md")
    for target in targets:
        if target.is_symlink():
            raise ValueError(f"refusing to write report through symlink: {target}")
        if target.exists() and not target.is_file():
            raise ValueError(f"report target is not a regular file: {target}")
        if manuscript is not None and target == manuscript:
            raise ValueError(f"report target would overwrite the manuscript: {target}")
        if (
            manuscript is not None
            and target.exists()
            and manuscript.exists()
            and os.path.samefile(target, manuscript)
        ):
            raise ValueError(
                f"report target is the same file as the manuscript: {target}"
            )
        if target.exists() and not force:
            raise ValueError(
                f"report already exists: {target}; use --force to replace it"
            )
    return output, targets


def _atomic_write(path: Path, content: str, force: bool) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        if force:
            os.replace(temporary, path)
        else:
            # Hard-linking gives a no-overwrite commit on POSIX filesystems.
            # Some filesystems do not implement links, so fall back to an
            # O_EXCL create while retaining the no-overwrite guarantee.
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise
            except OSError:
                descriptor = os.open(
                    path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o644,
                )
                descriptor_owned = True
                try:
                    with os.fdopen(
                        descriptor, "w", encoding="utf-8", newline="\n"
                    ) as handle:
                        descriptor_owned = False
                        handle.write(content)
                except BaseException:
                    if descriptor_owned:
                        os.close(descriptor)
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    raise
            else:
                temporary.unlink()
    finally:
        if temporary.exists():
            temporary.unlink()


def write_reports(
    report: dict[str, object],
    output_dir: Path | str,
    *,
    manuscript_path: Path | str | None = None,
    force: bool = False,
) -> tuple[Path, Path]:
    output, (json_path, markdown_path) = _prepare_report_targets(
        output_dir, manuscript_path, force
    )
    del output  # target paths carry the resolved output directory
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    markdown_text = render_markdown(report)
    _atomic_write(json_path, json_text, force)
    try:
        _atomic_write(markdown_path, markdown_text, force)
    except Exception:
        # A failed second write must not leave a newly-created first artifact.
        if not force and json_path.is_file() and not json_path.is_symlink():
            json_path.unlink()
        raise
    return json_path, markdown_path


def ensure_output_outside_supplement(output_dir: Path | str, supplement_dir: Path | str) -> Path:
    output = Path(output_dir).expanduser().resolve()
    supplement = Path(supplement_dir).expanduser().resolve()
    try:
        output.relative_to(supplement)
    except ValueError:
        return output
    raise ValueError(
        "output directory must be outside the supplement directory to keep the input package read-only"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit manuscript Supplementary/Extended Data references and supplement files."
    )
    parser.add_argument("--manuscript", type=Path, required=True)
    parser.add_argument("--supplement-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    parser.add_argument(
        "--fail-on-blocking",
        action="store_true",
        help="Return status 1 when a BLOCKING finding is present.",
    )
    parser.add_argument(
        "--fail-on-unknown",
        action="store_true",
        help="Return status 1 when an UNKNOWN finding is present.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace existing report files after safety checks.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit the complete report as JSON on stdout.",
    )
    parser.add_argument("--version", action="version", version=SCHEMA_VERSION)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        output_dir = ensure_output_outside_supplement(args.output_dir, args.supplement_dir)
        report = audit_package(args.manuscript, args.supplement_dir)
        json_path, markdown_path = write_reports(
            report,
            output_dir,
            manuscript_path=args.manuscript,
            force=args.force,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    summary = report["summary"]
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"Supplement integrity: {summary['overall_status']} "
            f"({summary['counts']['BLOCKING']} blocking, "
            f"{summary['counts']['WARNING']} warnings, "
            f"{summary['counts']['UNKNOWN']} unknown)"
        )
        print(f"JSON: {json_path}")
        print(f"Markdown: {markdown_path}")
    return 1 if (
        (args.fail_on_blocking and summary["counts"]["BLOCKING"])
        or (args.fail_on_unknown and summary["counts"]["UNKNOWN"])
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main())
