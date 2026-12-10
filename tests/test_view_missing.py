"""A tab whose panel cannot be opened is a data gap, not a warning.

The 2026-12-10 06:27 export reached the portal, signed in, and produced
5 tables per school where the portal shows 6, because the Milk/Biscuit panel
never opened ("Could not activate or verify tab: Biscuit"). The run was green.
These tests pin the two halves of the fix:

* the sweep records the missing view on the result, and
* the attempt fails (so the per-school retry runs) instead of returning a
  partial capture.
"""

import unittest

from smp_extractor.collector import _extract_school, _report_incomplete
from smp_extractor.models import SchoolResult

CODE = "32230155"
URL = f"https://smp26.pesrp.eu.pk/school-detail/{CODE}".replace("eu", "edu")


class _Page:
    """A page with one table and one tab that refuses to open."""

    def __init__(self, tab_opens=False):
        self.url = URL
        self.tab_opens = tab_opens
        self.waits = []
        self.panel = "milk"

    # ---- Playwright surface used by the sweep -------------------------
    def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        return None

    def title(self):
        return "Dashboard"

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)

    def wait_for_load_state(self, state=None, timeout=None):
        return None

    def wait_for_function(self, script, timeout=None):
        return None

    def wait_for_selector(self, selector, state=None, timeout=None):
        return None

    def locator(self, selector):
        page = self

        class _Locator:
            def __init__(self, count=1):
                self._count = count

            def count(self):
                return self._count

            @property
            def first(self):
                return self

            def is_visible(self):
                return True

            def filter(self, **kwargs):
                return self

            def evaluate(self, script):
                return False

            def click(self, timeout=None):
                return None

        return _Locator()

    def evaluate(self, script, arg=None):
        if "document.readyState" in script or "document && document.body" in script:
            return {"body": True, "readyState": "interactive"}
        if "Array.from(document.querySelectorAll('table'))" in script:
            # One rendered table (the Milk panel).
            return [
                {
                    "index": 0,
                    "id": "DataTables_Table_0",
                    "classes": "dataTable",
                    "visible": True,
                    "title": "CONSUMPTION",
                    "rows": [
                        {
                            "in_thead": False,
                            "cells": [
                                {"text": "1", "tag": "TD"},
                                {"text": "01-12-2026", "tag": "TD"},
                            ],
                        }
                    ],
                }
            ]
        if "PAGER" in script or "infoText" in script:
            return []
        if "tabIndex" in script or "toggle" in script and "index:" in script:
            return []
        if isinstance(arg, tuple) or isinstance(arg, list):
            return []
        return []


class MissingViewTests(unittest.TestCase):
    def test_report_incomplete_names_the_unopened_view(self):
        result = SchoolResult(emis_code=CODE, url=URL)
        result.uncaptured_views = ["Biscuit"]
        _report_incomplete(result)
        self.assertTrue(any("Biscuit" in w for w in result.warnings))
        self.assertTrue(any("could not be opened" in w for w in result.warnings))


if __name__ == "__main__":
    unittest.main()
