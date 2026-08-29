"""Behavior-first tests for the agent evaluation integrity auditor."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "skills" / "agent-eval-integrity" / "scripts" / "audit_eval_integrity.py"


def load_module():
    spec = importlib.util.spec_from_file_location("audit_eval_integrity", SCRIPT)
    if spec is None or spec.loader is None:
        raise AssertionError("cannot load audit module")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class AuditEvalIntegrityTests(unittest.TestCase):
    def test_explicit_eligibility_and_duplicate_attempts_count_once(self) -> None:
        self.assertTrue(SCRIPT.is_file(), "production script not created yet")
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "episodes.jsonl"
            path.write_text(
                "\n".join(
                    [
                        json.dumps({"episode_id": "e1", "eligible": True, "success": False, "attempt": 1}),
                        json.dumps({"episode_id": "e1", "eligible": True, "success": True, "attempt": 2}),
                        json.dumps({"episode_id": "e2", "eligible": False, "success": True}),
                        json.dumps({"episode_id": "e3", "eligible": True, "success": True}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            parsed = module.load_input(path)
            report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["summary"]["logical_episode_count"], 3)
        self.assertEqual(report["metrics"]["success_rate"], 1.0)
        self.assertEqual(report["summary"]["excluded_ineligible"], 1)

    def test_human_assisted_success_is_separate_from_autonomous_success(self) -> None:
        self.assertTrue(SCRIPT.is_file(), "production script not created yet")
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "auto", "eligible": True, "success": True, "human_intervention": False},
                {"episode_id": "helped", "eligible": True, "success": True, "human_intervention": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["metrics"]["success_rate"], 1.0)
        self.assertEqual(report["metrics"]["autonomous_success_rate"], 0.5)
        self.assertEqual(report["metrics"]["human_assisted_success_count"], 1)

    def test_explicit_timeout_policy_failure_counts_timeout_as_failure(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True, "duration_ms": 10},
                {"episode_id": "late", "eligible": True, "status": "timeout", "duration_ms": 100},
            ]
        )
        report = module.audit_evaluation(parsed, {"timeout_policy": "failure"})

        self.assertEqual(report["status"], "UNKNOWN")
        self.assertEqual(report["summary"]["timeout_policy"], "failure")
        self.assertEqual(report["metrics"]["denominator"], 2)
        self.assertEqual(report["metrics"]["success_count"], 1)
        self.assertEqual(report["metrics"]["failure_count"], 1)
        self.assertEqual(report["metrics"]["success_rate"], 0.5)
        self.assertNotIn("TIMEOUT_POLICY_REQUIRED", report["unknowns"])

    def test_timeout_without_policy_withholds_rates_and_is_blocking(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True},
                {"episode_id": "late", "eligible": True, "timeout": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["metrics"]["success_rate"])
        self.assertIn("TIMEOUT_POLICY_REQUIRED", report["unknowns"])
        self.assertNotIn("EMPTY_ELIGIBLE_SET", report["unknowns"])

    def test_timeout_exclude_and_censored_keep_observed_timeout_count(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True},
                {"episode_id": "late", "eligible": True, "timeout": True, "duration_ms": 100},
            ]
        )
        excluded = module.audit_evaluation(parsed, {}, "exclude")
        censored = module.audit_evaluation(parsed, {}, "censored")

        self.assertEqual(excluded["summary"]["timeout_count"], 1)
        self.assertEqual(excluded["metrics"]["denominator"], 1)
        self.assertEqual(excluded["metrics"]["success_rate"], 1.0)
        self.assertEqual(censored["summary"]["timeout_policy"], "censored")
        self.assertEqual(censored["metrics"]["denominator"], 1)

    def test_nearest_rank_percentiles_are_deterministic(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": str(index), "eligible": True, "success": True, "human_intervention": False, "duration_ms": value}
                for index, value in enumerate((10, 20, 30, 40), 1)
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": []},
        )

        self.assertEqual(report["metrics"]["latency_p50_ms"], 20)
        self.assertEqual(report["metrics"]["latency_p95_ms"], 40)

    def test_inferred_status_is_reported_and_declared_spec_removes_warning(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "one", "eligible": True, "status": "passed", "human_intervention": False},
                {"episode_id": "two", "eligible": True, "status": "failed", "human_intervention": False},
            ]
        )
        inferred = module.audit_evaluation(parsed, {})
        declared = module.audit_evaluation(
            parsed,
            {
                "success": {"field": "status", "values": ["passed"]},
                "failure": {"field": "status", "values": ["failed"]},
            },
        )

        self.assertIn("INFERRED_SUCCESS_DEFINITION", inferred["unknowns"])
        self.assertNotIn("INFERRED_SUCCESS_DEFINITION", declared["unknowns"])
        self.assertEqual(declared["summary"]["success_definition"], "declared")

    def test_mixed_eligibility_excludes_missing_value_from_denominator(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "included", "eligible": True, "success": True, "human_intervention": False},
                {"episode_id": "missing", "success": True, "human_intervention": False},
                {"episode_id": "excluded", "eligible": False, "success": True, "human_intervention": False},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["metrics"]["denominator"], 1)
        self.assertEqual(report["summary"]["excluded_missing_eligibility"], 1)
        self.assertIn("MISSING_ELIGIBILITY", report["unknowns"])
        self.assertEqual(report["status"], "BLOCKED")

    def test_duplicate_conflicting_outcomes_are_blocking_and_latest_attempt_wins(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "same", "eligible": True, "success": True, "attempt": 1},
                {"episode_id": "same", "eligible": True, "success": False, "attempt": 2},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["summary"]["duplicate_or_retry_groups"], 1)
        self.assertEqual(report["metrics"]["denominator"], 1)
        self.assertEqual(report["metrics"]["failure_count"], 1)
        self.assertTrue(any(item["code"] == "DUPLICATE_EPISODE_CONFLICT" for item in report["findings"]))
        self.assertEqual(report["status"], "BLOCKED")

    def test_retry_chain_collapses_to_one_logical_episode(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "root", "eligible": True, "success": False, "attempt": 1},
                {"episode_id": "retry-1", "retry_of": "root", "eligible": True, "success": False, "attempt": 2},
                {"episode_id": "retry-2", "retry_of": "retry-1", "eligible": True, "success": True, "attempt": 3},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["summary"]["logical_episode_count"], 1)
        self.assertEqual(report["metrics"]["denominator"], 1)
        self.assertEqual(report["metrics"]["success_count"], 1)

    def test_condition_drift_is_blocking_and_required_missing_is_unknown(self) -> None:
        module = load_module()
        drift = module.parse_records(
            [
                {"episode_id": "a", "eligible": True, "success": True, "model": "m1"},
                {"episode_id": "b", "eligible": True, "success": True, "model": "m2"},
            ]
        )
        drift_report = module.audit_evaluation(drift, {"condition_fields": ["model"]})
        missing = module.parse_records(
            [{"episode_id": "a", "eligible": True, "success": True, "model": "m1"}]
        )
        missing_report = module.audit_evaluation(
            missing,
            {"condition_fields": ["model", "seed"], "required_condition_fields": ["model", "seed"]},
        )

        self.assertIn("CONDITION_DRIFT", {item["code"] for item in drift_report["findings"]})
        self.assertEqual(drift_report["status"], "BLOCKED")
        self.assertIn("INCOMPLETE_CONDITIONS", missing_report["unknowns"])

    def test_custom_condition_fields_and_global_metadata_are_honored(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "a", "eligible": True, "success": True, "conditions": {"provider": "local"}},
                {"episode_id": "b", "eligible": True, "success": True},
            ],
            metadata={"conditions": {"provider": "local", "build": "b1"}},
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["provider", "build"], "required_condition_fields": ["provider", "build"]},
        )

        self.assertEqual(report["condition_audit"]["fingerprint_count"], 1)
        self.assertNotIn("CONDITION_DRIFT", {item["code"] for item in report["findings"]})
        self.assertNotIn("INCOMPLETE_CONDITIONS", report["unknowns"])

    def test_custom_condition_fields_can_live_directly_on_episode(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "a", "eligible": True, "success": True, "provider": "local"},
                {"episode_id": "b", "eligible": True, "success": True, "provider": "local"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["provider"], "required_condition_fields": ["provider"]},
        )

        self.assertEqual(report["condition_audit"]["fingerprint_count"], 1)
        self.assertNotIn("INCOMPLETE_CONDITIONS", report["unknowns"])

    def test_failure_only_spec_field_is_used(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "bad", "eligible": True, "result": "failed"}]
        )
        report = module.audit_evaluation(
            parsed,
            {"failure": {"field": "result", "values": ["failed"]}},
        )

        self.assertEqual(report["metrics"]["failure_count"], 1)
        self.assertNotIn("MISSING_SUCCESS_DEFINITION", report["unknowns"])

    def test_unknown_outcome_and_missing_autonomy_are_source_anchored(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "known", "eligible": True, "success": True},
                {"episode_id": "mystery", "eligible": True, "status": "maybe"},
            ],
            source_lines=[12, 19],
        )
        report = module.audit_evaluation(parsed, {})

        codes = {item["code"] for item in report["findings"]}
        self.assertIn("UNKNOWN_OUTCOME", codes)
        self.assertIn("MISSING_AUTONOMY_EVIDENCE", codes)
        unknown_finding = next(item for item in report["findings"] if item["code"] == "UNKNOWN_OUTCOME")
        self.assertEqual(unknown_finding["evidence"][0]["source_line"], 19)

    def test_redaction_does_not_leak_secret_or_absolute_path(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "Bearer sk-test-1234567890",
                    "eligible": True,
                    "success": True,
                    "human_intervention": False,
                    "model": "/Users/alice/private/model",
                }
            ]
        )
        report = module.audit_evaluation(parsed, {})
        serialized = json.dumps(report, ensure_ascii=False)

        self.assertNotIn("sk-test-1234567890", serialized)
        self.assertNotIn("/Users/alice", serialized)
        self.assertGreater(report["redaction"]["redaction_counts"].get("token", 0), 0)

    def test_source_filename_is_redacted_and_output_cannot_equal_input(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "Bearer_sk-test-1234567890.jsonl"
            input_path.write_text(
                json.dumps({"episode_id": "e", "eligible": True, "success": True}) + "\n",
                encoding="utf-8",
            )
            parsed = module.load_input(input_path)
            report = module.audit_evaluation(parsed, {})
            with self.assertRaises(module.OutputConflictError):
                module.write_report(report, input_path, force=True)

        self.assertNotIn("sk-test-1234567890", json.dumps(report))

    def test_output_artifact_name_cannot_overwrite_input_in_same_directory(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "evaluation-integrity.json"
            input_path.write_text(
                json.dumps({"episode_id": "e", "success": True}) + "\n",
                encoding="utf-8",
            )
            parsed = module.load_input(input_path)
            report = module.audit_evaluation(parsed, {})
            with self.assertRaises(module.OutputConflictError):
                module.write_report(report, root, force=True, source_path=input_path)

    def test_parser_retains_warning_for_non_object_jsonl_record(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mixed.jsonl"
            path.write_text("[]\n" + json.dumps({"episode_id": "e", "success": True}) + "\n", encoding="utf-8")
            parsed = module.load_input(path)

        self.assertIn("NON_OBJECT_RECORD", {item["code"] for item in parsed.warnings})

    def test_cli_artifacts_json_stdout_and_force_contract(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "episodes.jsonl"
            input_path.write_text(
                json.dumps({"episode_id": "e1", "eligible": True, "success": True, "human_intervention": False}) + "\n",
                encoding="utf-8",
            )
            output_dir = root / "out"
            first = subprocess.run(
                [sys.executable, str(SCRIPT), str(input_path), "--output-dir", str(output_dir), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            second = subprocess.run(
                [sys.executable, str(SCRIPT), str(input_path), "--output-dir", str(output_dir)],
                capture_output=True,
                text=True,
                check=False,
            )
            forced = subprocess.run(
                [sys.executable, str(SCRIPT), str(input_path), "--output-dir", str(output_dir), "--force"],
                capture_output=True,
                text=True,
                check=False,
            )
            artifact_names = {path.name for path in output_dir.iterdir()}

        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["schema_version"], "1")
        self.assertEqual(second.returncode, 3)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertEqual(
            artifact_names,
            {"evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json"},
        )

    def test_cli_fail_closed_exit_codes_for_blocking_and_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            timeout_input = root / "timeout.jsonl"
            timeout_input.write_text(json.dumps({"episode_id": "late", "eligible": True, "timeout": True}) + "\n", encoding="utf-8")
            unknown_input = root / "unknown.jsonl"
            unknown_input.write_text(json.dumps({"episode_id": "x", "eligible": True, "status": "maybe"}) + "\n", encoding="utf-8")
            blocking = subprocess.run(
                [sys.executable, str(SCRIPT), str(timeout_input), "--output-dir", str(root / "blocking"), "--fail-on-blocking"],
                capture_output=True,
                text=True,
                check=False,
            )
            unknown = subprocess.run(
                [sys.executable, str(SCRIPT), str(unknown_input), "--output-dir", str(root / "unknown"), "--fail-on-unknown"],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(blocking.returncode, 4, blocking.stderr)
        self.assertEqual(unknown.returncode, 5, unknown.stderr)

    def test_invalid_json_and_empty_records_return_input_error_without_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            invalid = root / "invalid.jsonl"
            invalid.write_text("not-json\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(invalid), "--output-dir", str(root / "out")],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 2)
        self.assertFalse((root / "out").exists())


if __name__ == "__main__":
    unittest.main()
