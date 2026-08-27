"""Validate the on-disk structure of every skill package in a repository."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REQUIRED_PATHS = (
    "SKILL.md",
    "agents/openai.yaml",
    "scripts/normalize_trace.py",
    "scripts/analyze_run.py",
    "references/input-formats.md",
    "references/failure-taxonomy.md",
    "tests",
)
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


def validate_skill(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    for relative in REQUIRED_PATHS:
        path = skill_dir / relative
        if not path.exists():
            errors.append(f"missing {relative}")
        elif relative == "tests" and not path.is_dir():
            errors.append(f"{relative} is not a directory")
        elif relative != "tests" and not path.is_file():
            errors.append(f"{relative} is not a file")
    skill_file = skill_dir / "SKILL.md"
    if not skill_file.is_file():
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
