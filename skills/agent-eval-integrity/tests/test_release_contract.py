from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SKILL_DIR = ROOT / "skills" / "agent-eval-integrity"


class ReleaseContractTests(unittest.TestCase):
    def test_package_resources_and_manifest_are_complete(self) -> None:
        required = [
            "SKILL.md",
            "README.md",
            "README.zh-CN.md",
            "agents/openai.yaml",
            "manifest.yaml",
            "references/input-schema.md",
            "references/output-contract.md",
            "scripts/audit_eval_integrity.py",
            "evals/evals.json",
        ]
        for relative in required:
            self.assertTrue((SKILL_DIR / relative).is_file(), relative)
        self.assertTrue((SKILL_DIR / "tests").is_dir())
        manifest = (SKILL_DIR / "manifest.yaml").read_text(encoding="utf-8")
        self.assertIn("required_files:", manifest)
        self.assertIn("required_directories:", manifest)

    def test_skill_metadata_uses_discriminating_invocation(self) -> None:
        skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        interface = (SKILL_DIR / "agents" / "openai.yaml").read_text(encoding="utf-8")

        self.assertIn("name: agent-eval-integrity", skill)
        self.assertIn("Use when", skill)
        self.assertIn("$agent-eval-integrity", interface)
        self.assertNotIn("supplement-integrity", skill + interface)

    def test_docs_state_integrity_boundaries_and_fail_closed_controls(self) -> None:
        documents = [
            (ROOT / "README.md").read_text(encoding="utf-8"),
            (ROOT / "README.zh-CN.md").read_text(encoding="utf-8"),
            (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8"),
            (SKILL_DIR / "README.md").read_text(encoding="utf-8"),
            (SKILL_DIR / "README.zh-CN.md").read_text(encoding="utf-8"),
            (SKILL_DIR / "references" / "output-contract.md").read_text(encoding="utf-8"),
        ]
        combined = "\n".join(documents)
        for term in (
            "--timeout-policy",
            "--fail-on-unknown",
            "--fail-on-blocking",
            "--force",
            "censored",
            "autonomous",
            "denominator",
            "source_line",
            "condition drift",
            "never execute",
        ):
            self.assertIn(term, combined.lower(), term)

    def test_root_readmes_and_ci_expose_the_new_skill(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        readme_zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")

        self.assertIn("agent-eval-integrity", readme)
        self.assertIn("agent-eval-integrity", readme_zh)
        self.assertIn("skills/agent-eval-integrity/tests", workflow)

    def test_eval_cases_are_machine_readable_and_do_not_contain_real_inputs(self) -> None:
        cases = json.loads((SKILL_DIR / "evals" / "evals.json").read_text(encoding="utf-8"))
        self.assertIsInstance(cases, list)
        self.assertGreaterEqual(len(cases), 2)
        serialized = json.dumps(cases, ensure_ascii=False)
        self.assertNotIn("/Users/", serialized)
        self.assertNotIn("Bearer ", serialized)

    def test_repository_validator_accepts_the_manifest_contract(self) -> None:
        validator_path = ROOT / "scripts" / "validate_all.py"
        spec = importlib.util.spec_from_file_location("validate_all_eval", validator_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader if spec else None)
        validator = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(validator)

        self.assertEqual(validator.validate_skill(SKILL_DIR), [])


if __name__ == "__main__":
    unittest.main()
