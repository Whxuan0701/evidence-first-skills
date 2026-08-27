# Input formats

The CLI accepts one local file and detects its format deterministically.

## Generic JSONL

One JSON object per line. Blank lines are ignored and malformed lines become
parser warnings with their source line. Useful fields are:

| Field | Type | Meaning |
| --- | --- | --- |
| `event_id` | string | Stable caller-provided identifier (otherwise generated). |
| `event_type` or `type` | string | Event category such as `tool_call`, `user_message`, or `final_response`. |
| `timestamp` or `created_at` | ISO string | Event time; invalid values become `null`. |
| `tool_name` or `tool` | string | Tool identity. |
| `status` | string | Status such as `success` or `error`. |
| `input_summary` or `input` | any | Request summary; stored as compact text. |
| `result_summary`, `output`, or `result` | any | Result summary; stored as compact text. |
| `retry_of` | string | Optional prior event identifier. |
| `human_intervention` | boolean | Explicit operator/user intervention marker. |

Only summaries are retained. Values are redacted before the normalized event
model is returned.

## Codex rollout JSONL

Records with recognized Codex `type` values are mapped on a best-effort basis.
Unknown records remain `event_type: unknown` and their redacted record summary
is preserved for review. Adapter-specific fields outside the mapping are not
interpreted.

## Markdown fallback

Files ending in `.md` or `.markdown` are read line by line. A line may begin
with an ISO timestamp followed by `-`, `|`, or `:`, and may then use
`event_type: text`. Other lines become `unknown` events with a redacted result
summary. Markdown is a convenience fallback, not a lossless parser.

## Unsupported

Binary files, empty files, and text formats without JSON objects or a Markdown
extension return exit code `2`. The CLI never executes content from any input.
