"""Validate the on-disk structure of every skill package in a repository."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

# Kept for packages created before manifest.yaml was introduced.
REQUIRED_PATHS = (
    "SKILL.md",
    "agents/openai.yaml",
    "scripts/normalize_trace.py",
    "scripts/analyze_run.py",
    "references/input-formats.md",
    "references/failure-taxonomy.md",
    "tests",
)
MANIFEST_NAME = "manifest.yaml"
MANIFEST_LIST_KEYS = {"required_files", "required_directories", "required_paths"}
UNFINISHED_MARKERS = ("TODO", "FIXME", "PLACEHOLDER", "IMPLEMENT ME")


def _frontmatter(skill_file: Path) -> tuple[dict[str, str], list[str]]:
    try:
        lines = skill_file.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return {}, ["SKILL.md is not valid UTF-8"]
    if not lines or lines[0].strip() != "---":
        return {}, ["SKILL.md missing frontmatter"]
    try:
        end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        return {}, ["SKILL.md frontmatter is not closed"]

    values: dict[str, str] = {}
    errors: list[str] = []
    for line in lines[1:end]:
        if not line.strip():
            continue
        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            errors.append("invalid SKILL.md frontmatter line")
            continue
        key, value = match.groups()
        values[key] = value.strip().strip('"').strip("'")
    return values, errors


def _manifest_scalar(value: str) -> str:
    """Parse the deliberately small scalar subset used for package paths."""
    value = value.split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _manifest_inline_list(value: str) -> list[str] | None:
    if not (value.startswith("[") and value.endswith("]")):
        return None
    body = value[1:-1].strip()
    if not body:
        return []
    return [_manifest_scalar(item) for item in body.split(",")]


def _safe_manifest_path(raw_value: str) -> tuple[str | None, str | None]:
    raw = _manifest_scalar(raw_value)
    normalized = raw.replace("\\", "/").strip()
    if normalized.endswith("/"):
        normalized = normalized.rstrip("/")
    if not normalized:
        return None, "manifest path must not be empty"
    if "\x00" in raw:
        return None, f"manifest path contains NUL: {raw!r}"
    raw_parts = normalized.split("/")
    if any(part in {".", ".."} for part in raw_parts):
        return None, f"manifest path is not safely relative: {raw}"
    if any(part == "" for part in raw_parts):
        return None, f"manifest path contains an empty component: {raw}"
    windows_candidate = PureWindowsPath(raw)
    if (
        windows_candidate.drive
        or windows_candidate.root
        or windows_candidate.anchor
    ):
        return None, f"manifest path is not safely relative: {raw}"
    candidate = PurePosixPath(normalized)
    if candidate.is_absolute() or ".." in candidate.parts or "." in candidate.parts:
        return None, f"manifest path is not safely relative: {raw}"
    if "\\" in raw:
        return None, f"manifest path must use POSIX separators: {raw}"
    return candidate.as_posix(), None


def _manifest_requirements(skill_dir: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Return (relative path, kind) requirements from an optional manifest.

    The parser intentionally supports only top-level YAML lists. This keeps the
    repository validator dependency-free while making the package contract
    explicit and auditable.
    """
    manifest = skill_dir / MANIFEST_NAME
    if manifest.is_symlink():
        return [("SKILL.md", "file")], [f"{MANIFEST_NAME} must not be a symlink"]
    if not manifest.exists():
        return [
            (relative, "directory" if relative == "tests" else "file")
            for relative in REQUIRED_PATHS
        ], []
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError:
        return [("SKILL.md", "file")], [f"{MANIFEST_NAME} is not valid UTF-8"]
    except OSError as exc:
        return [("SKILL.md", "file")], [f"cannot read {MANIFEST_NAME}: {exc}"]

    values: dict[str, list[str]] = {key: [] for key in MANIFEST_LIST_KEYS}
    errors: list[str] = []
    current_key: str | None = None
    for line_number, raw_line in enumerate(lines, 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            match = re.match(r"^([A-Za-z0-9_-]+):(?:\s*(.*))?$", raw_line)
            if not match:
                errors.append(f"invalid {MANIFEST_NAME} line {line_number}")
                current_key = None
                continue
            key, inline = match.groups()
            current_key = key if key in MANIFEST_LIST_KEYS else None
            if current_key and inline:
                parsed = _manifest_inline_list(inline.strip())
                if parsed is None:
                    errors.append(
                        f"{MANIFEST_NAME} {key} must be a YAML list (line {line_number})"
                    )
                else:
                    values[current_key].extend(parsed)
            continue
        if current_key is None:
            continue
        item_match = re.match(r"^\s*-\s*(.*?)\s*$", raw_line)
        if not item_match:
            errors.append(
                f"{MANIFEST_NAME} {current_key} contains a non-list item (line {line_number})"
            )
            continue
        values[current_key].append(item_match.group(1))

    if not any(values.values()):
        errors.append(
            f"{MANIFEST_NAME} must declare required_files, required_directories, or required_paths"
        )

    requirements: list[tuple[str, str]] = [("SKILL.md", "file")]
    # SKILL.md is implicit; allow it to be repeated once in the declaration,
    # while still detecting duplicate explicit entries.
    seen: set[tuple[str, str]] = set()
    explicit_skill_declaration = False

    def add_requirement(raw_value: str, kind: str, source_key: str) -> None:
        relative, path_error = _safe_manifest_path(raw_value)
        if path_error:
            errors.append(f"{MANIFEST_NAME} {source_key}: {path_error}")
            return
        assert relative is not None
        requirement = (relative, kind)
        nonlocal explicit_skill_declaration
        if requirement == ("SKILL.md", "file"):
            if explicit_skill_declaration:
                errors.append(f"duplicate {MANIFEST_NAME} requirement: SKILL.md")
            explicit_skill_declaration = True
            return
        if requirement in seen:
            errors.append(f"duplicate {MANIFEST_NAME} requirement: {relative}")
            return
        if any(existing[0] == relative and existing[1] != kind for existing in requirements):
            errors.append(f"conflicting {MANIFEST_NAME} requirement kind: {relative}")
            return
        seen.add(requirement)
        requirements.append(requirement)

    for value in values["required_files"]:
        add_requirement(value, "file", "required_files")
    for value in values["required_directories"]:
        add_requirement(value, "directory", "required_directories")
    for value in values["required_paths"]:
        clean = _manifest_scalar(value)
        relative, path_error = _safe_manifest_path(clean)
        if path_error:
            errors.append(f"{MANIFEST_NAME} required_paths: {path_error}")
            continue
        assert relative is not None
        kind = "directory" if clean.endswith("/") or relative == "tests" else "file"
        add_requirement(clean, kind, "required_paths")
    return requirements, errors


def validate_skill(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    if skill_dir.is_symlink():
        return ["skill directory must not be a symlink"]
    skill_root = skill_dir.resolve()
    requirements, manifest_errors = _manifest_requirements(skill_dir)
    errors.extend(manifest_errors)
    for relative, kind in requirements:
        path = skill_dir / relative
        if path.is_symlink():
            errors.append(f"{relative} must not be a symlink")
        else:
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError) as exc:
                errors.append(f"{relative} cannot be resolved: {exc}")
                continue
            try:
                resolved.relative_to(skill_root)
            except ValueError:
                errors.append(f"{relative} resolves outside the skill directory")
                continue
            if not path.exists():
                errors.append(f"missing {relative}")
            elif kind == "directory" and not path.is_dir():
                errors.append(f"{relative} is not a directory")
            elif kind == "file" and not path.is_file():
                errors.append(f"{relative} is not a file")
    skill_file = skill_dir / "SKILL.md"
    if skill_file.is_symlink() or not skill_file.is_file():
        return errors

    metadata, frontmatter_errors = _frontmatter(skill_file)
    errors.extend(frontmatter_errors)
    for key in ("name", "description"):
        if not metadata.get(key):
            errors.append(f"missing frontmatter {key}")
    if metadata.get("name") and metadata["name"] != skill_dir.name:
        errors.append("frontmatter name does not match directory name")
    body = skill_file.read_text(encoding="utf-8", errors="replace")
    for marker in UNFINISHED_MARKERS:
        if marker in body:
            errors.append(f"unfinished scaffold marker: {marker}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="repository root (defaults to this script's parent)")
    args = parser.parse_args(argv)
    root = (args.root or Path(__file__).resolve().parents[1]).resolve()
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        print(f"missing skills directory: {skills_dir}")
        return 1
    failed = False
    for skill_dir in sorted(path for path in skills_dir.iterdir() if path.is_dir()):
        errors = validate_skill(skill_dir)
        if errors:
            failed = True
            for error in errors:
                print(f"FAIL {skill_dir.name}: {error}")
        else:
            print(f"PASS {skill_dir.name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
