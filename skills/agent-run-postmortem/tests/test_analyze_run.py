import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "skills" / "agent-run-postmortem" / "tests" / "fixtures"

normalize_spec = importlib.util.spec_from_file_location(
    "normalize_trace", ROOT / "skills" / "agent-run-postmortem" / "scripts" / "normalize_trace.py"
)
normalize_module = importlib.util.module_from_spec(normalize_spec)
normalize_spec.loader.exec_module(normalize_module)

analyze_spec = importlib.util.spec_from_file_location(
    "analyze_run", ROOT / "skills" / "agent-run-postmortem" / "scripts" / "analyze_run.py"
)
analyze_module = importlib.util.module_from_spec(analyze_spec)
analyze_spec.loader.exec_module(analyze_module)

normalize_trace = normalize_module.normalize_trace
analyze_events = analyze_module.analyze_events


class AnalyzeRunTests(unittest.TestCase):
    @staticmethod
    def trace(*events):
        return {"events": list(events), "warnings": []}

    @staticmethod
    def event(event_id, event_type, **values):
        event = {
            "event_id": event_id,
            "event_type": event_type,
            "tool_name": None,
            "status": None,
            "input_summary": "",
            "result_summary": "",
            "human_intervention": False,
        }
        event.update(values)
        return event

    def test_failed_tool_is_an_observed_signal(self):
        analysis = analyze_events(normalize_trace(FIXTURES / "retry-failure.jsonl"))
        signal = next(item for item in analysis["signals"] if item["category"] == "tool_failure")
        self.assertEqual(signal["classification"], "observed")
        self.assertTrue(signal["evidence_event_ids"])

    def test_three_equivalent_calls_are_an_ineffective_retry(self):
        analysis = analyze_events(normalize_trace(FIXTURES / "retry-failure.jsonl"))
        categories = {item["category"] for item in analysis["signals"]}
        self.assertIn("ineffective_retry", categories)

    def test_human_intervention_is_not_autonomous_success(self):
        analysis = analyze_events(normalize_trace(FIXTURES / "human-intervention.jsonl"))
        self.assertEqual(analysis["summary"]["completion_mode"], "human_assisted")

    def test_no_evidence_produces_unknown_not_causal_claim(self):
        analysis = analyze_events({"events": [], "warnings": []})
        self.assertEqual(analysis["signals"], [])
        self.assertIn("No usable events", analysis["unknowns"][0])

    def test_completion_mode_distinguishes_success_failure_assistance_and_incomplete(self):
        autonomous_success = analyze_events(self.trace(
            self.event("success", "final_response", status="success")
        ))
        autonomous_failure = analyze_events(self.trace(
            self.event("failure", "final_response", status="error")
        ))
        human_assisted = analyze_events(self.trace(
            self.event("error", "tool_call", tool_name="publish", status="error"),
            self.event("human", "user_message"),
            self.event("done", "final_response", status="success"),
        ))
        incomplete = analyze_events(self.trace(
            self.event("working", "tool_call", tool_name="inspect", status="success")
        ))
        self.assertEqual(autonomous_success["summary"]["completion_mode"], "autonomous_success")
        self.assertEqual(autonomous_failure["summary"]["completion_mode"], "autonomous_failure")
        self.assertEqual(human_assisted["summary"]["completion_mode"], "human_assisted")
        self.assertEqual(incomplete["summary"]["completion_mode"], "incomplete")

    def test_permission_block_is_detected_regardless_of_status(self):
        analysis = analyze_events(self.trace(
            self.event("permission", "tool_output", tool_name="publish", status="success",
                        result_summary="permission denied by policy")
        ))
        self.assertIn("permission_block", {item["category"] for item in analysis["signals"]})

    def test_retry_group_excludes_later_success(self):
        analysis = analyze_events(self.trace(
            self.event("retry-1", "tool_call", tool_name="deploy", status="error", input_summary="v1"),
            self.event("retry-2", "tool_call", tool_name="deploy", status="error", input_summary="v1"),
            self.event("retry-3", "tool_call", tool_name="deploy", status="error", input_summary="v1"),
            self.event("success", "tool_output", tool_name="deploy", status="success", input_summary="v1"),
        ))
        retry = next(item for item in analysis["signals"] if item["category"] == "ineffective_retry")
        self.assertEqual(retry["evidence_event_ids"], ["retry-1", "retry-2", "retry-3"])
        self.assertNotIn("success", retry["evidence_event_ids"])

    def test_success_before_failures_does_not_form_ineffective_retry(self):
        analysis = analyze_events(self.trace(
            self.event("success", "tool_output", tool_name="deploy", status="success", input_summary="v1"),
            self.event("retry-1", "tool_call", tool_name="deploy", status="error", input_summary="v1"),
            self.event("retry-2", "tool_call", tool_name="deploy", status="error", input_summary="v1"),
        ))
        self.assertNotIn("ineffective_retry", {item["category"] for item in analysis["signals"]})

    def test_empty_input_does_not_form_ineffective_retry(self):
        analysis = analyze_events(self.trace(
            self.event("retry-1", "tool_call", tool_name="deploy", status="error"),
            self.event("retry-2", "tool_call", tool_name="deploy", status="error"),
            self.event("retry-3", "tool_call", tool_name="deploy", status="error"),
        ))
        self.assertNotIn("ineffective_retry", {item["category"] for item in analysis["signals"]})

    def test_missing_verification_uses_last_mutating_tool(self):
        analysis = analyze_events(self.trace(
            self.event("first", "tool_call", tool_name="apply_patch", status="success", input_summary="one"),
            self.event("check-first", "tool_output", tool_name="test", status="success",
                        result_summary="tests passed"),
            self.event("last", "tool_call", tool_name="publish", status="success", input_summary="two"),
            self.event("done", "final_response", status="success"),
        ))
        missing = next(item for item in analysis["signals"] if item["category"] == "missing_verification")
        self.assertEqual(missing["evidence_event_ids"], ["last", "done"])

    def test_latest_does_not_count_as_verification(self):
        analysis = analyze_events(self.trace(
            self.event("mutate", "tool_call", tool_name="apply_patch", status="success"),
            self.event("latest", "assistant_commentary", result_summary="Here is the latest update."),
            self.event("done", "final_response", status="success"),
        ))
        self.assertIn("missing_verification", {item["category"] for item in analysis["signals"]})

    def test_upstream_unavailability_is_an_external_dependency_failure(self):
        analysis = analyze_events(self.trace(
            self.event("dependency", "tool_output", tool_name="fetch", status="error",
                        result_summary="upstream unavailability prevented the request")
        ))
        self.assertIn("external_dependency_failure", {item["category"] for item in analysis["signals"]})

    def test_signal_schema_and_evidence_ids(self):
        trace = self.trace(
            self.event("failed", "tool_output", tool_name="publish", status="error",
                        result_summary="permission denied; upstream unavailability"),
            self.event("done", "final_response", status="error"),
        )
        required = {"signal_id", "category", "severity", "classification", "summary", "evidence_event_ids"}
        event_ids = {event["event_id"] for event in trace["events"]}
        analysis = analyze_events(trace)
        for signal in analysis["signals"]:
            self.assertTrue(required.issubset(signal))
            self.assertIn(signal["severity"], {"info", "warning", "error"})
            self.assertTrue(signal["evidence_event_ids"])
            self.assertTrue(all(isinstance(event_id, str) for event_id in signal["evidence_event_ids"]))
            self.assertTrue(set(signal["evidence_event_ids"]).issubset(event_ids))
        self.assertNotIn("root_cause", analysis)


if __name__ == "__main__":
    unittest.main()
