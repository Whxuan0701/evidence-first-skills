import importlib.util
import json
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "skills" / "agent-run-postmortem" / "scripts"
FIXTURES = ROOT / "skills" / "agent-run-postmortem" / "tests" / "fixtures"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from adapters import adapter_registry
from adapters.base import PlaceholderAdapter


class MigratedAdapterTests(unittest.TestCase):
    def test_registry_uses_real_adapters_for_task_two_formats(self):
        by_name = {adapter.name: adapter for adapter in adapter_registry()}
        self.assertNotIsInstance(by_name["codex"], PlaceholderAdapter)
        self.assertNotIsInstance(by_name["generic-jsonl"], PlaceholderAdapter)
        self.assertNotIsInstance(by_name["markdown"], PlaceholderAdapter)

    def test_codex_adapter_preserves_unknown_record_as_safe_internal_mapping(self):
        adapter = next(item for item in adapter_registry() if item.name == "codex")
        raw = (FIXTURES / "codex-success.jsonl").read_bytes()
        result = adapter.parse(FIXTURES / "codex-success.jsonl", raw)
        self.assertEqual(result.events[1]["event_type"], "assistant_commentary")
        self.assertEqual(result.events[1]["result_summary"], "I will inspect the repository.")
        self.assertEqual(result.events[2]["tool_name"], "rg")

    def test_generic_adapter_requires_at_least_one_json_object(self):
        adapter = next(item for item in adapter_registry() if item.name == "generic-jsonl")
        raw = b"not json\n"
        self.assertFalse(adapter.can_parse(Path("trace.log"), raw))
        with self.assertRaises(ValueError):
            adapter.parse(Path("trace.log"), raw)

    def test_markdown_adapter_keeps_source_line_and_timestamp(self):
        adapter = next(item for item in adapter_registry() if item.name == "markdown")
        path = FIXTURES / "generic-run.md"
        result = adapter.parse(path, path.read_bytes())
        self.assertEqual(result.events[0]["source_line"], 1)
        self.assertEqual(result.events[0]["timestamp"], "2026-08-27T09:20:00Z")
        self.assertEqual(result.events[0]["event_type"], "tool_call")

    def test_each_adapter_exposes_protocol_metadata(self):
        for adapter in adapter_registry():
            self.assertIsInstance(adapter.name, str)
            self.assertIsInstance(adapter.version, str)
            self.assertTrue(hasattr(adapter, "can_parse"))
            self.assertTrue(hasattr(adapter, "parse"))


if __name__ == "__main__":
    unittest.main()
