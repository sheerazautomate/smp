"""A hard extraction failure must leave evidence in the output directory.

When the portal stops answering, ``main()`` exits 2 without a bundle, and the
workflow's artifact upload previously found nothing — the run left no record of
why it failed. The failure report is deliberately a plain file at the output
root, not a directory containing ``run_manifest.json``, so
``publish_exports.py`` still reports "no completed export bundle" instead of
committing a failure report into ``data/exports``.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from smp_extractor import cli
from smp_extractor.collector import ExtractionError


class FailureReportTests(unittest.TestCase):
    def test_main_writes_failure_report_and_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "staging"
            error = ExtractionError("Navigation failed (TimeoutError) after 3 attempts.")
            with mock.patch.object(
                cli, "extract_schools", side_effect=error
            ):
                code = cli.main(["--non-interactive", "--output-dir", str(out)])

            self.assertEqual(code, 2)
            report_path = out / "failure_report.json"
            self.assertTrue(report_path.is_file())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["error_type"], "ExtractionError")
            self.assertEqual(report["error"], str(error))
            self.assertEqual(report["requested_codes"], list(cli.DEFAULT_CODES))
            self.assertIn("base_url", report)
            self.assertIn("generated_at_utc", report)
            # No bundle: the publish step must still find nothing to stage.
            self.assertFalse((out / "run_manifest.json").exists())

    def test_report_survives_a_failure_inside_bundle_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "staging"
            with mock.patch.object(cli, "extract_schools", return_value=[]), \
                 mock.patch.object(
                     cli, "write_export_bundle", side_effect=OSError("disk full")
                 ):
                code = cli.main(["--non-interactive", "--output-dir", str(out)])

            self.assertEqual(code, 2)
            self.assertTrue((out / "failure_report.json").is_file())

    def test_unwritable_output_directory_does_not_mask_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A *file* where the output directory must be: mkdir fails with
            # OSError, and the report write must degrade to a log line.
            blocker = Path(tmp) / "blocked"
            blocker.write_text("not a directory", encoding="utf-8")
            out = blocker / "staging"
            with mock.patch.object(
                cli, "extract_schools", side_effect=ExtractionError("boom")
            ):
                code = cli.main(["--non-interactive", "--output-dir", str(out)])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()