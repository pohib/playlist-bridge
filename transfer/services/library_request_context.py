"""Request-scoped library profile and provider credential helpers."""

import time

from django.conf import settings
from django.db import transaction

from ..domain_models.credentials import OAuthCredential
from ..models import LibraryProfile
from .common import ReauthorizationRequired, TransferError
from .credential_service import (
    decrypt_payload,
    encrypt_payload,
    get_access_token,
    get_session_fingerprint,
)
from .soundcloud_client import SoundCloudClient
from .spotify_client import SpotifyClient
from .yandex_music_auth import refresh_yandex_music_token
from .yandex_music_client import YandexMusicClient


def get_request_profile(request):
    """Return the library profile bound to the current user or anonymous session."""
    fingerprint = get_session_fingerprint(request)
    if getattr(request, "user", None) is not None and request.user.is_authenticated:
        profile = LibraryProfile.objects.filter(session_fingerprint=fingerprint).first()
        if profile:
            if profile.user_id != request.user.pk:
                profile.user = request.user
                profile.save(update_fields=["user"])
            return profile
        profile, _ = LibraryProfile.objects.get_or_create(
            user=request.user,
            defaults={"session_fingerprint": fingerprint},
        )
        return profile
    profile, _ = LibraryProfile.objects.get_or_create(session_fingerprint=fingerprint)
    return profile


def get_soundcloud_access(request):
    """Create the SoundCloud client and retrieve the current session token."""
    client = SoundCloudClient(
        settings.SOUNDCLOUD_CLIENT_ID,
        settings.SOUNDCLOUD_CLIENT_SECRET,
        settings.SOUNDCLOUD_REDIRECT_URI,
    )
    token, _ = get_access_token(get_session_fingerprint(request), "soundcloud", client)
    return client, token


def get_spotify_access(request):
    """Create the Spotify client and retrieve the current session token."""
    client = SpotifyClient(
        settings.SPOTIFY_CLIENT_ID,
        settings.SPOTIFY_CLIENT_SECRET,
        settings.SPOTIFY_REDIRECT_URI,
    )
    token, _ = get_access_token(get_session_fingerprint(request), "spotify", client)
    return client, token


def get_yandex_music_client(fingerprint):
    """Build a Yandex Music client, refreshing its OAuth token when necessary."""
    reauthorization_error = None
    access_token = None

    with transaction.atomic():
        credential = (
            OAuthCredential.objects.select_for_update()
            .filter(session_fingerprint=fingerprint, provider="yandex_music")
            .first()
        )
        if credential is None:
            raise TransferError("Сначала подключите Яндекс Музыку.")

        payload = decrypt_payload(credential.encrypted_payload)
        try:
            expires_in = int(payload.get("expires_in", 0) or 0)
            obtained_at = float(
                payload.get("obtained_at", credential.created_at.timestamp())
            )
        except (TypeError, ValueError, OverflowError):
            expires_in = 0
            obtained_at = 0

        # Yandex recommends refreshing long-lived OAuth tokens every three months.
        # Also refresh shortly before the provider's stated expiry.
        refresh_deadline = obtained_at + min(
            max(expires_in - 300, 0),
            90 * 24 * 60 * 60,
        )
        if not expires_in or time.time() >= refresh_deadline:
            refresh_token = payload.get("refresh_token")
            if not refresh_token:
                credential.delete()
                reauthorization_error = ReauthorizationRequired(
                    "Срок действия авторизации Яндекс Музыки истёк. Подключите аккаунт повторно."
                )
            else:
                try:
                    renewed = refresh_yandex_music_token(refresh_token)
                except ReauthorizationRequired as exc:
                    credential.delete()
                    reauthorization_error = exc
                else:
                    payload.update(renewed)
                    payload["obtained_at"] = time.time()
                    credential.encrypted_payload = encrypt_payload(payload)
                    credential.save(update_fields=["encrypted_payload", "updated_at"])

        if reauthorization_error is None:
            access_token = payload["access_token"]

    # Raise only after leaving atomic(), otherwise the deletion is rolled back.
    if reauthorization_error is not None:
        raise reauthorization_error

    return YandexMusicClient(access_token)

def get_yandex_music_access(request):
    """Return the current account's Yandex Music API client."""
    return get_yandex_music_client(get_session_fingerprint(request))
