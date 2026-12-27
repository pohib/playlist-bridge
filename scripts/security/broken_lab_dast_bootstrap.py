"""Seed synthetic fixtures for the intentionally vulnerable LAB DAST job."""
import hashlib
import hmac
import os
import uuid

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_vulnerable")

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferItem,
)

password = os.environ["DAST_PASSWORD"]
User = get_user_model()

users = {}
for username, is_staff in (
    ("lab_dast_owner", False),
    ("lab_dast_reader", False),
    ("lab_dast_staff", True),
):
    user, _ = User.objects.get_or_create(username=username)
    user.is_active = True
    user.is_staff = is_staff
    user.is_superuser = False
    user.set_password(password)
    user.save(update_fields=["is_active", "is_staff", "is_superuser", "password"])
    users[username] = user

# The test staff account must be able to enter the custom console.
# Keep this grant narrow: it is not a superuser and receives no broad role.
staff_user = users["lab_dast_staff"]
view_user_permission = Permission.objects.get(
    content_type__app_label="auth",
    codename="view_user",
)
staff_user.user_permissions.add(view_user_permission)

profiles = {}
for username in ("lab_dast_owner", "lab_dast_reader"):
    user = users[username]
    subject = f"broken-lab-dast:{user.pk}"
    fingerprint = hmac.new(
        settings.SECRET_KEY.encode(),
        subject.encode(),
        hashlib.sha256,
    ).hexdigest()
    profile, _ = LibraryProfile.objects.get_or_create(
        user=user,
        defaults={"session_fingerprint": fingerprint},
    )
    profiles[username] = profile

fixtures = (
    (
        uuid.UUID("30000000-0000-4000-8000-000000000001"),
        uuid.UUID("31000000-0000-4000-8000-000000000001"),
        "lab_dast_owner",
        "LAB DAST owner private playlist",
        "LAB DAST owner private track",
    ),
    (
        uuid.UUID("40000000-0000-4000-8000-000000000002"),
        uuid.UUID("41000000-0000-4000-8000-000000000002"),
        "lab_dast_reader",
        "LAB DAST reader private playlist",
        "LAB DAST reader private track",
    ),
)

for playlist_id, track_id, username, playlist_title, track_title in fixtures:
    playlist, _ = LibraryPlaylist.objects.update_or_create(
        pk=playlist_id,
        defaults={
            "profile": profiles[username],
            "title": playlist_title,
            "provider": LibraryPlaylist.Provider.MANUAL,
        },
    )
    LibraryTrack.objects.update_or_create(
        pk=track_id,
        defaults={
            "playlist": playlist,
            "title": track_title,
            "artist": "Synthetic LAB DAST Artist",
        },
    )

reader_playlist = LibraryPlaylist.objects.get(
    pk=uuid.UUID("40000000-0000-4000-8000-000000000002"),
)
lab13_track, _ = LibraryTrack.objects.update_or_create(
    pk=uuid.UUID("44000000-0000-4000-8000-000000000013"),
    defaults={
        "playlist": reader_playlist,
        "title": "LAB-13-IN-FIRST-MARKER",
        "artist": "Synthetic LAB-13 Artist",
    },
)
lab13_transfer, _ = LibraryTransfer.objects.update_or_create(
    pk=uuid.UUID("42000000-0000-4000-8000-000000000002"),
    defaults={
        "profile": profiles["lab_dast_reader"],
        "source_playlist": reader_playlist,
        "target_provider": LibraryPlaylist.Provider.SPOTIFY,
        "provider_playlist_id": "lab13-synthetic-target",
    },
)
LibraryTransferItem.objects.update_or_create(
    pk=uuid.UUID("43000000-0000-4000-8000-000000000002"),
    defaults={
        "transfer": lab13_transfer,
        "source_track": lab13_track,
        "position": 0,
        "candidates": {"x%sy": "LAB-13-IN-CANARY"},
    },
)

print("Broken LAB DAST fixtures created")
