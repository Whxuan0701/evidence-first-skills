import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "skills" / "agent-run-postmortem" / "scripts"
FIXTURES = ROOT / "skills" / "agent-run-postmortem" / "tests" / "fixtures"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from adapters.otel_json import Adapter


class OpenTelemetryJsonAdapterTests(unittest.TestCase):
    def setUp(self):
        self.adapter = Adapter()

    def test_otlp_span_maps_trace_and_span_ids(self):
        path = FIXTURES / "otel-traces.json"
        result = self.adapter.parse(path, path.read_bytes())
        self.assertGreaterEqual(len(result.events), 2)
        event = result.events[0]
        self.assertEqual(event["trace_id"], "trace-1")
        self.assertEqual(event["span_id"], "span-1")
        self.assertEqual(event["tool_name"], "rg")
        self.assertEqual(event["event_type"], "tool_call")
        self.assertEqual(event["duration_ms"], 25.0)

    def test_otlp_span_events_are_flattened_with_containing_source_line(self):
        path = FIXTURES / "otel-traces.json"
        result = self.adapter.parse(path, path.read_bytes())
        span_events = [event for event in result.events if event["event_type"] == "tool_output"]
        self.assertEqual(len(span_events), 1)
        self.assertEqual(span_events[0]["source_line"], 1)
        self.assertEqual(span_events[0]["trace_id"], "trace-1")
        self.assertEqual(span_events[0]["span_id"], "span-1")

    def test_otlp_log_record_maps_to_log_event(self):
        path = FIXTURES / "otel-logs.jsonl"
        result = self.adapter.parse(path, path.read_bytes())
        self.assertEqual(result.events[0]["event_type"], "log")
        self.assertEqual(result.events[0]["trace_id"], "trace-log-1")
        self.assertEqual(result.events[0]["span_id"], "span-log-1")
        self.assertEqual(result.events[0]["status"], "error")
        self.assertEqual(result.events[0]["source_line"], 1)

    def test_otlp_unknown_attribute_warns_without_value_leakage(self):
        path = FIXTURES / "otel-unsupported.json"
        result = self.adapter.parse(path, path.read_bytes())
        combined = json.dumps({"events": result.events, "warnings": result.warnings}, sort_keys=True)
        self.assertIn("custom.secret", combined)
        self.assertNotIn("fake-secret-value", combined)
        self.assertTrue(any("attributes" in str(warning.get("location", "")) for warning in result.warnings))

    def test_can_parse_only_otlp_request_shapes(self):
        trace_path = FIXTURES / "otel-traces.json"
        logs_path = FIXTURES / "otel-logs.jsonl"
        unsupported_path = FIXTURES / "otel-unsupported.json"
        self.assertTrue(self.adapter.can_parse(trace_path, trace_path.read_bytes()))
        self.assertTrue(self.adapter.can_parse(logs_path, logs_path.read_bytes()))
        self.assertTrue(self.adapter.can_parse(unsupported_path, unsupported_path.read_bytes()))
        self.assertFalse(self.adapter.can_parse(Path("trace.pb"), b"\x00\x01\x02protobuf"))

    def test_unsupported_top_level_and_empty_requests_fail_closed(self):
        with self.assertRaises(ValueError):
            self.adapter.parse(Path("unsupported.json"), b'{"resourceMetrics": []}')
        with self.assertRaises(ValueError):
            self.adapter.parse(Path("empty.json"), b'{"resourceSpans": []}')

    def test_auto_rejects_unsupported_otlp_signal_family(self):
        normalize_path = SCRIPTS / "normalize_trace.py"
        import importlib.util
        spec = importlib.util.spec_from_file_location("normalize_trace_otlp_boundary", normalize_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metrics.json"
            path.write_text('{"resourceMetrics": []}', encoding="utf-8")
            with self.assertRaises(ValueError):
                module.normalize_trace(path, "auto")

    def test_normalize_trace_emits_otel_platform_metadata(self):
        # This integration assertion becomes green when the controller registers the adapter.
        normalize_path = SCRIPTS / "normalize_trace.py"
        import importlib.util

        spec = importlib.util.spec_from_file_location("normalize_trace_for_otel", normalize_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        normalized = module.normalize_trace(FIXTURES / "otel-traces.json", "otel-json")
        self.assertEqual(normalized["source"]["platform"], "otel-json")
        self.assertEqual(normalized["events"][0]["trace_id"], "trace-1")


if __name__ == "__main__":
    unittest.main()
