from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from transfer.services.common import TransferError
from transfer.services.yandex_music_auth import (
    poll_yandex_device_token,
    request_yandex_device_code,
)


class YandexMusicDeviceAuthTests(SimpleTestCase):
    @patch("yandex_music.Client")
    def test_requests_device_code_without_collecting_account_password(self, client_class):
        client = client_class.return_value
        client.request_device_code.return_value = SimpleNamespace(
            device_code="private-device-code",
            user_code="ABCD-EFGH",
            verification_url="https://oauth.yandex.ru/device",
            expires_in=600,
            interval=5,
        )

        result = request_yandex_device_code()

        self.assertEqual(result["device_code"], "private-device-code")
        self.assertEqual(result["user_code"], "ABCD-EFGH")
        self.assertEqual(result["verification_url"], "https://oauth.yandex.ru/device")
        self.assertEqual(result["interval"], 5)
        client.request_device_code.assert_called_once()
        kwargs = client.request_device_code.call_args.kwargs
        self.assertEqual(kwargs["device_name"], "Playlist Bridge")
        self.assertEqual(len(kwargs["device_id"]), 10)
        self.assertNotIn("password", result)

    @patch("yandex_music.Client")
    def test_pending_device_authorization_returns_none(self, client_class):
        client = client_class.return_value
        client.poll_device_token.return_value = None

        self.assertIsNone(poll_yandex_device_token("private-device-code"))
        client.poll_device_token.assert_called_once_with("private-device-code")

    @patch("yandex_music.Client")
    def test_completed_device_authorization_returns_token_payload(self, client_class):
        client = client_class.return_value
        client.poll_device_token.return_value = SimpleNamespace(
            access_token="access-secret",
            refresh_token="refresh-secret",
            expires_in=3600,
            token_type="bearer",
        )

        result = poll_yandex_device_token("private-device-code")

        self.assertEqual(result["access_token"], "access-secret")
        self.assertEqual(result["refresh_token"], "refresh-secret")
        self.assertEqual(result["expires_in"], 3600)
        self.assertEqual(result["token_type"], "bearer")

    @patch("yandex_music.Client")
    def test_provider_errors_are_returned_as_safe_messages(self, client_class):
        client = client_class.return_value
        client.request_device_code.side_effect = RuntimeError("sensitive provider response")

        with self.assertRaisesRegex(TransferError, "Не удалось начать вход"):
            request_yandex_device_code()

    @patch("yandex_music.Client")
    def test_poll_errors_are_returned_as_safe_messages(self, client_class):
        client = client_class.return_value
        client.poll_device_token.side_effect = RuntimeError("sensitive provider response")

        with self.assertRaisesRegex(TransferError, "Не удалось завершить вход"):
            poll_yandex_device_token("private-device-code")
