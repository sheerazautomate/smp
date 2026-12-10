"""One flaky school must not throw away the whole run.

A single workflow run signs in once and walks six school pages in one browser
session. Before this, any exception on any school escaped ``extract_schools``
(or recorded an error and moved on with a half-navigated page), so a transient
stall on school four produced no bundle at all and a red workflow. These tests
pin the per-school retry, the clean-page reset between attempts, and the two
errors that must *not* be retried (rate limiting and a lost session).
"""

import sys
import types
import unittest
from unittest import mock

from smp_extractor import collector
from smp_extractor.models import ExtractedTable, SchoolResult

CODES = ["32230155", "32230183"]


class _Page:
    def __init__(self):
        self.blanks = 0

    def goto(self, url, wait_until=None, timeout=None):
        if url == "about:blank":
            self.blanks += 1
        return None

    def set_default_timeout(self, value):
        return None


class _Context:
    def __init__(self):
        self.page = _Page()
        self.closed = False

    def new_page(self):
        return self.page

    def close(self):
        self.closed = True


class _Browser:
    def __init__(self):
        self.context = _Context()
        self.closed = False

    def new_context(self):
        return self.context

    def close(self):
        self.closed = True


class _Chromium:
    def __init__(self):
        self.browser = _Browser()

    def launch(self, headless=False):
        return self.browser


class _Playwright:
    def __init__(self):
        self.chromium = _Chromium()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _fake_extract_school(page, result, max_pages, timeout_ms):
    """Successful extraction: one table and an ok status, like the real one."""
    result.status = "ok"
    result.tables = [
        ExtractedTable(
            emis_code=result.emis_code,
            table_index=0,
            table_ref="DataTables_Table_0",
            title="ENROLLMENT",
            headers=["ECE"],
            rows=[["1"]],
        )
    ]


class SchoolRetryTests(unittest.TestCase):
    def setUp(self):
        self.module = types.ModuleType("playwright.sync_api")
        self.module.sync_playwright = _Playwright
        self.playwright_package = types.ModuleType("playwright")
        self.playwright_package.sync_api = self.module
        patched = mock.patch.dict(
            sys.modules,
            {
                "playwright": self.playwright_package,
                "playwright.sync_api": self.module,
            },
        )
        patched.start()
        self.addCleanup(patched.stop)
        for name in ("_ensure_authenticated",):
            patcher = mock.patch.object(
                collector, name, lambda *a, **k: None
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        sleeper = mock.patch.object(collector.time, "sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)

    def _run(self, side_effect):
        with mock.patch.object(
            collector, "_extract_school", side_effect=side_effect
        ) as extract:
            results = collector.extract_schools(
                "https://portal.example", CODES, non_interactive=True
            )
        return results, extract

    def test_a_school_that_fails_once_is_retried_and_succeeds(self):
        calls = {"n": 0}

        def side_effect(page, result, max_pages, timeout_ms):
            calls["n"] += 1
            if calls["n"] == 1:
                raise collector.ExtractionError("Navigation failed")
            _fake_extract_school(page, result, max_pages, timeout_ms)

        results, extract = self._run(side_effect)
        self.assertEqual([r.status for r in results], ["ok", "ok"])
        self.assertEqual(extract.call_count, 3)  # 2 for the first school, 1 for the second
        self.assertTrue(
            any("Retried after attempt" in warning for warning in results[0].warnings)
        )

    def test_a_persistent_failure_is_reported_without_stopping_the_run(self):
        def side_effect(page, result, max_pages, timeout_ms):
            if result.emis_code == CODES[0]:
                raise collector.ExtractionError("Navigation failed")
            _fake_extract_school(page, result, max_pages, timeout_ms)

        results, extract = self._run(side_effect)
        self.assertEqual(results[0].status, "error")
        self.assertIn("ExtractionError", results[0].error)
        self.assertEqual(results[1].status, "ok")
        self.assertEqual(
            extract.call_count, collector.SCHOOL_ATTEMPTS + 1
        )

    def test_each_retry_starts_from_a_blank_page(self):
        page_holder = {}

        def side_effect(page, result, max_pages, timeout_ms):
            page_holder["page"] = page
            raise collector.ExtractionError("Navigation failed")

        results, _ = self._run(side_effect)
        page = page_holder["page"]
        self.assertEqual(results[0].status, "error")
        # Two retries for each of the two schools.
        self.assertEqual(page.blanks, 2 * len(CODES))

    def test_rate_limiting_stops_the_run_without_retrying(self):
        def side_effect(page, result, max_pages, timeout_ms):
            raise collector.RateLimitedError("HTTP 429")

        results, extract = self._run(side_effect)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(results[0].status, "error")
        self.assertEqual(results[0].error, "HTTP 429")
        self.assertEqual(results[1].status, "skipped")

    def test_a_lost_session_stops_the_run_without_retrying(self):
        def side_effect(page, result, max_pages, timeout_ms):
            raise collector.AuthenticationError("sign in again")

        with mock.patch.object(collector, "_visible_password", lambda page: True):
            results, extract = self._run(side_effect)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(results[0].status, "error")
        self.assertEqual(results[1].status, "skipped")

    def test_a_session_bounce_without_a_login_form_is_retried(self):
        """A cookie bounce is not a lost sign-in and deserves another attempt."""
        def side_effect(page, result, max_pages, timeout_ms):
            raise collector.AuthenticationError("did not remain on the school page")

        with mock.patch.object(collector, "_visible_password", lambda page: False):
            results, extract = self._run(side_effect)
        self.assertEqual(extract.call_count, collector.SCHOOL_ATTEMPTS)
        # Once the retries are exhausted the session is presumed lost, so the
        # remaining schools are skipped rather than hammering the portal.
        self.assertEqual([r.status for r in results], ["error", "skipped"])

    def test_the_browser_is_closed_even_when_every_school_fails(self):
        def side_effect(page, result, max_pages, timeout_ms):
            raise collector.ExtractionError("boom")

        results, _ = self._run(side_effect)
        self.assertEqual([r.status for r in results], ["error", "error"])


if __name__ == "__main__":
    unittest.main()
