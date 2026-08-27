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

    def test_required_files_are_files_and_tests_is_a_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "shape-check"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: shape-check\ndescription: Check package shape.\n---\n",
                encoding="utf-8",
            )
            for relative in validate_all.REQUIRED_PATHS[1:-1]:
                path = skill / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("", encoding="utf-8")
            (skill / "tests").mkdir()

            (skill / "agents" / "openai.yaml").unlink()
            (skill / "agents" / "openai.yaml").mkdir()
            (skill / "tests").rmdir()
            (skill / "tests").write_text("", encoding="utf-8")

            errors = validate_all.validate_skill(skill)
            self.assertIn("agents/openai.yaml is not a file", errors)
            self.assertIn("tests is not a directory", errors)

    def test_invalid_utf8_skill_is_reported_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "invalid-encoding"
            skill.mkdir()
            (skill / "SKILL.md").write_bytes(b"---\nname: invalid-encoding\ndescription: \xff\n---\n")
            errors = validate_all.validate_skill(skill)
            self.assertIn("SKILL.md is not valid UTF-8", errors)


if __name__ == "__main__":
    unittest.main()
