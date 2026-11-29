from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.test import TestCase, override_settings

from transfer.domain_models.credentials import OAuthCredential
from transfer.services.common import ReauthorizationRequired, TransferError
from transfer.services.credential_service import load_payload, store_credential
from transfer.services.library_request_context import get_yandex_music_client


@override_settings(TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode())
class YandexMusicTokenRefreshTests(TestCase):
    fingerprint = "a" * 64

    def setUp(self):
        store_credential(
            self.fingerprint,
            "yandex_music",
            {
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "expires_in": 3600,
                "obtained_at": 100,
            },
            external_user_id="account-123",
        )

    @patch("transfer.services.library_request_context.YandexMusicClient")
    @patch("transfer.services.library_request_context.time.time", return_value=3500)
    @patch("transfer.services.library_request_context.refresh_yandex_music_token")
    def test_expiring_token_is_refreshed_and_rotated_pair_is_saved(
        self, refresh, _clock, client_class
    ):
        refresh.return_value = {
            "access_token": "new-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 7200,
            "token_type": "bearer",
        }

        get_yandex_music_client(self.fingerprint)

        refresh.assert_called_once_with("old-refresh")
        client_class.assert_called_once_with("new-access")
        _credential, payload = load_payload(self.fingerprint, "yandex_music")
        self.assertEqual(payload["access_token"], "new-access")
        self.assertEqual(payload["refresh_token"], "rotated-refresh")
        self.assertEqual(payload["expires_in"], 7200)
        self.assertEqual(payload["obtained_at"], 3500)

    @patch("transfer.services.library_request_context.YandexMusicClient")
    @patch(
        "transfer.services.library_request_context.time.time",
        return_value=90 * 24 * 60 * 60 + 101,
    )
    @patch("transfer.services.library_request_context.refresh_yandex_music_token")
    def test_long_lived_token_is_refreshed_after_90_days(
        self, refresh, _clock, client_class
    ):
        credential, payload = load_payload(self.fingerprint, "yandex_music")
        payload["obtained_at"] = 100
        payload["expires_in"] = 365 * 24 * 60 * 60
        store_credential(self.fingerprint, "yandex_music", payload, credential.external_user_id)
        refresh.return_value = {
            "access_token": "renewed-access",
            "refresh_token": "renewed-refresh",
            "expires_in": 365 * 24 * 60 * 60,
            "token_type": "bearer",
        }

        get_yandex_music_client(self.fingerprint)

        refresh.assert_called_once_with("old-refresh")
        client_class.assert_called_once_with("renewed-access")

    @patch("transfer.services.library_request_context.YandexMusicClient")
    @patch("transfer.services.library_request_context.time.time", return_value=1000)
    @patch("transfer.services.library_request_context.refresh_yandex_music_token")
    def test_token_with_sufficient_lifetime_is_not_refreshed(
        self, refresh, _clock, client_class
    ):
        credential, payload = load_payload(self.fingerprint, "yandex_music")
        payload["obtained_at"] = 900
        payload["expires_in"] = 3600
        store_credential(self.fingerprint, "yandex_music", payload, credential.external_user_id)

        get_yandex_music_client(self.fingerprint)

        refresh.assert_not_called()
        client_class.assert_called_once_with("old-access")

    @patch("transfer.services.library_request_context.refresh_yandex_music_token")
    def test_revoked_refresh_token_deletes_credential(self, refresh):
        refresh.side_effect = ReauthorizationRequired("revoked")

        with self.assertRaises(ReauthorizationRequired):
            get_yandex_music_client(self.fingerprint)

        self.assertFalse(
            OAuthCredential.objects.filter(
                session_fingerprint=self.fingerprint, provider="yandex_music"
            ).exists()
        )

    @patch("transfer.services.library_request_context.refresh_yandex_music_token")
    def test_temporary_refresh_failure_keeps_existing_credential(self, refresh):
        refresh.side_effect = TransferError("temporary network failure")

        with self.assertRaises(TransferError):
            get_yandex_music_client(self.fingerprint)

        self.assertTrue(
            OAuthCredential.objects.filter(
                session_fingerprint=self.fingerprint, provider="yandex_music"
            ).exists()
        )


class YandexMusicRefreshEndpointTests(TestCase):
    @patch("transfer.services.yandex_music_auth.requests.post")
    def test_refresh_request_uses_public_music_oauth_client(self, post):
        response = Mock(status_code=200)
        response.json.return_value = {
            "access_token": "new-access",
            "refresh_token": "new-refresh",
            "expires_in": 3600,
            "token_type": "bearer",
        }
        post.return_value = response

        from transfer.services.yandex_music_auth import refresh_yandex_music_token

        result = refresh_yandex_music_token("old-refresh")

        self.assertEqual(result["refresh_token"], "new-refresh")
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["data"]["grant_type"], "refresh_token")
        self.assertEqual(kwargs["data"]["refresh_token"], "old-refresh")
        self.assertEqual(
            kwargs["data"]["client_id"], "23cabbbdc6cd418abb4b39c32c41195d"
        )
        self.assertNotIn("client_secret", kwargs["data"])
        self.assertEqual(kwargs["timeout"], (5, 15))
        self.assertFalse(kwargs["allow_redirects"])

    @patch("transfer.services.yandex_music_auth.requests.post")
    def test_invalid_grant_requires_reauthorization(self, post):
        response = Mock(status_code=400)
        response.json.return_value = {"error": "invalid_grant"}
        post.return_value = response

        from transfer.services.yandex_music_auth import refresh_yandex_music_token

        with self.assertRaises(ReauthorizationRequired):
            refresh_yandex_music_token("expired-refresh")

    @patch("transfer.services.yandex_music_auth.requests.post")
    def test_network_failure_is_retryable_and_does_not_claim_revocation(self, post):
        import requests

        from transfer.services.yandex_music_auth import refresh_yandex_music_token

        post.side_effect = requests.Timeout("timeout")

        with self.assertRaises(TransferError):
            refresh_yandex_music_token("refresh")
