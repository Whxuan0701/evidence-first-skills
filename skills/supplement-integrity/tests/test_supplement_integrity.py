from __future__ import annotations

import errno
import importlib.util
import json
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

SKILL_DIR = Path(__file__).parents[1]
SCRIPT = SKILL_DIR / "scripts" / "audit_supplement_integrity.py"
FIXTURES = Path(__file__).parent / "fixtures"


def load_auditor():
    if not SCRIPT.is_file():
        raise AssertionError(f"missing production script: {SCRIPT}")
    spec = importlib.util.spec_from_file_location("audit_supplement_integrity", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SupplementIntegrityTests(unittest.TestCase):
    def test_audit_script_exists(self) -> None:
        self.assertTrue(SCRIPT.is_file(), f"missing production script: {SCRIPT}")

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_clean_package_passes_and_records_hashes(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "clean" / "manuscript.txt",
            FIXTURES / "clean" / "supplementary",
        )

        self.assertEqual("PASS", report["summary"]["overall_status"])
        self.assertEqual(0, report["summary"]["counts"]["BLOCKING"])
        self.assertEqual(0, report["summary"]["counts"]["WARNING"])
        self.assertEqual(3, len(report["files"]))
        self.assertTrue(
            all(len(item["sha256"]) == 64 for item in report["files"])
        )
        self.assertEqual(
            {"Supplementary Figure 1", "Supplementary Table 1", "Supplementary Methods"},
            {item["label"] for item in report["references"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_missing_referenced_item_is_blocking(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "missing" / "manuscript.txt",
            FIXTURES / "missing" / "supplementary",
        )

        findings = [item for item in report["findings"] if item["code"] == "MISSING_REFERENCED_ITEM"]
        self.assertEqual(1, len(findings))
        self.assertEqual("BLOCKING", findings[0]["status"])
        self.assertIn("Supplementary Figure 2", findings[0]["message"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_orphan_file_is_warning(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "orphan" / "manuscript.txt",
            FIXTURES / "orphan" / "supplementary",
        )

        findings = [item for item in report["findings"] if item["code"] == "ORPHAN_SUPPLEMENT_FILE"]
        self.assertEqual(1, len(findings))
        self.assertEqual("WARNING", findings[0]["status"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_duplicate_file_label_is_blocking(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "duplicate" / "manuscript.txt",
            FIXTURES / "duplicate" / "supplementary",
        )

        codes = {item["code"] for item in report["findings"]}
        self.assertIn("DUPLICATE_ITEM_FILE", codes)
        self.assertTrue(
            any(item["status"] == "BLOCKING" for item in report["findings"])
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_reference_number_gap_is_warning(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "gap" / "manuscript.txt",
            FIXTURES / "gap" / "supplementary",
        )

        findings = [item for item in report["findings"] if item["code"] == "REFERENCE_NUMBER_GAP"]
        self.assertEqual(1, len(findings))
        self.assertEqual("WARNING", findings[0]["status"])
        self.assertIn("2", findings[0]["message"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_caption_numeric_mismatch_and_duplicate_caption_are_reported(self) -> None:
        auditor = load_auditor()
        report = auditor.audit_package(
            FIXTURES / "mismatch" / "manuscript.txt",
            FIXTURES / "mismatch" / "supplementary",
        )

        codes = {item["code"] for item in report["findings"]}
        self.assertIn("CAPTION_NUMERIC_MISMATCH", codes)
        self.assertIn("DUPLICATE_CAPTION", codes)
        self.assertTrue(
            all(
                item["status"] == "WARNING"
                for item in report["findings"]
                if item["code"] in {"CAPTION_NUMERIC_MISMATCH", "DUPLICATE_CAPTION"}
            )
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_pipe_caption_delimiter_is_scanned(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text(
                "Supplementary Figure 1 | Response was 42%.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Figure_1.txt").write_text(
                "Supplementary Figure 1 | Response was 43%.\n",
                encoding="utf-8",
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            "CAPTION_NUMERIC_MISMATCH",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_writes_json_and_markdown_reports(self) -> None:
        output_dir = SKILL_DIR / "tests" / ".tmp-output"
        if output_dir.exists():
            for path in output_dir.iterdir():
                if path.is_file():
                    path.unlink()
            output_dir.rmdir()
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(FIXTURES / "clean" / "manuscript.txt"),
                    "--supplement-dir",
                    str(FIXTURES / "clean" / "supplementary"),
                    "--output-dir",
                    str(output_dir),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            json_path = output_dir / "supplement-integrity.json"
            markdown_path = output_dir / "supplement-integrity.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(markdown_path.is_file())
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual("PASS", payload["summary"]["overall_status"])
            self.assertEqual(3, payload["summary"]["unique_reference_count"])
            markdown = markdown_path.read_text(encoding="utf-8")
            self.assertIn("Supplement Integrity", markdown)
            self.assertIn("Aggregate", markdown)
        finally:
            if output_dir.exists():
                for path in output_dir.iterdir():
                    if path.is_file():
                        path.unlink()
                output_dir.rmdir()

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_markdown_escapes_html_and_markdown_controls(self) -> None:
        auditor = load_auditor()
        report = {
            "summary": {
                "overall_status": "UNKNOWN",
                "reference_count": 0,
                "unique_reference_count": 0,
                "file_count": 1,
                "caption_count": 0,
            },
            "findings": [
                {
                    "status": "UNKNOWN",
                    "code": "TEST",
                    "message": "<script>alert(1)</script> [click](javascript:alert(1))",
                    "evidence": ["<img src=x onerror=alert(1)> | raw"],
                }
            ],
            "files": [
                {
                    "path": "bad|[name].txt",
                    "labels": [],
                    "sha256": "abc",
                    "readable": True,
                    "aggregate_container": False,
                }
            ],
        }

        markdown = auditor.render_markdown(report)

        self.assertIn("&lt;script&gt;", markdown)
        self.assertIn("&lt;img", markdown)
        self.assertNotIn("<script>", markdown)
        self.assertNotIn("<img", markdown)
        self.assertNotIn("[click](javascript:", markdown)

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_requires_force_when_reports_already_exist(self) -> None:
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "audit"
            command = [
                sys.executable,
                str(SCRIPT),
                "--manuscript",
                str(FIXTURES / "clean" / "manuscript.txt"),
                "--supplement-dir",
                str(FIXTURES / "clean" / "supplementary"),
                "--output-dir",
                str(output_dir),
            ]
            first = subprocess.run(command, check=False, capture_output=True, text=True)
            self.assertEqual(0, first.returncode, first.stderr)
            json_path = output_dir / "supplement-integrity.json"
            before = json_path.read_bytes()

            second = subprocess.run(command, check=False, capture_output=True, text=True)

            self.assertNotEqual(0, second.returncode)
            self.assertIn("--force", second.stderr)
            self.assertEqual(before, json_path.read_bytes())

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_report_write_falls_back_when_hard_links_are_unavailable(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "audit"
            report = auditor.audit_package(
                FIXTURES / "clean" / "manuscript.txt",
                FIXTURES / "clean" / "supplementary",
            )
            with mock.patch.object(
                auditor.os,
                "link",
                side_effect=OSError(errno.EOPNOTSUPP, "hard links unavailable"),
            ):
                paths = auditor.write_reports(
                    report,
                    output_dir,
                    manuscript_path=FIXTURES / "clean" / "manuscript.txt",
                )

            self.assertTrue(all(path.is_file() for path in paths))

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_s_style_references_match_supplement_files(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text(
                "See Fig. S1 and Table S2.\nFigure S1: response was 12%.\n",
                encoding="utf-8",
            )
            (supplement / "Fig_S1.png").write_bytes(b"figure")
            (supplement / "Table_S2.xlsx").write_bytes(b"table")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("PASS", report["summary"]["overall_status"])
        self.assertNotIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_docx_manuscript_is_text_extracted(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.docx"
            supplement = root / "supplementary"
            supplement.mkdir()
            document_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>See Supplementary Figure 1.</w:t></w:r></w:p>'
                '</w:body></w:document>'
            )
            with zipfile.ZipFile(manuscript, "w") as archive:
                archive.writestr("word/document.xml", document_xml)
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertTrue(report["manuscript"]["readable"])
        self.assertEqual(0, report["summary"]["counts"]["BLOCKING"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_encrypted_docx_is_reported_as_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.docx"
            supplement = root / "supplementary"
            supplement.mkdir()
            document_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>See Supplementary Figure 1.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            )
            with zipfile.ZipFile(manuscript, "w") as archive:
                archive.writestr("word/document.xml", document_xml)
            encrypted = bytearray(manuscript.read_bytes())
            for signature in (b"PK\x03\x04", b"PK\x01\x02"):
                cursor = 0
                while True:
                    cursor = encrypted.find(signature, cursor)
                    if cursor < 0:
                        break
                    flag_offset = cursor + (6 if signature == b"PK\x03\x04" else 8)
                    flags = int.from_bytes(encrypted[flag_offset : flag_offset + 2], "little")
                    encrypted[flag_offset : flag_offset + 2] = (flags | 1).to_bytes(2, "little")
                    cursor += len(signature)
            manuscript.write_bytes(encrypted)
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertTrue(
            any(item["code"] == "UNREADABLE_MANUSCRIPT" for item in report["findings"])
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unreadable_pdf_is_explicitly_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.pdf").write_bytes(b"not a pdf")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertIn(
            "UNREADABLE_SUPPLEMENT_SOURCE",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unreadable_binary_file_hash_is_explicitly_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            target = supplement / "Supplementary_Figure_1.png"
            target.write_bytes(b"image")
            original_hash = auditor.sha256_file

            def hash_with_unreadable_target(path: Path) -> str | None:
                if path.resolve() == target.resolve():
                    return None
                return original_hash(path)

            with mock.patch.object(
                auditor, "sha256_file", side_effect=hash_with_unreadable_target
            ):
                report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertIn(
            "UNREADABLE_SUPPLEMENT_FILE",
            {item["code"] for item in report["findings"]},
        )
        self.assertIsNone(report["files"][0]["sha256"])
        hash_finding = next(
            item for item in report["findings"] if item["code"] == "HASH_MANIFEST_RECORDED"
        )
        self.assertIn("0 of 1", hash_finding["message"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unreadable_manuscript_hash_is_explicitly_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            target = supplement / "Supplementary_Figure_1.png"
            target.write_bytes(b"image")
            original_hash = auditor.sha256_file

            def hash_with_unreadable_manuscript(path: Path) -> str | None:
                if path.resolve() == manuscript.resolve():
                    return None
                return original_hash(path)

            with mock.patch.object(
                auditor, "sha256_file", side_effect=hash_with_unreadable_manuscript
            ):
                report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertIn(
            "UNREADABLE_MANUSCRIPT_FILE",
            {item["code"] for item in report["findings"]},
        )
        self.assertIsNone(report["manuscript"]["sha256"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unsupported_office_container_is_explicitly_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.pptx").write_bytes(
                b"PK\x03\x04presentation-binary"
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertIn(
            "UNREADABLE_SUPPLEMENT_SOURCE",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_empty_labeled_supplement_file_is_blocking(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"")

            report = auditor.audit_package(manuscript, supplement)

        empty = [
            item
            for item in report["findings"]
            if item["code"] == "EMPTY_SUPPLEMENT_FILE"
        ]
        self.assertEqual(1, len(empty))
        self.assertEqual("BLOCKING", empty[0]["status"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unreadable_aggregate_container_does_not_create_false_missing_blocker(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1 and Supplementary Table 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Information.pdf").write_bytes(b"encrypted or scanned")

            report = auditor.audit_package(manuscript, supplement)

        codes = {item["code"] for item in report["findings"]}
        self.assertIn("UNREADABLE_AGGREGATE_CONTAINER", codes)
        self.assertNotIn("MISSING_REFERENCED_ITEM", codes)
        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_readable_aggregate_container_does_not_hide_other_missing_items(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text(
                "See Supplementary Figure 1 and Supplementary Figure 2.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Information.txt").write_text(
                "Supplementary Figure 1: response was 42%.\n",
                encoding="utf-8",
            )

            report = auditor.audit_package(manuscript, supplement)

        missing = [
            item
            for item in report["findings"]
            if item["code"] == "MISSING_REFERENCED_ITEM"
        ]
        self.assertTrue(any("Supplementary Figure 2" in item["message"] for item in missing))
        self.assertTrue(any(item["status"] == "BLOCKING" for item in missing))

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_rejects_output_inside_supplement_directory(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(manuscript),
                    "--supplement-dir",
                    str(supplement),
                    "--output-dir",
                    str(supplement),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("outside", result.stderr.lower())

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_json_mode_emits_machine_readable_stdout(self) -> None:
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "audit"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(FIXTURES / "clean" / "manuscript.txt"),
                    "--supplement-dir",
                    str(FIXTURES / "clean" / "supplementary"),
                    "--output-dir",
                    str(output_dir),
                    "--json",
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(0, result.returncode, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual("PASS", payload["summary"]["overall_status"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_fail_on_blocking_returns_nonzero(self) -> None:
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "audit"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(FIXTURES / "missing" / "manuscript.txt"),
                    "--supplement-dir",
                    str(FIXTURES / "missing" / "supplementary"),
                    "--output-dir",
                    str(output_dir),
                    "--fail-on-blocking",
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(1, result.returncode)
        self.assertIn("BLOCKING", result.stdout)

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_refuses_to_overwrite_manuscript_with_report(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "supplement-integrity.json"
            supplement = root / "supplementary"
            supplement.mkdir()
            original = "See Supplementary Figure 1.\n"
            manuscript.write_text(original, encoding="utf-8")
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(manuscript),
                    "--supplement-dir",
                    str(supplement),
                    "--output-dir",
                    str(root),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertEqual(original, manuscript.read_text(encoding="utf-8"))

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_refuses_report_symlink(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            output_dir = root / "audit"
            supplement.mkdir()
            output_dir.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")
            (output_dir / "supplement-integrity.json").symlink_to(manuscript)

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(manuscript),
                    "--supplement-dir",
                    str(supplement),
                    "--output-dir",
                    str(output_dir),
                ],
                check=False,
                capture_output=True,
                text=True,
            )

            self.assertNotEqual(0, result.returncode)
            self.assertIn("symlink", result.stderr.lower())

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_cli_fail_on_unknown_returns_nonzero(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            output_dir = root / "audit"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.pdf").write_bytes(b"not a pdf")

            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--manuscript",
                    str(manuscript),
                    "--supplement-dir",
                    str(supplement),
                    "--output-dir",
                    str(output_dir),
                    "--fail-on-unknown",
                ],
                check=False,
                capture_output=True,
                text=True,
            )

        self.assertEqual(1, result.returncode)
        self.assertIn("UNKNOWN", result.stdout)

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_latex_input_files_are_scanned_with_their_source_paths(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "main.tex"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("\\input{results}\n", encoding="utf-8")
            (root / "results.tex").write_text(
                "See Supplementary Figure 1.\n", encoding="utf-8"
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual(0, report["summary"]["counts"]["BLOCKING"])
        self.assertTrue(
            any(
                Path(item["source"]).name == "results.tex"
                for item in report["references"]
            )
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_latex_text_include_is_scanned(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "main.tex"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("\\input{results.txt}\n", encoding="utf-8")
            (root / "results.txt").write_text(
                "See Supplementary Figure 2.\n", encoding="utf-8"
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertTrue(
            any(
                item["code"] == "MISSING_REFERENCED_ITEM"
                and "Supplementary Figure 2" in item["message"]
                for item in report["findings"]
            )
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_nested_text_includes_are_scanned(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "main.tex"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("\\input{results.txt}\n", encoding="utf-8")
            (root / "results.txt").write_text(
                "\\input{nested.txt}\n", encoding="utf-8"
            )
            (root / "nested.txt").write_text(
                "See Supplementary Figure 2.\n", encoding="utf-8"
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertTrue(
            any(
                item["code"] == "MISSING_REFERENCED_ITEM"
                and "Supplementary Figure 2" in item["message"]
                for item in report["findings"]
            )
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_latex_include_outside_project_root_is_unknown_and_not_read(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            manuscript = project / "main.tex"
            supplement = project / "supplementary"
            supplement.mkdir()
            secret = root / "secret.txt"
            secret.write_text(
                "PRIVATE_SENTINEL See Supplementary Figure 2.\n",
                encoding="utf-8",
            )
            manuscript.write_text(
                "\\input{../secret.txt}\nSee Supplementary Figure 1.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)
            serialized = str(report)

        self.assertIn(
            "UNRESOLVED_LATEX_INCLUDE",
            {item["code"] for item in report["findings"]},
        )
        self.assertNotIn("PRIVATE_SENTINEL", serialized)

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_latex_include_symlink_outside_project_root_is_unknown_and_not_read(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            manuscript = project / "main.tex"
            supplement = project / "supplementary"
            supplement.mkdir()
            secret = root / "secret.txt"
            secret.write_text(
                "PRIVATE_SYMLINK_SENTINEL See Supplementary Figure 2.\n",
                encoding="utf-8",
            )
            linked = project / "linked.txt"
            try:
                linked.symlink_to(secret)
            except OSError as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            manuscript.write_text(
                "\\input{linked.txt}\nSee Supplementary Figure 1.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)
            serialized = str(report)

        self.assertIn(
            "UNRESOLVED_LATEX_INCLUDE",
            {item["code"] for item in report["findings"]},
        )
        self.assertNotIn("PRIVATE_SYMLINK_SENTINEL", serialized)

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_plural_figure_filename_is_not_parsed_as_s_style_label(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "figures1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )
        self.assertNotIn(
            "Supplementary Figure 1",
            report["files"][0]["labels"],
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_filename_prefix_boundary_avoids_nonsupplementary_match(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "nonsupplementary_figure_1.txt").write_text(
                "unrelated text\n", encoding="utf-8"
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_s_style_filename_prefix_boundary_avoids_nonsupplementary_match(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Fig. S1.\n", encoding="utf-8")
            (supplement / "nonsupplementary_figure_S1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )
        self.assertEqual([], report["files"][0]["labels"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_extended_data_s_style_reference_keeps_extended_kind(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Extended Data Figure S1.\n", encoding="utf-8")
            (supplement / "Extended_Data_Figure_1.txt").write_text(
                "Extended Data Figure 1: response\n", encoding="utf-8"
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            {"kind": "extended_data_figure", "number": 1},
            [
                {"kind": item["kind"], "number": item["number"]}
                for item in report["references"]
            ],
        )
        self.assertNotIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_extended_data_s_style_filename_keeps_extended_kind(self) -> None:
        auditor = load_auditor()

        labels = auditor.parse_filename_labels("Extended_Data_Figure_S1.png")

        self.assertEqual(
            [("extended_data_figure", 1)],
            [(label.kind, label.number) for label in labels],
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_supplementary_s_style_filename_keeps_supplementary_kind(self) -> None:
        auditor = load_auditor()

        labels = auditor.parse_filename_labels("Supplementary_Figure_S1.png")

        self.assertEqual(
            [("figure", 1)],
            [(label.kind, label.number) for label in labels],
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_binary_magic_with_unknown_extension_is_explicitly_unknown(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "Supplementary_Figure_1.foo").write_bytes(
                b"PK\x03\x04binary-container-without-nul"
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("UNKNOWN", report["summary"]["overall_status"])
        self.assertIn(
            "UNREADABLE_SUPPLEMENT_SOURCE",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_commented_latex_input_is_ignored(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "main.tex"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text(
                "% \\input{missing}\nSee Supplementary Figure 1.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Figure_1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("PASS", report["summary"]["overall_status"])
        self.assertNotIn("UNRESOLVED_LATEX_INCLUDE", {item["code"] for item in report["findings"]})

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_si_prefix_filename_matches_s_style_reference(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Fig. S1.\n", encoding="utf-8")
            (supplement / "SI_Fig1.png").write_bytes(b"image")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("PASS", report["summary"]["overall_status"])

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_bare_s_number_filename_matches_s_style_reference(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Fig. S1.\n", encoding="utf-8")
            (supplement / "S1.png").write_bytes(b"figure")

            report = auditor.audit_package(manuscript, supplement)

        self.assertEqual("PASS", report["summary"]["overall_status"])
        self.assertNotIn(
            "MISSING_REFERENCED_ITEM",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_s_style_range_expands_every_referenced_item(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Figs. S1-S3.\n", encoding="utf-8")
            (supplement / "Fig_S1.png").write_bytes(b"one")
            (supplement / "Fig_S3.png").write_bytes(b"three")

            report = auditor.audit_package(manuscript, supplement)

        missing = [
            item
            for item in report["findings"]
            if item["code"] == "MISSING_REFERENCED_ITEM"
        ]
        self.assertTrue(any("Supplementary Figure 2" in item["message"] for item in missing))
        self.assertIn(
            "FILE_NUMBER_GAP",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_unlabeled_readme_cannot_satisfy_a_cited_figure(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text("See Supplementary Figure 1.\n", encoding="utf-8")
            (supplement / "README.txt").write_text(
                "The package includes Supplementary Figure 1.\n",
                encoding="utf-8",
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertTrue(
            any(
                item["code"] == "MISSING_REFERENCED_ITEM"
                and "Supplementary Figure 1" in item["message"]
                for item in report["findings"]
            )
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_multiline_captions_preserve_numeric_mismatch_detection(self) -> None:
        auditor = load_auditor()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            manuscript = root / "manuscript.txt"
            supplement = root / "supplementary"
            supplement.mkdir()
            manuscript.write_text(
                "Supplementary Figure 1: Response\nwas 42%.\n",
                encoding="utf-8",
            )
            (supplement / "Supplementary_Figure_1.txt").write_text(
                "Supplementary Figure 1: Response\nwas 43%.\n",
                encoding="utf-8",
            )

            report = auditor.audit_package(manuscript, supplement)

        self.assertIn(
            "CAPTION_NUMERIC_MISMATCH",
            {item["code"] for item in report["findings"]},
        )

    @unittest.skipUnless(SCRIPT.is_file(), "production script not created yet")
    def test_plain_text_percent_does_not_hide_following_reference(self) -> None:
        auditor = load_auditor()

        references = auditor.parse_references(
            "Completion reached 100% then see Supplementary Figure 2.\n",
            "manuscript.txt",
        )

        self.assertEqual(
            ["Supplementary Figure 2"],
            [reference.label.display for reference in references],
        )


if __name__ == "__main__":
    unittest.main()
