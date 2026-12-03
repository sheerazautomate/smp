"""``_goto`` must ride out transient navigation failures without giving up early.

Repeated workflow failures showed the portal stopping its answer to the runner
entirely: two 45-second ``page.goto`` timeouts, then exit 2 with no bundle.
These tests pin the retry count, the growing backoff, and the fast-fail rules
for 429 (rate limiting) and other 4xx answers, which retrying cannot fix.
"""

import unittest
from unittest import mock

from smp_extractor import collector
from smp_extractor.collector import ExtractionError, RateLimitedError, _goto


class _Response:
    def __init__(self, status):
        self.status = status


class _Page:
    """Minimal page object: scripted goto outcomes, inert settle helpers."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def goto(self, url, wait_until=None, timeout=None):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def wait_for_load_state(self, state=None, timeout=None):
        return None

    def wait_for_timeout(self, milliseconds):
        return None


class GotoRetryTests(unittest.TestCase):
    def setUp(self):
        # Never really sleep in tests; record the backoff schedule instead.
        patcher = mock.patch.object(collector.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_transient_timeout_recovers_on_the_last_allowed_attempt(self):
        page = _Page(
            [TimeoutError("Timed out"), TimeoutError("Timed out"), _Response(200)]
        )
        response = _goto(page, "https://portal.example/", 45000)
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
            _goto(page, "https://portal.example/", 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_server_error_is_retried_then_reported(self):
        page = _Page([_Response(503)] * collector.GOTO_ATTEMPTS)
        with self.assertRaisesRegex(ExtractionError, "HTTP 503"):
            _goto(page, "https://portal.example/", 45000)
        self.assertEqual(page.calls, collector.GOTO_ATTEMPTS)

    def test_rate_limit_fails_fast_without_retry(self):
        page = _Page([_Response(429), _Response(200)])
        with self.assertRaises(RateLimitedError):
            _goto(page, "https://portal.example/", 45000)
        self.assertEqual(page.calls, 1)
        self.sleep.assert_not_called()

    def test_client_error_fails_fast_without_retry(self):
        page = _Page([_Response(404), _Response(200)])
        with self.assertRaisesRegex(ExtractionError, "HTTP 404"):
            _goto(page, "https://portal.example/", 45000)
        self.assertEqual(page.calls, 1)

    def test_success_on_a_later_attempt_skips_the_remaining_backoff(self):
        page = _Page([TimeoutError("Timed out"), _Response(200)])
        _goto(page, "https://portal.example/", 45000)
        self.assertEqual(page.calls, 2)
        self.assertEqual(self.sleep.call_count, 1)
        self.assertEqual(self.sleep.call_args_list[0].args[0], 1.5)


if __name__ == "__main__":
    unittest.main()