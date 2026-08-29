# Input Schema

The auditor accepts a UTF-8 `.jsonl` file with one episode object per line, or
a `.json` file containing an episode object, a list of objects, or an object
with an `episodes`, `records`, `results`, or `items` list. An optional
`metadata.conditions` object supplies run-wide condition values.

JSON integers longer than 4,096 decimal digits are rejected as invalid input.
Duration values must also fit a finite, non-negative floating-point number.

## Episode fields

The most useful portable fields are:

| Purpose | Preferred field | Accepted aliases |
| --- | --- | --- |
| logical identity | `episode_id` | `episodeId`, `id`, `case_id` |
| eligibility | `eligible` | `sample_eligible`, `included`, `include` |
| outcome | `success` (boolean) | `outcome`, `result`, `status`, `state` |
| intervention | `human_intervention` | `assisted`, `human_assisted`, `autonomous` (inverse) |
| duration | `duration_ms` | `latency_ms`, `elapsed_ms` |
| retry | `retry_of`, `attempt` | camel-case equivalents |

Boolean `success` is the least ambiguous outcome. Conventional status words
such as `passed`, `failed`, and `timeout` are accepted as inferred evidence;
declare them in a spec when the result will support a formal claim.

## Optional specification

The spec is JSON, for example:

```json
{
  "benchmark": "tool-use-v1",
  "success": {"field": "status", "values": ["passed"]},
  "failure": {"field": "status", "values": ["failed", "error"]},
  "timeout": {"field": "status", "values": ["timeout"]},
  "timeout_policy": "failure",
  "condition_fields": ["model", "prompt_version", "dataset_version", "seed"],
  "required_condition_fields": ["model", "prompt_version", "dataset_version"]
}
```

`timeout_policy` is `require`, `failure`, `exclude`, or `censored`. `require`
is the default and withholds rates when a timeout is present. `failure` puts a
timeout in the failure count; `exclude` removes it from the rate denominator;
`censored` does the same while retaining the censored count and duration scope.

Condition fields are compared by a stable SHA-256 fingerprint. Values are not
copied into the report. Use `required_condition_fields` when a missing field
must block a claim. Do not put secrets or private prompts in the spec.
