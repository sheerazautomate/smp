"""``ok`` / ``unstable`` / ``incomplete`` must mean different things.

The 2026-12-09 bundle was complete — every table matched the portal's own
"Showing 1 to N of N entries" total — yet each school carried warnings like
"Could not activate a pagination control (TimeoutError)" because a table had
been finished by the "show all" length selector instead of by clicking through
pages. The workflow reported success while the manifest made the data look
partial, and there was no status that said "data whole, controls flaky".

These tests pin the three states:

* ``ok`` — data complete, no capture warnings;
* ``unstable`` — data complete, but a UI control could not be driven;
* ``incomplete`` — rows missing.
"""

import unittest

from smp_extractor.collector import (
    _has_capture_warnings,
    _report_incomplete,
    _tag_view_pagers,
)
from smp_extractor.models import ExtractedTable, SchoolResult


def _complete_table(code="32230155"):
    table = ExtractedTable(
        emis_code=code,
        table_index=0,
        table_ref="DataTables_Table_0",
        title="CONSUMPTION",
        headers=["Sr#", "Date"],
        rows=[["1", "01-12-2026"], ["2", "02-12-2026"]],
    )
    table.rows_expected = 2
    return table


class StatusTests(unittest.TestCase):
    def test_capture_warnings_are_recognised(self):
        self.assertTrue(_has_capture_warnings(["Could not activate or verify tab: Milk."]))
        self.assertTrue(
            _has_capture_warnings(
                ["Could not activate a pagination control (TimeoutError)."]
            )
        )
        self.assertTrue(
            _has_capture_warnings(
                ["A pagination control did not change the rendered tables; stopped that control."]
            )
        )

    def test_retry_notes_are_not_capture_warnings(self):
        self.assertFalse(
            _has_capture_warnings(
                ["Retried after attempt 1 failed (ExtractionError)."]
            )
        )

    def test_a_complete_table_with_a_flaky_control_is_unstable(self):
        # Mirrors _extract_school's tail without a browser.
        result = SchoolResult(emis_code="32230155", url="https://portal.example")
        result.tables = [_complete_table()]
        result.warnings = ["Could not activate a pagination control (TimeoutError)."]
        _report_incomplete(result)
        self.assertFalse(result.incomplete_tables)
        # The pipeline applies the same rules as _extract_school:
        status = "incomplete" if result.incomplete_tables else (
            "unstable" if _has_capture_warnings(result.warnings) else "ok"
        )
        self.assertEqual(status, "unstable")

    def test_missing_rows_are_incomplete_even_with_capture_warnings(self):
        result = SchoolResult(emis_code="32230155", url="https://portal.example")
        table = _complete_table()
        table.rows_expected = 9
        result.tables = [table]
        result.warnings = ["Could not activate a pagination control (TimeoutError)."]
        _report_incomplete(result)
        status = "incomplete" if result.incomplete_tables else (
            "unstable" if _has_capture_warnings(result.warnings) else "ok"
        )
        self.assertEqual(status, "incomplete")
        self.assertTrue(
            any("Incomplete table capture" in warning for warning in result.warnings)
        )

    def test_a_tab_that_could_not_be_opened_is_incomplete(self):
        """The portal showed 6 tables per school; a 5-table export is a gap.

        On 2026-12-10 06:27 every school reported "Could not activate or verify
        tab: Biscuit" and shipped 5 tables; the run was green because the
        missing view was only a warning.
        """
        result = SchoolResult(emis_code="32230155", url="https://portal.example")
        result.tables = [_complete_table()]
        result.uncaptured_views = ["Biscuit"]
        _report_incomplete(result)
        self.assertTrue(
            any("could not be opened" in warning for warning in result.warnings)
        )
        status = "incomplete" if (result.incomplete_tables or result.uncaptured_views) else "ok"
        self.assertEqual(status, "incomplete")

    def test_a_clean_capture_is_ok(self):
        result = SchoolResult(emis_code="32230155", url="https://portal.example")
        result.tables = [_complete_table()]
        _report_incomplete(result)
        status = "incomplete" if result.incomplete_tables else (
            "unstable" if _has_capture_warnings(result.warnings) else "ok"
        )
        self.assertEqual(status, "ok")


if __name__ == "__main__":
    unittest.main()
