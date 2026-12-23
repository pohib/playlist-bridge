# ruff: noqa: I001
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import reverse

from transfer.models import AdminAuditEvent, UserSecurityEvent


TEST_CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "login-throttle-tests",
    }
}


@override_settings(CACHES=TEST_CACHES)
class LoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="staff-login",
            password="Correct-password-123!",
            is_staff=True,
        )

    def tearDown(self):
        cache.clear()

    @staticmethod
    def _render_login(_request, _template, context, status=200):
        errors = " ".join(str(error) for error in context["form"].non_field_errors())
        return HttpResponse(errors, status=status)

    def _login(self, password, *, remote_addr="203.0.113.10", username="staff-login"):
        with patch("transfer.auth_views.render", side_effect=self._render_login):
            return self.client.post(
                reverse("login"),
                {"username": username, "password": password},
                REMOTE_ADDR=remote_addr,
            )

    def test_login_does_not_reflect_untrusted_next_query_parameter(self):
        payload = '"><svg/onload=alert(1)>'

        with patch("transfer.auth_views.render", side_effect=self._render_login):
            response = self.client.get(reverse("login"), {"next": payload})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, payload)
        self.assertNotContains(response, "name=\"next\"")

    def test_login_ignores_external_next_redirect_after_authentication(self):
        response = self.client.post(
            reverse("login"),
            {
                "username": "staff-login",
                "password": "Correct-password-123!",
                "next": "https://attacker.example/",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("dashboard"))

    def test_five_failed_attempts_temporarily_block_login_for_same_ip_and_username(self):
        for _ in range(5):
            response = self._login("wrong-password")
            self.assertEqual(response.status_code, 200)

        response = self._login("Correct-password-123!")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Слишком много неудачных попыток входа")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(
            AdminAuditEvent.objects.filter(action="auth.login_failed").count(),
            5,
        )
        self.assertEqual(
            AdminAuditEvent.objects.filter(action="auth.login_throttled").count(),
            1,
        )

    def test_successful_login_is_not_blocked_without_failed_attempts(self):
        response = self._login("Correct-password-123!")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("dashboard"))
        security_event = UserSecurityEvent.objects.get(user=self.user)
        self.assertEqual(security_event.event_type, UserSecurityEvent.EventType.LOGIN_SUCCEEDED)
        self.assertEqual(security_event.ip_address, "203.0.113.10")
        event = AdminAuditEvent.objects.get(action="auth.login_succeeded")
        self.assertEqual(event.actor, self.user)
        self.assertEqual(event.target_id, str(self.user.pk))
        self.assertIn("ip_fingerprint", event.metadata)

    def test_failures_from_another_ip_do_not_lock_the_legitimate_client(self):
        for _ in range(5):
            self._login("wrong-password", remote_addr="203.0.113.11")

        response = self._login("Correct-password-123!", remote_addr="203.0.113.12")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("dashboard"))

    def test_throttle_message_does_not_disclose_whether_account_exists(self):
        for _ in range(5):
            self._login("wrong-password", username="not-a-real-account")

        response = self._login("wrong-password", username="not-a-real-account")
        self.assertContains(response, "Слишком много неудачных попыток входа")
        self.assertNotContains(response, "не существует")

    def test_failed_staff_login_audit_does_not_store_credentials_or_plaintext_ip(self):
        self._login("Never-store-this-password", remote_addr="203.0.113.77")
        security_event = UserSecurityEvent.objects.get(user=self.user)
        self.assertEqual(security_event.ip_address, "203.0.113.77")
        self.assertEqual(security_event.event_type, UserSecurityEvent.EventType.LOGIN_FAILED)
        event = AdminAuditEvent.objects.get(action="auth.login_failed")
        self.assertIsNone(event.actor)
        self.assertEqual(event.target_id, str(self.user.pk))
        serialized = str(event.metadata)
        self.assertNotIn("Never-store-this-password", serialized)
        self.assertNotIn("staff-login", serialized)
        self.assertNotIn("203.0.113.77", serialized)
        self.assertEqual(event.metadata["reason"], "invalid_credentials")

    def test_audit_storage_failure_does_not_block_successful_staff_login(self):
        with patch(
            "transfer.services.auth_security_audit.AdminAuditEvent.objects.create",
            side_effect=RuntimeError("audit database unavailable"),
        ):
            response = self._login("Correct-password-123!")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], reverse("dashboard"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.user.pk)


class LoginThrottleBoundaryTests(TestCase):
    @override_settings(CACHES=TEST_CACHES)
    def test_ip_limit_applies_across_distinct_usernames(self):
        from django.test import RequestFactory

        from transfer.services.login_throttle import (
            IP_FAILURE_LIMIT,
            login_is_throttled,
            record_login_failure,
        )

        cache.clear()
        request = RequestFactory().post(
            "/accounts/login/",
            REMOTE_ADDR="203.0.113.44",
            HTTP_X_FORWARDED_FOR="198.51.100.99",
        )
        for index in range(IP_FAILURE_LIMIT):
            record_login_failure(request, f"synthetic-user-{index}")

        self.assertTrue(login_is_throttled(request, "another-synthetic-user"))
        cache.clear()

    @override_settings(CACHES=TEST_CACHES)
    def test_username_pair_key_is_case_and_whitespace_normalized(self):
        from django.test import RequestFactory

        from transfer.services.login_throttle import _keys

        request = RequestFactory().post(
            "/accounts/login/",
            REMOTE_ADDR="203.0.113.45",
        )
        self.assertEqual(
            _keys(request, "  Staff-Login "),
            _keys(request, "staff-login"),
        )

    @override_settings(CACHES=TEST_CACHES)
    def test_forwarded_for_header_does_not_change_throttle_identity(self):
        from django.test import RequestFactory

        from transfer.services.login_throttle import _keys

        first = RequestFactory().post(
            "/accounts/login/",
            REMOTE_ADDR="203.0.113.46",
            HTTP_X_FORWARDED_FOR="198.51.100.1",
        )
        second = RequestFactory().post(
            "/accounts/login/",
            REMOTE_ADDR="203.0.113.46",
            HTTP_X_FORWARDED_FOR="198.51.100.2",
        )
        self.assertEqual(_keys(first, "user"), _keys(second, "user"))


class RegistrationPasswordPolicyTests(TestCase):
    def _form(self, *, username, password):
        from transfer.forms import AccountCreationForm

        return AccountCreationForm(data={
            "username": username,
            "email": f"{username}@example.invalid",
            "password1": password,
            "password2": password,
        })

    def test_registration_rejects_common_password(self):
        form = self._form(username="lab-policy-common", password="password")
        self.assertFalse(form.is_valid())
        self.assertIn("password2", form.errors)

    def test_registration_rejects_password_below_minimum_length(self):
        form = self._form(username="lab-policy-short", password="Ab1!")
        self.assertFalse(form.is_valid())
        self.assertIn("password2", form.errors)

    def test_registration_accepts_a_non_common_password_that_meets_policy(self):
        form = self._form(
            username="lab-policy-valid",
            password="Correct-Horse-Battery-42!",
        )
        self.assertTrue(form.is_valid(), form.errors)
