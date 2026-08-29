# `supplement-integrity`

[中文说明](README.zh-CN.md)

`supplement-integrity` is an offline, read-only preflight for a manuscript root file and the supplementary-material directory that will actually be uploaded. It catches package mismatches before they become submission or revision failures.

## What it checks

- Visible `Supplementary Figure/Table/Methods`, `Extended Data Fig./Table`, and common `Fig. S1` / `Table S1` references. Bare names such as `S1.png` and `S1_Fig...` are supported too.
- Missing targets, unreferenced (orphan) files, duplicate labels, and internal numbering gaps.
- Duplicate captions and conflicting numeric candidates for one label across text-extractable sources, including wrapped multi-line captions.
- Relative file paths, byte sizes, SHA-256 hashes, inferred labels, and text-extraction state.

## Typical Requests

- “Before submission, check that every Supplementary Fig. 1–6 cited in the manuscript is in the upload directory.”
- “I revised only the supplement; look for orphan files, numbering gaps, or caption-value drift.”

## What You Need To Provide

- One manuscript root file (LaTeX, Markdown, TXT, DOCX, or text-extractable PDF).
- The Supplementary/Extended Data directory that will actually be uploaded; a journal name is optional.

## Outputs

- A Markdown review sheet and a machine-readable JSON report.
- Statuses, source-line evidence, file hashes, and explicit extraction limits for every finding.

## Quick start

```bash
python3 skills/supplement-integrity/scripts/audit_supplement_integrity.py \
  --manuscript manuscript.tex \
  --supplement-dir Supplementary \
  --output-dir supplement-integrity
```

For a fail-closed CI or submission gate, add both `--fail-on-blocking --fail-on-unknown`; add `--json` when another tool needs the report on stdout. Existing report files require `--force` to replace. The output directory receives:

- `supplement-integrity.md` for human review.
- `supplement-integrity.json` for archival and automation.

## Statuses

| Status | Meaning |
|---|---|
| `BLOCKING` | A cited item is missing or duplicated; resolve before submission. |
| `WARNING` | Review orphan files, numbering gaps, duplicate captions, or numeric disagreement. |
| `INFO` | An audit fact such as the recorded hash manifest. |
| `UNKNOWN` | Reliable extraction, label mapping, or hashing was not possible; never treat it as pass. |

## Runtime and Dependencies

The script uses only the Python standard library. Text-extractable PDF requires `pdftotext`; without it, the PDF is still hashed and inventoried but text-dependent conclusions are `UNKNOWN`. Images and spreadsheets are not inspected for embedded captions. A single aggregate file such as `Supplementary_Information.pdf` is mapped through internal labels when extraction works; an unreadable aggregate is `UNKNOWN`, not a false missing-file block. Compound filenames that carry multiple assets, such as `Supplementary_Figure_1_and_2.pdf`, are not split into multiple labels; use an explicitly named aggregate container or manually verify the mapping. Stable names such as `Supplementary_Figure_1.pdf`, `SI_Fig1.png`, `Supplementary_Table_2.xlsx`, and `Supplementary_Methods.docx` improve matching.

## Boundaries

Reports may copy source excerpts, caption text, filenames, and absolute paths. Redact private material before sharing, and never commit real reports from private manuscripts to a public repository.

Keep the report directory outside the supplement directory; the CLI rejects paths that could contaminate the upload package. The tool does not replace visual figure QA, statistical review, data-availability policy checks, or revision correspondence, and it does not resolve LaTeX-only `\ref{...}` labels.

The tool never edits, renames, deletes, or uploads manuscript or supplement files, and never invents missing values or journal rules. A LaTeX-only `\ref{...}` without visible Supplementary/Extended Data wording still requires a manual rendered check.

Static LaTeX `\input`/`\include` text targets are scanned only inside the project root. Missing, unsupported, or outside-root targets become `UNKNOWN`. Generated reports contain absolute input paths, so inspect them for private directory names before sharing.

Only `.tex` and `.latex` sources use LaTeX comment stripping; percent signs in TXT, Markdown, DOCX, and PDF text are preserved.

## Adjacent checks

Run visual figure inspection, statistical reporting review, data-availability
review, and revision-correspondence QA separately. This package does not infer
scientific validity or journal-specific compliance.

See [references/output-contract.md](references/output-contract.md) for JSON fields and finding codes.
