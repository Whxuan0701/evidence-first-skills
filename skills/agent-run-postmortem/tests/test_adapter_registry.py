import importlib.util
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "skills" / "agent-run-postmortem" / "scripts"
FIXTURES = ROOT / "skills" / "agent-run-postmortem" / "tests" / "fixtures"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

try:
    from adapters import adapter_registry
except ModuleNotFoundError:
    adapter_registry = None

normalize_spec = importlib.util.spec_from_file_location(
    "normalize_trace", SCRIPTS / "normalize_trace.py"
)
normalize_module = importlib.util.module_from_spec(normalize_spec)
normalize_spec.loader.exec_module(normalize_module)

analyze_spec = importlib.util.spec_from_file_location(
    "analyze_run", SCRIPTS / "analyze_run.py"
)
analyze_module = importlib.util.module_from_spec(analyze_spec)
analyze_spec.loader.exec_module(analyze_module)

normalize_trace = normalize_module.normalize_trace
analyze_events = analyze_module.analyze_events


class AdapterRegistryTests(unittest.TestCase):
    def test_registry_has_four_platform_adapters_and_fallbacks(self):
        self.assertIsNotNone(adapter_registry, "adapter registry is not available")
        names = [adapter.name for adapter in adapter_registry()]
        self.assertEqual(
            names,
            ["codex", "claude-code", "cursor", "otel-json", "generic-jsonl", "markdown"],
        )

    def test_canonical_event_adds_nullable_v2_fields(self):
        result = normalize_trace(FIXTURES / "generic-run.jsonl")
        self.assertEqual(result["schema_version"], "2")
        self.assertEqual(result["source"]["platform"], "generic")
        self.assertIn("adapter_version", result["source"])
        self.assertTrue(
            {"platform", "actor", "trace_id", "span_id"}.issubset(result["events"][0])
        )

    def test_v1_trace_remains_accepted_by_analyzer(self):
        analysis = analyze_events({"schema_version": "1", "events": [], "warnings": []})
        self.assertEqual(analysis["signals"], [])


if __name__ == "__main__":
    unittest.main()
