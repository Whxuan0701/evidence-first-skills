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

from adapters.claude_code import Adapter as ClaudeAdapter
from adapters.cursor import Adapter as CursorAdapter

normalize_spec = importlib.util.spec_from_file_location(
    "normalize_trace", SCRIPTS / "normalize_trace.py"
)
normalize_module = importlib.util.module_from_spec(normalize_spec)
normalize_spec.loader.exec_module(normalize_module)
normalize_trace = normalize_module.normalize_trace


class ClaudeCursorAdapterTests(unittest.TestCase):
    def test_claude_tool_use_and_result_map_to_tool_events(self):
        result = normalize_trace(FIXTURES / "claude-code-success.jsonl", "claude-code")
        self.assertEqual(result["source"]["platform"], "claude-code")
        self.assertEqual(
            [event["event_type"] for event in result["events"]],
            ["user_message", "tool_call", "tool_output", "final_response"],
        )

    def test_cursor_request_id_is_preserved_as_safe_event_id(self):
        result = normalize_trace(FIXTURES / "cursor-success.json", "cursor")
        self.assertEqual(result["events"][0]["event_id"], "cursor-request-1")
        self.assertEqual(result["source"]["platform"], "cursor")

    def test_unknown_content_block_is_warning_not_tool_call(self):
        result = normalize_trace(FIXTURES / "claude-code-unknown.jsonl", "claude-code")
        self.assertTrue(result["warnings"])
        self.assertNotIn("tool_call", [event["event_type"] for event in result["events"]])
        warning_text = json.dumps(result["warnings"], ensure_ascii=False)
        self.assertNotIn("private-block-value", warning_text)

    def test_claude_secret_is_redacted_by_canonical_normalizer(self):
        result = normalize_trace(FIXTURES / "claude-code-success.jsonl", "claude-code")
        serialized = json.dumps(result["events"], ensure_ascii=False)
        self.assertNotIn("sk-claude-secret-123", serialized)
        self.assertGreaterEqual(result["redaction_counts"]["token"], 1)

    def test_plain_cursor_ui_text_is_rejected(self):
        with self.assertRaises(ValueError):
            normalize_trace(FIXTURES / "cursor-unsupported.json", "cursor")

    def test_claude_adapter_protocol_metadata(self):
        adapter = ClaudeAdapter()
        self.assertEqual(adapter.name, "claude-code")
        self.assertEqual(adapter.version, "1")
        self.assertTrue(adapter.can_parse(
            FIXTURES / "claude-code-success.jsonl",
            (FIXTURES / "claude-code-success.jsonl").read_bytes(),
        ))

    def test_cursor_adapter_protocol_metadata(self):
        adapter = CursorAdapter()
        self.assertEqual(adapter.name, "cursor")
        self.assertEqual(adapter.version, "1")
        self.assertTrue(adapter.can_parse(
            FIXTURES / "cursor-success.json",
            (FIXTURES / "cursor-success.json").read_bytes(),
        ))


if __name__ == "__main__":
    unittest.main()
