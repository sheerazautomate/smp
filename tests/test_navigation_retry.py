"""``_goto`` must ride out transient and *partial* navigation failures.

Repeated workflow failures showed the portal answering the runner's ``curl``
preflight with a 200 in ~2 s while ``page.goto(..., wait_until="domcontentloaded")``
sat for the full 45-second timeout and failed the run three times in a row. The
HTML had arrived; the portal's third-party scripts never finished loading, so
the load state never advanced.

These tests pin the resulting contract:

* navigation is judged on the *response* and the live document, so a committed
  2xx page whose load state never settles is still captured;
* a navigation that never commits a usable document still fails after all
  attempts, with the per-attempt error names in the message;
* 429 and other 4xx answers still fail fast without retrying;
* server errors are still retried;
* a single navigation attempt is bounded and cannot silently wait the whole
  navigation timeout again.
"""

import unittest
from unittest import mock

from smp_extractor import collector
from smp_extractor.collector import ExtractionError, RateLimitedError, _goto

URL = "https://portal.example/school-detail/32230155"


class _Response:
    def __init__(self, status):
        self.status = status


class _Page:
    """Minimal page object: scripted goto outcomes plus the resulting DOM state.

    ``states`` is parallel to ``outcomes``: the document state the browser is
    left in after that navigation. The default (no body, still loading) is a
    navigation that never committed, which must count as a failure.
    """

    def __init__(self, outcomes, states=None, url=URL):
        self.outcomes = list(outcomes)
        self.states = list(states or [])
        self.calls = 0
        self.timeouts = []
        self.url = url
        self.state = {"body": False, "readyState": "loading", "tables": 0}

    def goto(self, url, wait_until=None, timeout=None):
        index = self.calls
        self.calls += 1
        self.timeouts.append(timeout)
        if index < len(self.states):
            self.state = {"body": False, "readyState": "loading", "tables": 0}
            self.state.update(self.states[index])
        outcome = self.outcomes[index] if index < len(self.outcomes) else _Response(200)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    # ---- inert Playwright surface -----------------------------------
    def wait_for_load_state(self, state=None, timeout=None):
        return None

    def wait_for_timeout(self, milliseconds):
        return None

    def wait_for_selector(self, selector, state=None, timeout=None):
        if not self.state.get("tables"):
            raise TimeoutError("no table")

    def locator(self, selector):
        page = self

        class _Locator:
            def count(self):
                return page.state.get("tables", 0)

            @property
            def first(self):
                return self

        return _Locator()

    def evaluate(self, script):
        if "document && document.body" in script:
            return {
                "body": bool(self.state.get("body")),
                "readyState": str(self.state.get("readyState") or ""),
            }
        raise AssertionError(f"unexpected script: {script[:60]}")


LIVE = {"body": True, "readyState": "loading", "tables": 6}


