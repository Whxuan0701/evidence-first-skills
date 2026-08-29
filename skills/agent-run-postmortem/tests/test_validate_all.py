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

    def test_manifest_allows_skill_specific_required_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "manifest-driven"
            (skill / "agents").mkdir(parents=True)
            (skill / "tests").mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-driven\ndescription: Validate a declared package.\n---\n",
                encoding="utf-8",
            )
            (skill / "agents" / "openai.yaml").write_text("interface: {}\n", encoding="utf-8")
            (skill / "manifest.yaml").write_text(
                "required_paths:\n"
                "  - SKILL.md\n"
                "  - agents/openai.yaml\n"
                "  - tests\n",
                encoding="utf-8",
            )

            self.assertEqual(validate_all.validate_skill(skill), [])

    def test_manifest_reports_missing_resources_and_wrong_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "manifest-shape"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-shape\ndescription: Validate package shape.\n---\n",
                encoding="utf-8",
            )
            (skill / "manifest.yaml").write_text(
                "required_files:\n"
                "  - missing.py\n"
                "required_directories:\n"
                "  - tests\n",
                encoding="utf-8",
            )
            (skill / "tests").write_text("not a directory", encoding="utf-8")

            errors = validate_all.validate_skill(skill)
            self.assertIn("missing missing.py", errors)
            self.assertIn("tests is not a directory", errors)

    def test_manifest_rejects_paths_outside_the_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "manifest-boundary"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-boundary\ndescription: Check path safety.\n---\n",
                encoding="utf-8",
            )
            (skill / "manifest.yaml").write_text(
                "required_files:\n  - ../outside.txt\n",
                encoding="utf-8",
            )

            errors = validate_all.validate_skill(skill)
            self.assertTrue(any("not safely relative" in error for error in errors))

    def test_manifest_rejects_windows_absolute_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "manifest-windows-boundary"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-windows-boundary\ndescription: Check Windows paths.\n---\n",
                encoding="utf-8",
            )
            (skill / "manifest.yaml").write_text(
                "required_files:\n  - C:/outside.txt\n",
                encoding="utf-8",
            )

            errors = validate_all.validate_skill(skill)

            self.assertTrue(any("not safely relative" in error for error in errors))

    def test_manifest_rejects_dot_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "manifest-dot-boundary"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-dot-boundary\ndescription: Check dot paths.\n---\n",
                encoding="utf-8",
            )
            (skill / "manifest.yaml").write_text(
                "required_files:\n  - ./payload.txt\n",
                encoding="utf-8",
            )

            errors = validate_all.validate_skill(skill)

            self.assertTrue(any("not safely relative" in error for error in errors))

    def test_manifest_rejects_required_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "manifest-symlink-boundary"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-symlink-boundary\ndescription: Check package links.\n---\n",
                encoding="utf-8",
            )
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            try:
                (skill / "payload.txt").symlink_to(outside)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            (skill / "manifest.yaml").write_text(
                "required_files:\n  - payload.txt\n",
                encoding="utf-8",
            )

            errors = validate_all.validate_skill(skill)

            self.assertTrue(any("symlink" in error for error in errors))

    def test_manifest_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "manifest-file-symlink"
            skill.mkdir()
            (skill / "SKILL.md").write_text(
                "---\nname: manifest-file-symlink\ndescription: Check manifest links.\n---\n",
                encoding="utf-8",
            )
            outside = root / "outside-manifest.yaml"
            outside.write_text("required_files:\n  - SKILL.md\n", encoding="utf-8")
            try:
                (skill / "manifest.yaml").symlink_to(outside)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")

            errors = validate_all.validate_skill(skill)

            self.assertTrue(any("manifest.yaml" in error and "symlink" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
