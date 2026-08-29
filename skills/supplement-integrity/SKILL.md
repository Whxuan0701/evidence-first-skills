---
name: supplement-integrity
description: Use when a manuscript submission or revision package contains Supplementary or Extended Data figures, tables, methods, or source files and cross-reference, numbering, missing/orphan-file, duplicate-caption, numeric-consistency, or checksum risks need an offline preflight.
---

# Supplement Integrity

## Overview

Run a local, read-only preflight over a manuscript and its supplementary-material directory. The goal is to expose package mismatches before submission; a clean report is not proof that the science, statistics, or journal policy is correct.

## Workflow

1. Identify one manuscript root file and the directory that will actually be uploaded as supplementary material. Keep generated reports outside that directory; the CLI rejects an output directory inside the input package.
2. Run the bundled checker:

   ```bash
   python3 skills/supplement-integrity/scripts/audit_supplement_integrity.py \
     --manuscript manuscript.tex \
     --supplement-dir Supplementary \
     --output-dir supplement-integrity
   ```

   Use both `--fail-on-blocking --fail-on-unknown` for a fail-closed CI or submission gate, and `--json` when another tool needs the report on stdout. If either report already exists, add `--force` only when replacing that report is intentional.
3. Read `supplement-integrity.md` first, then keep `supplement-integrity.json` with the submission QA record. Resolve every `BLOCKING`; investigate `WARNING`; do not silently treat `UNKNOWN` as pass.

## What It Checks

- `Supplementary Figure/Table/Methods`, `Extended Data Fig./Table`, and common `Fig. S1`/`Table S1` references. Bare files such as `S1.png` and `S1_Fig...` are also recognized.
- Filename-to-label matching, missing citations, orphan files, duplicate labels, and internal numbering gaps.
- Caption duplicates and numeric candidates that disagree for the same label across manuscript/text-extractable supplement sources, including wrapped multi-line captions.
- SHA-256, byte size, relative path, and text-extraction state for every supplement file.

Supported text sources are UTF-8 text/LaTeX/Markdown, DOCX, and text-extractable PDF when `pdftotext` is installed. Image and spreadsheet files are inventoried and hashed but their embedded captions are not inferred.

Static LaTeX `\input`/`\include` targets are scanned when they are readable text inside the manuscript or supplement project root. Missing, unsupported, or outside-root targets are reported as `UNKNOWN`; they are never read as a way around the boundary.

LaTeX comment stripping applies only to `.tex` and `.latex` sources. Percent signs in TXT, Markdown, DOCX, or PDF text remain ordinary content.

If the package is one aggregate file such as `Supplementary_Information.pdf`, the checker maps internal labels when text extraction works. An unreadable aggregate is `UNKNOWN`, rather than a false missing-file block.

Compound filenames that carry multiple assets, such as `Supplementary_Figure_1_and_2.pdf`, are not split into multiple labels. Use an explicitly named aggregate container or manually verify the mapping.

## Status Contract

`BLOCKING` means the package cannot be trusted for the cited item (for example, a missing or duplicate file). `WARNING` means author review is required. `INFO` records an audit fact. `UNKNOWN` means an input or extraction boundary prevented a reliable check, including a failed manuscript or supplement hash. See [references/output-contract.md](references/output-contract.md) for the JSON fields.

`UNKNOWN` is not a pass. The CLI exits non-zero for `UNKNOWN` only when `--fail-on-unknown` is supplied; use it together with `--fail-on-blocking` when incomplete extraction must stop a gate. Existing report files are protected by default and require `--force`.

## Boundaries

- Never edit, rename, delete, upload, or rewrite the manuscript or supplement files.
- Never invent a missing figure, table, number, caption, accession, or journal rule.
- A LaTeX `\ref{...}` without visible Supplementary/Extended Data text is not resolved; report that limitation and check the rendered manuscript manually.
- Reports may copy source excerpts, caption text, filenames, and absolute paths; redact private material and never commit real reports to a public repository.
- This package-integrity check does not replace visual figure inspection, statistical reporting review, data-availability review, or revision correspondence QA.
