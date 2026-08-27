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


if __name__ == "__main__":
    unittest.main()
