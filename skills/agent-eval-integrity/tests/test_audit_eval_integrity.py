"""Behavior-first tests for the agent evaluation integrity auditor."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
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

    def test_blank_episode_id_is_treated_as_missing(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "   ", "eligible": True, "success": True}]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIn("MISSING_EPISODE_ID", report["unknowns"])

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
        self.assertEqual(report["metrics"]["denominator"], 2)
        self.assertEqual(report["metrics"]["timeout_count"], 1)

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
        self.assertEqual(censored["metrics"]["latency_p50_ms"], 100)
        self.assertTrue(censored["metrics"]["latency_includes_censored"])

    def test_declared_failure_field_handles_nonstandard_failure_value(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "blocked", "eligible": True, "result": "blocked"}]
        )
        report = module.audit_evaluation(
            parsed,
            {"failure": {"field": "result", "values": ["blocked"]}},
        )

        self.assertEqual(report["metrics"]["failure_count"], 1)
        self.assertNotIn("UNKNOWN_OUTCOME", report["unknowns"])

    def test_declared_eligibility_field_missing_is_not_assumed_all(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "success": True, "human_intervention": False}]
        )
        report = module.audit_evaluation(parsed, {"eligibility_field": "in_scope"})

        self.assertEqual(report["metrics"]["denominator"], 0)
        self.assertIn("MISSING_ELIGIBILITY", report["unknowns"])

    def test_complete_declared_evaluation_can_pass_without_unknowns(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "a",
                    "eligible": True,
                    "status": "pass",
                    "human_intervention": False,
                    "duration_ms": 10,
                    "model": "m1",
                    "prompt_version": "p1",
                },
                {
                    "episode_id": "b",
                    "eligible": True,
                    "status": "fail",
                    "human_intervention": False,
                    "duration_ms": 20,
                    "model": "m1",
                    "prompt_version": "p1",
                },
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {
                "success": {"field": "status", "values": ["pass"]},
                "failure": {"field": "status", "values": ["fail"]},
                "condition_fields": ["model", "prompt_version"],
                "required_condition_fields": ["model", "prompt_version"],
                "timeout_policy": "failure",
            }
        )

        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["unknowns"], [])
        self.assertEqual(report["metrics"]["success_rate"], 0.5)
        self.assertEqual(report["metrics"]["autonomous_success_rate"], 0.5)

    def test_retry_cycle_is_not_silently_treated_as_a_valid_chain(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "a", "retry_of": "b", "eligible": True, "success": True},
                {"episode_id": "b", "retry_of": "a", "eligible": True, "success": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIn("RETRY_CYCLE", {item["code"] for item in report["findings"]})
        self.assertEqual(report["status"], "BLOCKED")

    def test_retry_child_with_multiple_parents_is_blocking(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "root-a", "eligible": True, "success": False, "human_intervention": False, "duration_ms": 10, "model": "m1"},
                {"episode_id": "root-b", "eligible": True, "success": False, "human_intervention": False, "duration_ms": 11, "model": "m1"},
                {"episode_id": "child", "retry_of": "root-a", "eligible": True, "success": True, "human_intervention": False, "duration_ms": 12, "model": "m1"},
                {"episode_id": "child", "retry_of": "root-b", "eligible": True, "success": True, "human_intervention": False, "duration_ms": 12, "model": "m1"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )

        self.assertIn("DUPLICATE_RETRY_LINK_CONFLICT", {item["code"] for item in report["findings"]})
        self.assertEqual(report["status"], "BLOCKED")

    def test_retry_chain_collapse_is_independent_of_input_order(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "retry-2", "retry_of": "retry-1", "eligible": True, "success": True, "attempt": 3},
                {"episode_id": "retry-1", "retry_of": "root", "eligible": True, "success": False, "attempt": 2},
                {"episode_id": "root", "eligible": True, "success": False, "attempt": 1},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["summary"]["logical_episode_count"], 1)
        self.assertEqual(report["metrics"]["success_count"], 1)

    def test_json_array_non_object_is_reported_as_parser_warning(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "episodes.json"
            path.write_text(
                json.dumps([{"episode_id": "e", "success": True}, "not-an-episode"]) + "\n",
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        self.assertIn("NON_OBJECT_RECORD", {item["code"] for item in parsed.warnings})

    def test_parser_warnings_are_retained_in_report_with_source_evidence(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "episodes.json"
            path.write_text(json.dumps([{"episode_id": "e", "success": True}, "not-an-episode"]) + "\n", encoding="utf-8")
            parsed = module.load_input(path)

        report = module.audit_evaluation(parsed, {})
        self.assertEqual(report["parser_warnings"][0]["code"], "NON_OBJECT_RECORD")
        finding = next(item for item in report["findings"] if item["code"] == "NON_OBJECT_RECORD")
        self.assertTrue(finding["evidence"])
        self.assertIn("source_line", finding["evidence"][0])

    def test_spec_with_values_but_no_field_is_rejected(self) -> None:
        module = load_module()
        parsed = module.parse_records([{"episode_id": "e", "success": True}])

        with self.assertRaises(module.InputError):
            module.audit_evaluation(parsed, {"success": {"values": ["yes"]}})

    def test_empty_non_object_spec_is_rejected(self) -> None:
        module = load_module()
        parsed = module.parse_records([{"episode_id": "e", "success": True}])

        with self.assertRaises(module.InputError):
            module.audit_evaluation(parsed, [])

    def test_conflicting_nested_and_flat_rule_declarations_are_rejected(self) -> None:
        module = load_module()
        parsed = module.parse_records([{"episode_id": "e", "status": "pass"}])

        with self.assertRaises(module.InputError):
            module.audit_evaluation(
                parsed,
                {
                    "success": {"field": "status", "values": ["pass"]},
                    "success_field": "result",
                    "success_values": ["passed"],
                },
            )

    def test_overlapping_declared_rule_values_are_rejected(self) -> None:
        module = load_module()
        parsed = module.parse_records([{"episode_id": "e", "status": "pass"}])

        with self.assertRaises(module.InputError):
            module.audit_evaluation(
                parsed,
                {
                    "success": {"field": "status", "values": ["pass"]},
                    "timeout": {"field": "status", "values": ["pass"]},
                },
            )

    def test_conflicting_outcome_aliases_block_and_withhold_rates(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "status": "failed"}]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["metrics"]["success_rate"])
        self.assertIn("FIELD_CONFLICT", report["unknowns"])

    def test_conflicting_timeout_and_success_markers_block_claim(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "timeout": True}]
        )
        report = module.audit_evaluation(parsed, {}, "failure")

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["metrics"]["success_rate"])
        self.assertIn("FIELD_CONFLICT", report["unknowns"])

    def test_invalid_timeout_marker_blocks_instead_of_being_ignored(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "timeout": "maybe"}]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_null_timeout_marker_blocks_and_withholds_rate(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "timeout": None}]
        )
        report = module.audit_evaluation(parsed, {}, "failure")

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_declared_categorical_timeout_field_allows_non_timeout_value(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "deadline": "not_expired"}]
        )
        report = module.audit_evaluation(
            parsed,
            {"timeout": {"field": "deadline", "values": ["expired"]}},
        )

        self.assertNotIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertEqual(report["metrics"]["success_rate"], 1.0)

    def test_conflicting_autonomy_aliases_block_autonomous_claim(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "e", "eligible": True, "success": True, "human_intervention": False, "autonomous": False}]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["metrics"]["autonomous_success_rate"])
        self.assertIn("FIELD_CONFLICT", report["unknowns"])

    def test_conflicting_condition_aliases_block_frozen_condition_claim(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "e",
                    "eligible": True,
                    "success": True,
                    "model": "m1",
                    "conditions": {"model": "m2"},
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("FIELD_CONFLICT", report["unknowns"])

    def test_record_metadata_aliases_are_checked_for_condition_conflicts(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "e",
                    "eligible": True,
                    "success": True,
                    "metadata": {"conditions": {"model": "m1"}},
                    "run": {"conditions": {"model": "m2"}},
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("FIELD_CONFLICT", report["unknowns"])

    def test_conflicting_metadata_aliases_are_retained_as_parser_warning(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            path.write_text(
                json.dumps(
                    {
                        "metadata": {"conditions": {"model": "m1"}},
                        "meta": {"conditions": {"model": "m2"}},
                        "episodes": [{"episode_id": "e", "eligible": True, "success": True}],
                    }
                ),
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )
        self.assertIn("METADATA_ALIAS_CONFLICT", report["unknowns"])
        self.assertEqual(report["status"], "BLOCKED")

    def test_malformed_run_metadata_is_retained_as_parser_warning(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            path.write_text(
                json.dumps(
                    {
                        "metadata": {"conditions": "not-an-object"},
                        "episodes": [
                            {
                                "episode_id": "e",
                                "eligible": True,
                                "success": True,
                                "model": "m1",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )

        self.assertIn("INVALID_METADATA_SHAPE", report["unknowns"])
        self.assertTrue(report["parser_warnings"])

    def test_unknown_outcome_withholds_all_rate_claims(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "known", "eligible": True, "success": True, "human_intervention": False},
                {"episode_id": "mystery", "eligible": True, "status": "unclassified", "human_intervention": False},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIsNone(report["metrics"]["success_rate"])
        self.assertIsNone(report["metrics"]["failure_rate"])
        self.assertIsNone(report["metrics"]["unknown_rate"])

    def test_partial_condition_fields_are_incomplete_not_drift(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "a", "eligible": True, "success": True, "model": "m1"},
                {"episode_id": "b", "eligible": True, "success": True, "model": "m1", "seed": 1},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model", "seed"], "required_condition_fields": []},
        )

        codes = {item["code"] for item in report["findings"]}
        self.assertIn("INCOMPLETE_CONDITIONS", codes)
        self.assertNotIn("CONDITION_DRIFT", codes)

    def test_null_required_condition_is_missing(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "a", "eligible": True, "success": True, "model": "m1", "seed": None}]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model", "seed"], "required_condition_fields": ["model", "seed"]},
        )

        self.assertIn("INCOMPLETE_CONDITIONS", report["unknowns"])
        self.assertEqual(report["status"], "BLOCKED")

    def test_numeric_zero_and_one_are_valid_boolean_aliases(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "included", "eligible": 1, "success": True},
                {"episode_id": "excluded", "eligible": 0, "success": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["metrics"]["denominator"], 1)
        self.assertEqual(report["summary"]["excluded_ineligible"], 1)

    def test_redacts_urls_and_windows_paths_in_episode_ids(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "https://example.test/run?token=secret123456 C:\\Users\\alice\\private\\run.json",
                    "eligible": True,
                    "success": True,
                }
            ]
        )
        report = module.audit_evaluation(parsed, {})
        serialized = json.dumps(report, ensure_ascii=False)

        self.assertNotIn("secret123456", serialized)
        self.assertNotIn("C:\\\\Users\\alice", serialized)

    def test_conflicting_identity_aliases_block_rate_claims(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{
                "episode_id": "a",
                "id": "b",
                "eligible": True,
                "success": True,
                "human_intervention": False,
            }]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_conflicting_attempt_and_retry_aliases_block_rate_claims(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{
                "episode_id": "a",
                "retry_of": "root-a",
                "retryOf": "root-b",
                "attempt": 1,
                "attemptNumber": 2,
                "eligible": True,
                "success": True,
                "human_intervention": False,
            }]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_conflicting_duration_aliases_block_rate_claims(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{
                "episode_id": "a",
                "eligible": True,
                "success": True,
                "human_intervention": False,
                "duration_ms": 10,
                "latency_ms": 20,
            }]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_markdown_labels_null_metrics_as_unknown(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "late", "eligible": True, "success": True, "timeout": True}]
        )
        report = module.audit_evaluation(parsed, {})
        markdown = module.render_markdown(report)

        self.assertIn("| success rate | UNKNOWN |", markdown)
        self.assertIn("| latency p50 ms | UNKNOWN |", markdown)

    def test_write_report_rolls_back_when_artifact_replace_fails(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            parsed = module.parse_records([{"episode_id": "e", "eligible": True, "success": True}])
            report = module.audit_evaluation(parsed, {})
            module.write_report(report, output)
            old = {name: (output / name).read_bytes() for name in ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")}
            report["status"] = "CHANGED"
            calls = {"count": 0}
            original_replace = module.os.replace

            def fail_on_second(source: object, target: object) -> None:
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("simulated replace failure")
                original_replace(source, target)

            with mock.patch.object(module.os, "replace", side_effect=fail_on_second):
                with self.assertRaises(module.OutputConflictError):
                    module.write_report(report, output, force=True)

            self.assertEqual({name: (output / name).read_bytes() for name in old}, old)

    def test_write_report_uses_copy_fallback_when_rollback_replace_fails(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            parsed = module.parse_records([{"episode_id": "e", "eligible": True, "success": True}])
            report = module.audit_evaluation(parsed, {})
            module.write_report(report, output)
            old = {
                name: (output / name).read_bytes()
                for name in ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")
            }
            report["status"] = "CHANGED"
            calls = {"count": 0}
            original_replace = module.os.replace

            def fail_install_and_restore(source: object, target: object) -> None:
                calls["count"] += 1
                if calls["count"] in {2, 3}:
                    raise OSError("simulated install/rollback failure")
                original_replace(source, target)

            with mock.patch.object(module.os, "replace", side_effect=fail_install_and_restore):
                with self.assertRaises(module.OutputConflictError) as context:
                    module.write_report(report, output, force=True)

            self.assertIn("rollback", str(context.exception).lower())
            self.assertEqual({name: (output / name).read_bytes() for name in old}, old)

    def test_write_report_surfaces_unrecoverable_rollback_failure(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            parsed = module.parse_records([{"episode_id": "e", "eligible": True, "success": True}])
            report = module.audit_evaluation(parsed, {})
            module.write_report(report, output)
            old = {
                name: (output / name).read_bytes()
                for name in ("evaluation-integrity.json", "evaluation-integrity.md", "redaction-report.json")
            }
            report["status"] = "CHANGED"
            calls = {"count": 0}
            original_replace = module.os.replace
            original_copy2 = module.shutil.copy2

            def fail_install_and_restore(source: object, target: object) -> None:
                calls["count"] += 1
                if calls["count"] in {2, 3}:
                    raise OSError("simulated install/rollback failure")
                original_replace(source, target)

            def fail_md_fallback(source: object, target: object, *args: object, **kwargs: object) -> object:
                if Path(target).name == "evaluation-integrity.md":
                    raise OSError("simulated copy fallback failure")
                return original_copy2(source, target, *args, **kwargs)

            with mock.patch.object(module.os, "replace", side_effect=fail_install_and_restore):
                with mock.patch.object(module.shutil, "copy2", side_effect=fail_md_fallback):
                    with self.assertRaises(module.OutputConflictError) as context:
                        module.write_report(report, output, force=True)

            message = str(context.exception).lower()
            self.assertIn("rollback", message)
            self.assertIn("evaluation-integrity.md", message)
            self.assertEqual((output / "evaluation-integrity.json").read_bytes(), old["evaluation-integrity.json"])
            self.assertEqual((output / "redaction-report.json").read_bytes(), old["redaction-report.json"])


    def test_force_rejects_directory_artifact_without_removing_it(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            parsed = module.parse_records([{"episode_id": "e", "eligible": True, "success": True}])
            report = module.audit_evaluation(parsed, {})
            module.write_report(report, output)

            artifact = output / "evaluation-integrity.json"
            artifact.unlink()
            artifact.mkdir()
            marker = artifact / "user-data.txt"
            marker.write_text("keep me", encoding="utf-8")

            with self.assertRaises(module.OutputConflictError):
                module.write_report(report, output, force=True)

            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep me")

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

    def test_success_only_spec_does_not_hide_inferred_failure_mapping(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "status": "pass"},
                {"episode_id": "bad", "eligible": True, "status": "failed"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"success": {"field": "status", "values": ["pass"]}},
        )

        self.assertEqual(report["status"], "UNKNOWN")
        self.assertIn("INFERRED_SUCCESS_DEFINITION", report["unknowns"])
        self.assertEqual(report["summary"]["success_definition"], "mixed")

    def test_non_boolean_success_enum_is_not_coerced_into_success(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "success": "manual",
                    "human_intervention": False,
                }
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIn("UNKNOWN_OUTCOME", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_non_boolean_timeout_enum_is_invalid_and_withholds_rates(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True},
                {"episode_id": "late", "eligible": True, "timeout": "manual"},
            ]
        )
        report = module.audit_evaluation(parsed, {"timeout_policy": "failure"})

        self.assertIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_custom_boolean_timeout_marker_is_strictly_validated(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ok",
                    "eligible": True,
                    "success": True,
                },
                {
                    "episode_id": "late",
                    "eligible": True,
                    "deadline": "manual",
                },
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"timeout": {"field": "deadline"}, "timeout_policy": "failure"},
        )

        self.assertIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_null_builtin_categorical_timeout_field_is_not_ignored(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "success": True,
                    "timeout": None,
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {
                "timeout": {"field": "timeout", "values": ["expired"]},
                "timeout_policy": "failure",
            },
        )

        self.assertIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_unknown_secondary_outcome_field_cannot_mask_explicit_success(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "success": True,
                    "status": "mystery",
                    "human_intervention": False,
                    "duration_ms": 1,
                    "model": "m1",
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )

        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_unknown_declared_outcome_value_cannot_mask_explicit_success(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "success": True,
                    "status": "mystery",
                    "human_intervention": False,
                    "duration_ms": 1,
                    "model": "m1",
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {
                "success": {"field": "status", "values": ["passed"]},
                "condition_fields": ["model"],
                "required_condition_fields": ["model"],
            },
        )

        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_duplicate_json_keys_are_retained_as_blocking_parser_warning(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "episodes.json"
            path.write_text(
                '{"episodes":[{"episode_id":"e","eligible":true,"success":true,"success":false,"human_intervention":false,"duration_ms":1}]}'
                + "\n",
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        report = module.audit_evaluation(parsed, {})

        self.assertIn("DUPLICATE_JSON_KEY", report["unknowns"])
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_duplicate_spec_keys_are_rejected_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "episodes.jsonl"
            input_path.write_text(
                json.dumps({"episode_id": "e", "eligible": True, "success": True}) + "\n",
                encoding="utf-8",
            )
            spec_path = root / "spec.json"
            spec_path.write_text(
                '{"success":{"field":"status","values":["pass"]},'
                '"success":{"field":"status","values":["passed"]}}',
                encoding="utf-8",
            )
            output_dir = root / "out"
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(input_path), "--spec", str(spec_path), "--output-dir", str(output_dir)],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 2)
        self.assertFalse(output_dir.exists())

    def test_conflicting_timeout_boolean_aliases_block_rate_claims(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "timeout": False,
                    "timed_out": True,
                    "human_intervention": False,
                    "duration_ms": 1,
                }
            ]
        )
        report = module.audit_evaluation(parsed, {}, "failure")

        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_false_timeout_marker_conflicts_with_categorical_timeout_signal(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "ambiguous",
                    "eligible": True,
                    "timeout": False,
                    "status": "expired",
                    "human_intervention": False,
                    "duration_ms": 1,
                }
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {
                "timeout": {"field": "status", "values": ["expired"]},
                "timeout_policy": "failure",
            },
        )

        self.assertIn("FIELD_CONFLICT", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_mixed_declared_timeout_and_explicit_success_are_labeled_mixed(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True},
                {"episode_id": "late", "eligible": True, "status": "timeout"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"timeout": {"field": "status", "values": ["timeout"]}, "timeout_policy": "failure"},
        )

        self.assertEqual(report["summary"]["success_definition"], "mixed")
        self.assertEqual(report["metrics"]["success_rate"], 0.5)

    def test_inferred_and_declared_outcomes_withhold_rate_until_all_values_are_declared(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "status": "pass"},
                {"episode_id": "bad", "eligible": True, "status": "failed"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"success": {"field": "status", "values": ["pass"]}},
        )

        self.assertEqual(report["summary"]["success_definition"], "mixed")
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_explicit_and_inferred_outcomes_are_labeled_mixed_without_spec(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "explicit", "eligible": True, "success": True},
                {"episode_id": "inferred", "eligible": True, "status": "passed"},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["summary"]["success_definition"], "mixed")
        self.assertIn("MIXED_SUCCESS_DEFINITION", report["unknowns"])
        self.assertIsNone(report["metrics"]["success_rate"])

    def test_shared_status_timeout_spec_accepts_non_timeout_values(self) -> None:
        module = load_module()
        records = [
            {"episode_id": "ok", "eligible": True, "status": "pass", "human_intervention": False, "duration_ms": 10, "model": "m1"},
            {"episode_id": "bad", "eligible": True, "status": "failed", "human_intervention": False, "duration_ms": 20, "model": "m1"},
            {"episode_id": "late", "eligible": True, "status": "timeout", "human_intervention": False, "duration_ms": 30, "model": "m1"},
        ]
        parsed = module.parse_records(records)
        report = module.audit_evaluation(
            parsed,
            {
                "success": {"field": "status", "values": ["pass"]},
                "failure": {"field": "status", "values": ["failed"]},
                "timeout": {"field": "status", "values": ["timeout"]},
                "timeout_policy": "failure",
                "condition_fields": ["model"],
                "required_condition_fields": ["model"],
            },
        )

        self.assertEqual(report["status"], "PASS")
        self.assertNotIn("INVALID_TIMEOUT_MARKER", report["unknowns"])
        self.assertEqual(report["metrics"]["success_count"], 1)
        self.assertEqual(report["metrics"]["failure_count"], 2)
        self.assertEqual(report["metrics"]["success_rate"], 1 / 3)

    def test_default_eligibility_aliases_are_detected(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "included", "included": True, "success": True},
                {"episode_id": "excluded", "include": False, "success": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertEqual(report["metrics"]["denominator"], 1)
        self.assertEqual(report["summary"]["excluded_ineligible"], 1)
        self.assertNotIn("MISSING_ELIGIBILITY", report["unknowns"])

    def test_missing_ids_in_compact_json_array_are_not_collapsed(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "episodes.json"
            path.write_text(
                json.dumps(
                    [
                        {"eligible": True, "success": True},
                        {"eligible": True, "success": True},
                    ]
                ),
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        report = module.audit_evaluation(parsed, {})
        self.assertEqual(report["summary"]["raw_record_count"], 2)
        self.assertEqual(report["summary"]["logical_episode_count"], 2)
        self.assertEqual(report["metrics"]["denominator"], 2)

    def test_deeply_nested_json_is_reported_as_input_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_path = root / "deep.json"
            input_path.write_text("[" * 1100 + "0" + "]" * 1100, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(input_path), "--output-dir", str(root / "out")],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn(str(root), result.stderr)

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
        self.assertIn("CONDITION_DRIFT", drift_report["unknowns"])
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

    def test_nested_metadata_conditions_are_honored(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.json"
            path.write_text(
                json.dumps(
                    {
                        "metadata": {"conditions": {"model": "m1", "seed": 7}},
                        "episodes": [
                            {"episode_id": "a", "eligible": True, "success": True},
                            {"episode_id": "b", "eligible": True, "success": True},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            parsed = module.load_input(path)

        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model", "seed"], "required_condition_fields": ["model", "seed"]},
        )
        self.assertEqual(report["condition_audit"]["fingerprint_count"], 1)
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

    def test_timeout_only_declaration_does_not_hide_inferred_outcome_warning(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "status": "passed"},
                {"episode_id": "bad", "eligible": True, "status": "failed"},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"timeout": {"field": "status", "values": ["timeout"]}},
        )

        self.assertIn("INFERRED_SUCCESS_DEFINITION", report["unknowns"])
        self.assertEqual(report["summary"]["success_definition"], "inferred")

    def test_declared_boolean_timeout_field_is_recognized(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "ok", "eligible": True, "success": True, "deadline": False},
                {"episode_id": "late", "eligible": True, "deadline": True},
            ]
        )
        report = module.audit_evaluation(
            parsed,
            {"timeout": {"field": "deadline"}, "timeout_policy": "failure"},
        )

        self.assertEqual(report["summary"]["timeout_count"], 1)
        self.assertEqual(report["metrics"]["failure_count"], 1)

    def test_unknown_duplicate_outcome_is_a_conflict(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "same", "eligible": True, "success": True, "attempt": 1},
                {"episode_id": "same", "eligible": True, "status": "mystery", "attempt": 2},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIn("DUPLICATE_EPISODE_CONFLICT", {item["code"] for item in report["findings"]})
        self.assertEqual(report["status"], "BLOCKED")

    def test_required_condition_fields_are_included_in_fingerprint_scope(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [{"episode_id": "a", "eligible": True, "success": True, "model": "m1", "seed": 1}]
        )
        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["seed"]},
        )

        self.assertNotIn("INCOMPLETE_CONDITIONS", report["unknowns"])
        self.assertEqual(report["condition_audit"]["fields"], ["model", "seed"])

    def test_partial_duration_is_reported_as_unknown(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": "a", "eligible": True, "success": True, "duration_ms": 10},
                {"episode_id": "b", "eligible": True, "success": True},
            ]
        )
        report = module.audit_evaluation(parsed, {})

        self.assertIn("MISSING_DURATION", report["unknowns"])
        self.assertEqual(report["metrics"]["latency_missing_count"], 1)

    def test_oversized_duration_is_bounded_without_traceback(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {
                    "episode_id": "huge",
                    "eligible": True,
                    "success": True,
                    "duration_ms": 10**10000,
                }
            ]
        )

        report = module.audit_evaluation(parsed, {})

        self.assertIn("INVALID_DURATION", report["unknowns"])
        self.assertIsNone(report["metrics"]["latency_p50_ms"])
        self.assertIsNone(report["metrics"]["latency_p95_ms"])

    def test_oversized_in_memory_identity_is_kept_separate_as_missing(self) -> None:
        module = load_module()
        parsed = module.parse_records(
            [
                {"episode_id": 10**10000, "eligible": True, "success": True},
                {"episode_id": 10**10001, "eligible": True, "success": True},
            ]
        )

        report = module.audit_evaluation(parsed, {})

        self.assertIn("MISSING_EPISODE_ID", report["unknowns"])
        self.assertEqual(report["summary"]["logical_episode_count"], 2)
        evidence = next(
            item["evidence"]
            for item in report["findings"]
            if item["code"] == "MISSING_EPISODE_ID"
        )
        self.assertTrue(all(len(item["episode_id"]) <= 160 for item in evidence))

    def test_oversized_json_integer_is_rejected_as_input_error(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            input_path = Path(directory) / "episodes.json"
            input_path.write_text(
                '{"episode_id":"huge","success":true,"duration_ms":%s}'
                % ("9" * 10000),
                encoding="utf-8",
            )
            with self.assertRaises(module.InputError):
                module.load_input(input_path)

            spec_path = Path(directory) / "spec.json"
            spec_path.write_text(
                '{"timeout_policy":"require","seed":%s}' % ("7" * 10000),
                encoding="utf-8",
            )
            with self.assertRaises(module.InputError):
                module._load_spec(spec_path)

    def test_conflicting_jsonl_metadata_is_blocking_not_last_write_wins(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runs.jsonl"
            first = json.dumps({"metadata": {"conditions": {"model": "m1"}}, "episodes": [{"episode_id": "a", "eligible": True, "success": True}]})
            second = json.dumps({"metadata": {"conditions": {"model": "m2"}}, "episodes": [{"episode_id": "b", "eligible": True, "success": True}]})
            path.write_text(first + "\n" + second + "\n", encoding="utf-8")
            parsed = module.load_input(path)

        report = module.audit_evaluation(
            parsed,
            {"condition_fields": ["model"], "required_condition_fields": ["model"]},
        )
        self.assertIn("METADATA_CONFLICT", report["unknowns"])
        self.assertEqual(report["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
