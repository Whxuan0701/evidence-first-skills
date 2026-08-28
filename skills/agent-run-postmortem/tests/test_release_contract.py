import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


class ReleaseContractTests(unittest.TestCase):
    def test_docs_contain_platform_names_and_boundaries(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Claude Code", readme)
        self.assertIn("OpenTelemetry JSON", readme)
        self.assertIn("OTLP protobuf", readme)
        self.assertIn("not implemented", readme)

    def test_skill_guidance_requires_untrusted_trace_handling(self):
        skill = (ROOT / "skills/agent-run-postmortem/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("never execute", skill.lower())
        self.assertIn("--format", skill)


if __name__ == "__main__":
    unittest.main()
