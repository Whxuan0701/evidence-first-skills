import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("validate_all", ROOT / "scripts" / "validate_all.py")
validate_all = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validate_all)


class ValidateAllTests(unittest.TestCase):
    def test_current_skill_package_is_valid(self):
        skill = ROOT / "skills" / "agent-run-postmortem"
        self.assertEqual(validate_all.validate_skill(skill), [])

    def test_missing_required_resource_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "broken-skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: broken-skill\ndescription: Inspect a broken fixture.\n---\n",
                encoding="utf-8",
            )
            errors = validate_all.validate_skill(skill)
            self.assertIn("missing agents/openai.yaml", errors)


if __name__ == "__main__":
    unittest.main()
