import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "skills" / "agent-run-postmortem" / "tests" / "fixtures"
SPEC = importlib.util.spec_from_file_location(
    "normalize_trace", ROOT / "skills" / "agent-run-postmortem" / "scripts" / "normalize_trace.py"
)
normalize_trace_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(normalize_trace_module)
detect_format = normalize_trace_module.detect_format
normalize_trace = normalize_trace_module.normalize_trace
redact_text = normalize_trace_module.redact_text


class NormalizeTraceTests(unittest.TestCase):
    def test_detects_codex_rollout(self):
        self.assertEqual(detect_format(FIXTURES / "codex-success.jsonl"), "codex-jsonl")

    def test_detects_generic_inputs(self):
        self.assertEqual(detect_format(FIXTURES / "generic-run.jsonl"), "generic-jsonl")
        self.assertEqual(detect_format(FIXTURES / "generic-run.md"), "generic-markdown")

    def test_malformed_line_is_a_warning_not_a_fatal_error(self):
        result = normalize_trace(FIXTURES / "codex-malformed.jsonl")
        self.assertGreaterEqual(len(result["events"]), 2)
        self.assertEqual(result["warnings"][0]["source_line"], 2)

    def test_redacts_before_events_are_returned(self):
        value = "Bearer sk-test-1234567890 person@example.test /Users/example/project"
        redacted, categories = redact_text(value)
        self.assertNotIn("sk-test", redacted)
        self.assertNotIn("person@example.test", redacted)
        self.assertNotIn("/Users/example", redacted)
        self.assertEqual(set(categories), {"token", "email", "user_path"})

    def test_missing_timestamp_remains_none(self):
        result = normalize_trace(FIXTURES / "generic-run.md")
        self.assertIsNone(result["events"][-1]["timestamp"])

    def test_result_and_event_contract_is_stable(self):
        result = normalize_trace(FIXTURES / "generic-run.jsonl")
        self.assertEqual(set(result), {"schema_version", "source", "warnings", "redaction_counts", "events"})
        self.assertEqual(result["source"]["format"], "generic-jsonl")
        expected = {
            "event_id", "sequence", "source_line", "timestamp", "event_type", "tool_name",
            "status", "duration_ms", "input_summary", "result_summary", "retry_of",
            "human_intervention", "redactions",
        }
        self.assertTrue(expected.issubset(result["events"][0]))
        self.assertGreater(result["redaction_counts"]["token"], 0)


if __name__ == "__main__":
    unittest.main()
