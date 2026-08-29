## Contents

- [Report envelope](#report-envelope)
- [Status meanings](#status-meanings)
- [Finding codes](#finding-codes)
- [Interpretation](#interpretation)

## Report envelope

The JSON report uses `schema_version: "1.0"` and contains:

| Field | Meaning |
|---|---|
| `manuscript` | Absolute path, SHA-256, and text-readability state for the root manuscript file. |
| `supplement_dir` | Directory inventoried by the audit. |
| `references` | Every visible Supplementary/Extended Data label and source line detected in the manuscript. |
| `files` | Relative supplement path, byte size, SHA-256, inferred labels, readability state, and whether the file is an aggregate container. |
| `captions` | Text-extractable caption candidates with normalized text and numeric signatures. |
| `findings` | Structured `{code, status, message, evidence}` records. |
| `summary` | Overall status, per-status counts, reference occurrence and unique-label counts, and file/caption counts. |

The `manuscript.path` and `supplement_dir` fields are absolute paths. Treat
generated reports as potentially sensitive build artifacts and review or
redact local directory names before sharing them.
Reports can also include source excerpts, caption text, and filenames from the
input package. Redact private material before sharing; never commit a real
report from a private manuscript to a public repository.

## Status meanings

- `BLOCKING`: resolve before treating the package as submission-ready.
- `WARNING`: inspect against the rendered manuscript and author source.
- `INFO`: an audit fact, such as a recorded hash manifest.
- `UNKNOWN`: the checker could not establish the fact because an input or extraction route was unavailable.

Overall status is `BLOCKING` when any blocking finding exists, then `UNKNOWN`, then `REVIEW` for warnings, otherwise `PASS`.

## Finding codes

| Code | Default status | Meaning |
|---|---|---|
| `MISSING_REFERENCED_ITEM` | `BLOCKING` | A visible manuscript label has no matching inferred file. |
| `DUPLICATE_ITEM_FILE` | `BLOCKING` | Multiple files resolve to one canonical label. |
| `REFERENCED_ITEM_IN_AGGREGATE_CONTAINER` | `UNKNOWN` | A cited label may be inside an unreadable or unlabeled aggregate supplement file. |
| `ORPHAN_SUPPLEMENT_FILE` | `WARNING` | A labeled file is not cited in the manuscript. |
| `REFERENCE_NUMBER_GAP` | `WARNING` | Visible reference numbers skip an internal item. |
| `FILE_NUMBER_GAP` | `WARNING` | Inferred file labels skip an internal item. |
| `DUPLICATE_CAPTION` | `WARNING` | Normalized caption text is attached to different labels. |
| `CAPTION_NUMERIC_MISMATCH` | `WARNING` | Numeric candidates differ for one label across text sources. |
| `EMPTY_SUPPLEMENT_FILE` | `BLOCKING` or `UNKNOWN` | An empty supplement file has an inferred label or aggregate role (`BLOCKING`), or is otherwise unlabelled (`UNKNOWN`). |
| `UNREADABLE_SUPPLEMENT_FILE` | `UNKNOWN` | A supplement file could not be read for hashing; its integrity is unverified. |
| `UNREADABLE_MANUSCRIPT_FILE` | `UNKNOWN` | The manuscript could not be read for hashing; its integrity is unverified. |
| `UNREADABLE_*` / `UNLABELED_*` | `UNKNOWN` | A reliable mapping or text check was not possible. `UNREADABLE_AGGREGATE_CONTAINER` is used for one-file supplement packages. |
| `UNRESOLVED_LATEX_INCLUDE` | `UNKNOWN` | A static `\input`/`\include` target is missing, unsupported, unreadable, or outside the manuscript/supplement project root; source coverage is incomplete. |
| `NO_SUPPLEMENT_REFERENCES` | `UNKNOWN` | No visible Supplementary/Extended Data label was found; implicit LaTeX references still need manual review. |
| `HASH_MANIFEST_RECORDED` | `INFO` | SHA-256 hashing was attempted for the inventoried files; the message reports how many succeeded. |

## Interpretation

The checker is deliberately conservative. A file can be present and hashed while still being `UNKNOWN` for caption or numeric inspection. Conversely, an orphan warning can be intentional when the journal permits an unreferenced methods or source-data file; record the author decision rather than deleting it automatically.

## CLI and write contract

- `--fail-on-blocking` returns exit status 1 when at least one `BLOCKING`
  finding exists.
- `--fail-on-unknown` returns exit status 1 when at least one `UNKNOWN`
  finding exists. Use both flags for a fail-closed gate; without the flag,
  `UNKNOWN` still remains visible in the report and is not a pass.
- Report targets are `supplement-integrity.json` and
  `supplement-integrity.md`. Existing targets are not overwritten unless
  `--force` is supplied; symlink targets and a target equal to the manuscript
  are always rejected.
- The output directory must be outside the supplement directory. Static
  LaTeX includes are read only after their resolved path is proven to remain
  inside the relevant project root.
