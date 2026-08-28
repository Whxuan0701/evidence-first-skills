# Task 3 Report: Claude Code And Cursor Adapters

## Scope

- Added offline Claude Code JSON/JSONL transcript adapter.
- Added offline Cursor structured agent/debug JSON/JSONL adapter.
- Added success, unknown-block, and unsupported-shape fixtures.
- Added focused adapter and normalization tests.

## Mapping

Claude records use explicit message roles and content block types. `tool_use`
and `tool_call` become `tool_call`; `tool_result` and `tool_output` become
`tool_output`; user text becomes `user_message`; assistant text becomes
`final_response` only when an explicit completion marker (`is_final`,
`completed`, or terminal stop reason) is present. Unknown blocks produce a
warning containing only their type name.

Cursor parsing requires structured export markers plus request/event/message or
tool arrays. Request IDs are used as event IDs when no more specific ID exists.
Plain UI text and records without an explicit event/role mapping are rejected
or warned; no free-text tool inference is performed.

## Validation

- RED confirmed before implementation: focused tests failed because the
  adapters did not exist.
- Adapter-local fixture smoke tests: pass.
- Python compilation: pass.
- `git diff --check`: pass.
- Full normalization tests require Task 1 registry integration, which is
  intentionally outside this task and was left untouched.

## Commit

See the Task 3 commit for the exact file set.
