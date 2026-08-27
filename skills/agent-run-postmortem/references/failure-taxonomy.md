# Failure taxonomy

Signals are deterministic indicators, not causal diagnoses. Each output signal
must cite one or more normalized `event_id` values.

| Category | Detection rule | False-positive boundary | Allowed wording |
| --- | --- | --- | --- |
| `tool_failure` | A tool event has `status=error`. | A missing or adapter-specific status is unknown, not failure. | "Tool event reported an error." |
| `permission_block` | A tool result summary contains `permission denied`, `not authorized`, or `approval required`. | Phrase matching does not prove which identity or policy caused it. | "Result reported a permission or approval block." |
| `external_dependency_failure` | An error result mentions timeout, DNS, connection refusal, rate limit, or upstream unavailability. | The phrase identifies an observed dependency symptom only. | "Error explicitly reported an external dependency failure." |
| `ineffective_retry` | At least three adjacent failed tool calls share tool name and non-empty input summary. | A later success is outside the failed group; no claim is made about intent or cost. | "Equivalent adjacent failed calls were ineffective." |
| `human_intervention` | A marked human/user event occurs after a failed tool event and before completion. | Presence of an intervention does not prove the human fixed the system. | "Human or user intervention occurred before completion." |
| `missing_verification` | Completion follows a mutating tool name, with no later bounded test/check/status/verification token. | Heuristic mutation and verification names may miss adapter-specific terminology. | "Completion followed mutation without a subsequent verification event." |

Completion modes are `autonomous_success`, `autonomous_failure`,
`human_assisted`, or `incomplete`. Never call `human_assisted` autonomous
success, and never emit a singular `root_cause` from these signals.
