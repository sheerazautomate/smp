"""Sign-in must not hinge on one clickable submit control.

A live run failed with "Could not submit the detected login form" and exit 2
after the navigation fix let it reach the form at all: the first
``button[type=submit]`` existed but was never actionable (covered by an
overlay), so a single ``click`` timed out and the whole run was abandoned even
though pressing Enter — or submitting the form — would have signed in.
"""

import unittest
from unittest import mock

from smp_extractor import collector
from smp_extractor.collector import AuthenticationError, _submit_login

CREDS = ("user@example.test", "secret")


class _Control:
    def __init__(self, click_error=None):
        self.click_error = click_error
        self.clicked = False

    def count(self):
        return 1

    def is_visible(self):
        return True

    def click(self, timeout=None):
        if self.click_error is not None:
            raise self.click_error
        self.clicked = True


class _Field:
    def __init__(self, value_error=None, input_type="text"):
        self.value_error = value_error
        self.input_type = input_type
        self.value = ""
        self.pressed = False
        self.typed = False

    def fill(self, value, timeout=None):
        if self.value_error is not None:
            raise self.value_error
        self.value = value

    def click(self, timeout=None):
        return None

    def type(self, value, delay=None, timeout=None):
        self.typed = True
        self.value += value

    def press(self, key, timeout=None):
        self.pressed = True
        return None

    def evaluate(self, script, value=None):
        self.value = value


class _Locator:
    """One-element locator, plus the `nth`/attribute surface field discovery uses."""

    def __init__(self, control=None, field=None, inputs=None):
        self._control = control
        self._field = field
        self._inputs = inputs

    def count(self):
        if self._inputs is not None:
            return len(self._inputs)
        return 1 if (self._control or self._field) else 0

    def nth(self, index):
        return _Locator(field=self._inputs[index])

    def get_attribute(self, name):
        field = self._field
        if field is None:
            return None
        if name == "type":
            return field.input_type
        return {"name": "username", "autocomplete": "username"}.get(name)

    def is_visible(self):
        return True

    @property
    def first(self):
        return self

    def click(self, timeout=None):
        if self._field is not None:
            return None
        return self._control.click(timeout=timeout)

    def fill(self, value, timeout=None):
        return self._field.fill(value, timeout=timeout)

    def type(self, value, delay=None, timeout=None):
        return self._field.type(value, delay=delay, timeout=timeout)

    def press(self, key, timeout=None):
        return self._field.press(key, timeout=timeout)

    def evaluate(self, script, value=None):
        return self._field.evaluate(script, value)


class _Page:
    """Scripted page: a password field, a username field, and submit controls."""

    def __init__(self, submit_error=None, enter_works=False, form_submit_works=False,
                 password_state=(True,)):
        self.username = _Field()
        self.password = _Field(input_type="password")
        self.submit = _Control(click_error=submit_error)
        self.enter_works = enter_works
        self.form_submit_works = form_submit_works
        self.visible_password = list(password_state)
        self.evaluated = []

    def locator(self, selector):
        if selector == "input:visible":
            return _Locator(inputs=[self.username])
        if "password" in selector:
            return _Locator(field=self.password)
        if "submit" in selector or "button" in selector:
            return _Locator(control=self.submit)
        return _Locator(field=self.username)

    def get_by_role(self, role, name=None):
        return _Locator(control=self.submit)

    def wait_for_load_state(self, state=None, timeout=None):
        return None

    def wait_for_timeout(self, milliseconds):
        return None

    def evaluate(self, script, value=None):
        self.evaluated.append(script)
        if "requestSubmit" in script:
            return self.form_submit_works
        raise AssertionError(f"unexpected script: {script[:60]}")


class LoginSubmitTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(collector, "_get_credentials", lambda flag: CREDS)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.password_checks = []

        def _visible_password(page):
            page_state = self.password_checks
            index = min(len(page_state), len(page.visible_password) - 1)
            page_state.append(True)
            return page.visible_password[index]

        self.visible = mock.patch.object(
            collector, "_visible_password", lambda page: page.visible_password.pop(0)
        )
        self.visible.start()
        self.addCleanup(self.visible.stop)

    def test_a_normal_form_is_filled_and_submitted(self):
        page = _Page(submit_error=None, password_state=[False])
        _submit_login(page, non_interactive=True)
        self.assertEqual(page.username.value, CREDS[0])
        self.assertEqual(page.password.value, CREDS[1])
        self.assertTrue(page.submit.clicked)

    def test_a_form_whose_submit_control_is_not_actionable_falls_back_to_enter(self):
        page = _Page(submit_error=TimeoutError("not actionable"), password_state=[False])
        _submit_login(page, non_interactive=True)
        self.assertTrue(page.password.pressed)

    def test_enter_failing_falls_back_to_submitting_the_form(self):
        page = _Page(
            submit_error=TimeoutError("not actionable"),
            form_submit_works=True,
            password_state=[False],
        )
        page.password.press = lambda key, timeout=None: (_ for _ in ()).throw(
            TimeoutError("no Enter")
        )
        _submit_login(page, non_interactive=True)
        self.assertTrue(any("requestSubmit" in script for script in page.evaluated))

    def test_total_failure_reports_what_was_tried(self):
        page = _Page(
            submit_error=TimeoutError("not actionable"),
            form_submit_works=False,
            password_state=[True],
        )
        page.password.press = lambda key, timeout=None: (_ for _ in ()).throw(
            TimeoutError("no Enter")
        )
        with self.assertRaisesRegex(AuthenticationError, "Could not submit"):
            _submit_login(page, non_interactive=True)

    def test_a_field_that_rejects_fill_is_typed_instead(self):
        page = _Page(password_state=[False])
        page.password = _Field(value_error=TimeoutError("detached"))
        _submit_login(page, non_interactive=True)
        self.assertTrue(page.password.typed)

    def test_the_form_still_being_visible_after_submit_is_an_auth_error(self):
        page = _Page(password_state=[True])
        with self.assertRaisesRegex(AuthenticationError, "still shows a password field"):
            _submit_login(page, non_interactive=True)


if __name__ == "__main__":
    unittest.main()