class GotoRetryTests(unittest.TestCase):
    def setUp(self):
        # Never really sleep in tests; record the backoff schedule instead.
        patcher = mock.patch.object(collector.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_transient_timeout_recovers_on_the_last_allowed_attempt(self):
        page = _Page(
            [TimeoutError("Timed out"), TimeoutError("Timed out"), _Response(200)],
            states=[{}, {}, LIVE],
        )
        response = _goto(page, URL, 45000)
        self.assertEqual(response.status, 200)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)
        self.assertEqual(
            [call.args[0] for call in self.sleep.call_args_list],
            list(collector.GOTO_BACKOFF_SECONDS),
        )

    def test_persistent_timeout_fails_only_after_all_attempts(self):
        page = _Page([TimeoutError("Timed out")] * collector.GOTO_ATTEMPTS)
        with self.assertRaisesRegex(
            ExtractionError, f"after {collector.GOTO_ATTEMPTS} attempts"
        ):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_committed_response_with_a_slow_load_state_is_accepted(self):
        """The regression: a committed 200 whose load state never settles is usable."""
        page = _Page([TimeoutError("Timed out")] * 3, states=[LIVE, LIVE, LIVE])
        response = _goto(page, URL, 45000)
        self.assertIsNone(response)  # goto never returned a response object
        self.assertEqual(page.calls, 1)  # salvaged on the first attempt
        self.sleep.assert_not_called()  # no backoff: this was not a failure

    def test_response_object_with_a_slow_load_state_is_accepted(self):
        page = _Page([TimeoutError("Timed out")], states=[LIVE])
        _goto(page, URL, 45000)
        self.assertEqual(page.calls, 1)

    def test_timeout_without_a_committed_document_still_fails(self):
        page = _Page([TimeoutError("Timed out")] * collector.GOTO_ATTEMPTS)
        with self.assertRaisesRegex(ExtractionError, "TimeoutError"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_timeout_on_a_page_from_another_school_still_fails(self):
        """A stale document must never be salvaged as this school's page."""
        page = _Page(
            [TimeoutError("Timed out")] * collector.GOTO_ATTEMPTS,
            states=[LIVE, LIVE, LIVE],
            url="https://portal.example/school-detail/32230183",
        )
        with self.assertRaisesRegex(ExtractionError, "TimeoutError"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_timeout_on_a_fully_loaded_page_without_tables_still_fails(self):
        page = _Page(
            [TimeoutError("Timed out")] * collector.GOTO_ATTEMPTS,
            states=[
                {"body": True, "readyState": "complete", "tables": 0},
            ]
            * collector.GOTO_ATTEMPTS,
        )
        with self.assertRaisesRegex(ExtractionError, "TimeoutError"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_timeout_on_a_committed_page_without_tables_still_fails(self):
        page = _Page(
            [TimeoutError("Timed out")] * collector.GOTO_ATTEMPTS,
            states=[{"body": True, "readyState": "interactive", "tables": 0}]
            * collector.GOTO_ATTEMPTS,
        )
        with self.assertRaisesRegex(ExtractionError, "TimeoutError"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_server_error_is_retried_then_reported(self):
        page = _Page([_Response(503)] * collector.GOTO_ATTEMPTS)
        with self.assertRaisesRegex(ExtractionError, "HTTP 503"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_rate_limit_fails_fast_without_retry(self):
        page = _Page([_Response(429), _Response(200)])
        with self.assertRaises(RateLimitedError):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, 1)
        self.sleep.assert_not_called()

    def test_client_error_fails_fast_without_retry(self):
        page = _Page([_Response(404), _Response(200)])
        with self.assertRaisesRegex(ExtractionError, "HTTP 404"):
            _goto(page, URL, 45000)
        self.assertEqual(page.calls, 1)

    def test_success_on_a_later_attempt_skips_the_remaining_backoff(self):
        page = _Page([TimeoutError("Timed out"), _Response(200)], states=[{}, LIVE])
        _goto(page, URL, 45000)
        self.assertEqual(page.calls, 2)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertEqual(self.sleep.call_args_list[0].args[0], 1.5)

    def test_first_wait_is_short_and_independent_of_the_navigation_timeout(self):
        """A 45 s timeout must not become a 45 s wait before each retry."""
        page = _Page([_Response(200)], states=[LIVE])
        _goto(page, URL, 45000)
        self.assertEqual(len(page.timeouts), 1)
        self.assertLessEqual(page.timeouts[0], collector.GOTO_FIRST_WAIT_MAX_MS)
        self.assertGreaterEqual(page.timeouts[0], collector.GOTO_FIRST_WAIT_MIN_MS)

    def test_first_wait_scales_with_the_timeout_inside_its_bounds(self):
        self.assertEqual(collector._first_wait_ms(1000), collector.GOTO_FIRST_WAIT_MIN_MS)
        self.assertEqual(collector._first_wait_ms(10**9), collector.GOTO_FIRST_WAIT_MAX_MS)


if __name__ == "__main__":
    unittest.main()
