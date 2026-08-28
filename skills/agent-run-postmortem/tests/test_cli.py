import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
ANALYZE = ROOT / "skills/agent-run-postmortem/scripts/analyze_run.py"
FIXTURE = Path(__file__).parent / "fixtures/retry-failure.jsonl"


def run_cli(input_path: Path, output_dir: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ANALYZE), str(input_path), "--output-dir", str(output_dir), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


class CliTests(unittest.TestCase):
    def test_cli_writes_all_redacted_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_cli(FIXTURE, Path(tmp))
            self.assertEqual(result.returncode, 0, result.stderr)
            names = {path.name for path in Path(tmp).iterdir()}
            self.assertEqual(
                names,
                {"postmortem.md", "timeline.json", "regression-cases.yaml", "redaction-report.json"},
            )
            combined = "\n".join(path.read_text(encoding="utf-8") for path in Path(tmp).iterdir())
            self.assertNotIn("sk-test-1234567890", combined)

    def test_cli_refuses_to_overwrite_without_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = run_cli(FIXTURE, Path(tmp))
            second = run_cli(FIXTURE, Path(tmp))
            self.assertEqual(first.returncode, 0)
            self.assertEqual(second.returncode, 3)

    def test_force_replaces_existing_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp)
            self.assertEqual(run_cli(FIXTURE, output_dir).returncode, 0)
            (output_dir / "postmortem.md").write_text("stale", encoding="utf-8")
            result = run_cli(FIXTURE, output_dir, "--force")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("# Agent Run Postmortem", (output_dir / "postmortem.md").read_text(encoding="utf-8"))

    def test_invalid_input_returns_two_without_partial_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "invalid.txt"
            input_path.write_text("not a supported trace", encoding="utf-8")
            output_dir = Path(tmp) / "out"
            result = run_cli(input_path, output_dir)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output_dir.exists())

    def test_json_artifacts_are_stable_and_include_analysis(self):
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp)
            result = run_cli(FIXTURE, output_dir)
            self.assertEqual(result.returncode, 0, result.stderr)
            timeline = json.loads((output_dir / "timeline.json").read_text(encoding="utf-8"))
            report = json.loads((output_dir / "redaction-report.json").read_text(encoding="utf-8"))
            self.assertEqual(timeline["source"]["format"], "generic-jsonl")
            self.assertEqual(len(timeline["events"]), 4)
            self.assertIn("redaction_counts", report)

    def test_cli_accepts_explicit_format_and_writes_v2(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(__file__).parent / "fixtures" / "codex-success.jsonl"
            result = run_cli(fixture, Path(tmp), "--format", "codex")
            self.assertEqual(result.returncode, 0, result.stderr)
            timeline = json.loads((Path(tmp) / "timeline.json").read_text(encoding="utf-8"))
            self.assertEqual(timeline["schema_version"], "2")
            self.assertEqual(timeline["source"]["platform"], "codex")

    def test_cli_wrong_explicit_format_returns_two_without_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(__file__).parent / "fixtures" / "generic-run.jsonl"
            output_dir = Path(tmp) / "out"
            result = run_cli(fixture, output_dir, "--format", "cursor")
            self.assertEqual(result.returncode, 2)
            self.assertFalse(output_dir.exists())


if __name__ == "__main__":
    unittest.main()
