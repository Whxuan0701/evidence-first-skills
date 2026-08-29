# Agent Evaluation Integrity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a local-first Skill and deterministic CLI that audits agent benchmark episode exports without hiding denominator, autonomy, timeout, retry, or reproducibility gaps.

**Architecture:** A standard-library Python module parses JSON/JSONL into a bounded normalized episode model, audits logical episodes and condition fingerprints, then renders one JSON report and one Markdown review sheet. Package metadata and a manifest make the complete Skill installable; repository validation and CI discover both Skill test suites.

**Tech Stack:** Python 3.10+, `unittest`, JSON/JSONL, SHA-256, Markdown, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-08-29-agent-eval-integrity-design.md`

## Global Constraints

- Keep processing offline and read-only; never execute untrusted input.
- Use only Python standard-library dependencies.
- Timeout policy defaults to `require`; explicit policies are `failure`, `exclude`, or `censored`.
- Human-assisted success is never counted as autonomous success.
- Preserve source-line evidence and redact bounded report strings.
- Existing output files require `--force`; do not overwrite input files.
- Add a failing test before each production behavior change and run focused plus full suites.

### Task 1: Core audit engine

**Files:**
- Create: `skills/agent-eval-integrity/scripts/audit_eval_integrity.py`
- Create: `skills/agent-eval-integrity/tests/test_audit_eval_integrity.py`
- Create: `skills/agent-eval-integrity/tests/fixtures/*.jsonl`

**Interfaces:**
- `load_input(path: Path) -> ParsedInput`
- `audit_evaluation(parsed: ParsedInput, spec: Mapping[str, object], timeout_policy: str | None = None) -> dict[str, object]`
- `write_report(report: Mapping[str, object], output_dir: Path, *, force: bool = False) -> None`
- CLI `main(argv: list[str] | None = None) -> int`

- [ ] Write RED tests for parsing, denominator and duplicate collapse.
- [ ] Run the focused tests and record the expected missing-module failure.
- [ ] Add minimal parser and normalized record model.
- [ ] Add RED tests for autonomy, timeout policies, percentile metrics, and condition drift.
- [ ] Implement audit findings and metric calculations.
- [ ] Add RED tests for redaction, output safety, fail-closed exit codes, and stable artifacts.
- [ ] Implement rendering and CLI safeguards.
- [ ] Run focused tests, compile check, and diff check.

### Task 2: Package contract and repository integration

**Files:**
- Create: `skills/agent-eval-integrity/SKILL.md`
- Create: `skills/agent-eval-integrity/README.md`
- Create: `skills/agent-eval-integrity/README.zh-CN.md`
- Create: `skills/agent-eval-integrity/agents/openai.yaml`
- Create: `skills/agent-eval-integrity/manifest.yaml`
- Create: `skills/agent-eval-integrity/references/input-schema.md`
- Create: `skills/agent-eval-integrity/references/output-contract.md`
- Create: `skills/agent-eval-integrity/evals/evals.json`
- Modify: `scripts/validate_all.py`
- Modify: `.github/workflows/test.yml`
- Modify: `README.md`
- Modify: `README.zh-CN.md`

- [ ] Write release-contract tests for docs, metadata, manifest, and CI.
- [ ] Run them RED against the absent package.
- [ ] Add package files and generalize manifest-aware validation.
- [ ] Add CI discovery and root documentation.
- [ ] Run all Skill suites and validators.

### Task 3: Independent review and release

- [ ] Inspect the complete diff against the branch base.
- [ ] Run an independent pressure evaluation using realistic mixed episodes.
- [ ] Fix only evidenced findings and rerun covering tests.
- [ ] Run full verification on Python 3.10-3.13-compatible code paths.
- [ ] Commit and push `feat/agent-eval-integrity`; do not create or merge a PR.
