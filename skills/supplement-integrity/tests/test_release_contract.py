import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


class ReleaseContractTests(unittest.TestCase):
    def test_root_readmes_and_ci_publish_the_skill(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        readme_zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8")

        self.assertIn("supplement-integrity", readme)
        self.assertIn("supplement-integrity", readme_zh)
        self.assertIn("skills/supplement-integrity/tests", workflow)

    def test_metadata_uses_the_repository_skill_name(self):
        skill_dir = ROOT / "skills" / "supplement-integrity"
        skill = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        interface = (skill_dir / "agents/openai.yaml").read_text(encoding="utf-8")

        self.assertIn("name: supplement-integrity", skill)
        self.assertIn("$supplement-integrity", interface)
        self.assertNotIn("nature-supplement-integrity", skill + interface)

    def test_docs_cover_fail_closed_cli_and_new_boundary_contract(self):
        skill_dir = ROOT / "skills" / "supplement-integrity"
        documents = [
            (ROOT / "README.md").read_text(encoding="utf-8"),
            (ROOT / "README.zh-CN.md").read_text(encoding="utf-8"),
            (skill_dir / "SKILL.md").read_text(encoding="utf-8"),
            (skill_dir / "README.md").read_text(encoding="utf-8"),
            (skill_dir / "README.zh-CN.md").read_text(encoding="utf-8"),
        ]
        combined = "\n".join(documents)
        self.assertIn("--fail-on-unknown", combined)
        self.assertIn("--fail-on-blocking", combined)
        self.assertIn("--force", combined)
        self.assertIn("S1.png", combined)
        self.assertIn("multi-line", combined)
        self.assertIn("source excerpts", combined)
        self.assertIn("never commit real reports", combined)
        self.assertIn("脱敏", combined)
        self.assertIn("Compound filenames", combined)
        self.assertIn("复合文件名", combined)

        contract = (skill_dir / "references/output-contract.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("EMPTY_SUPPLEMENT_FILE", contract)
        self.assertIn("UNREADABLE_SUPPLEMENT_FILE", contract)
        self.assertIn("UNREADABLE_MANUSCRIPT_FILE", contract)
        self.assertIn("--fail-on-unknown", contract)
        self.assertIn("--force", contract)


if __name__ == "__main__":
    unittest.main()
