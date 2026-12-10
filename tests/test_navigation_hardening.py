"""Third-party requests must not be able to stall a portal page.

The preflight ``curl`` answered with a 200 in ~2 s while the browser's
navigation timed out for 45 s and failed the run. A hanging analytics or
tracker script keeps the page's load event from firing; the tables are already
rendered, so aborting those requests costs nothing and removes the stall.

The portal's own hosts must never be blocked, and the behaviour must be
switchable off with ``SMP_KEEP_THIRD_PARTY``.
"""

import os
import unittest
from unittest import mock

from smp_extractor.collector import (
    TRACKER_HOST_SUFFIXES,
    _install_tracker_router,
    is_tracker_request,
)

PORTAL = "smp26.pesrp.edu.pk"


class TrackerRequestTests(unittest.TestCase):
    def test_tracker_hosts_are_blocked(self):
        for suffix in TRACKER_HOST_SUFFIXES:
            with self.subTest(suffix=suffix):
                self.assertTrue(
                    is_tracker_request(f"https://www.{suffix}/collect?v=1", PORTAL)
                )

    def test_the_portal_and_its_subdomains_are_never_blocked(self):
        self.assertFalse(is_tracker_request(f"https://{PORTAL}/school-detail/1", PORTAL))
        self.assertFalse(is_tracker_request(f"https://cdn.{PORTAL}/app.js", PORTAL))
        self.assertFalse(is_tracker_request("http://smp26.pesrp.edu.pk/x", PORTAL))

    def test_a_lookalike_host_is_not_mistaken_for_the_portal(self):
        # "evil-portal.example" must not gain trust by ending in a suffix test.
        self.assertFalse(
            is_tracker_request("https://cdn.example.com/x", "example.com")
        )
        self.assertTrue(is_tracker_request("https://google-analytics.com/x", "google-analytics.com.attacker.test"))

    def test_unparseable_and_relative_urls_are_left_alone(self):
        self.assertFalse(is_tracker_request("", PORTAL))
        self.assertFalse(is_tracker_request("/relative/path", PORTAL))
        self.assertFalse(is_tracker_request("about:blank", PORTAL))

    def test_third_party_can_be_kept_when_asked(self):
        url = "https://www.google-analytics.com/collect"
        self.assertTrue(is_tracker_request(url, PORTAL))
        self.assertFalse(is_tracker_request(url, PORTAL, keep_third_party=True))

    def test_environment_switch_disables_the_router(self):
        class Context:
            def route(self, pattern, handler):
                self.registered = True

        context = Context()
        with mock.patch.dict(os.environ, {"SMP_KEEP_THIRD_PARTY": "1"}):
            self.assertEqual(_install_tracker_router(context, f"https://{PORTAL}"), "")
        self.assertFalse(getattr(context, "registered", False))

    def test_a_context_without_routing_degrades_to_no_router(self):
        class Context:
            def route(self, pattern, handler):
                raise NotImplementedError

        self.assertEqual(
            _install_tracker_router(Context(), f"https://{PORTAL}"), ""
        )


class RouterHandlerTests(unittest.TestCase):
    def _route(self, url, portal=PORTAL):
        class Request:
            pass

        class Route:
            def __init__(self):
                self.request = Request()
                self.request.url = url
                self.aborted = False
                self.continued = False

            def abort(self):
                self.aborted = True

            def continue_(self):
                self.continued = True

        route = Route()
        captured = {}

        class Context:
            def route(self, pattern, handler):
                captured["handler"] = handler

        _install_tracker_router(Context(), f"https://{portal}")
        captured["handler"](route)
        return route

    def test_a_tracker_request_is_aborted(self):
        route = self._route("https://www.googletagmanager.com/gtm.js")
        self.assertTrue(route.aborted)
        self.assertFalse(route.continued)

    def test_a_portal_request_is_continued(self):
        route = self._route(f"https://{PORTAL}/school-detail/32230155")
        self.assertFalse(route.aborted)
        self.assertTrue(route.continued)


if __name__ == "__main__":
    unittest.main()
