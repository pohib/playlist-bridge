from importlib import import_module

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from transfer.models import LibraryPlaylist, LibraryProfile, LibraryTrack


class BrokenLabConfigurationTests(TestCase):
    def test_vulnerable_settings_expose_the_documented_misconfigurations(self):
        vulnerable = import_module("config.settings_vulnerable")

        self.assertTrue(vulnerable.DEBUG)
        self.assertEqual(
            vulnerable.SECRET_KEY,
            "playlist-bridge-broken-lab-insecure-secret-key",
        )
        self.assertEqual(
            vulnerable.DEMO_INTERNAL_API_TOKEN,
            "pb-demo-static-token-do-not-reuse",
        )
        self.assertEqual(vulnerable.ROOT_URLCONF, "config.vulnerable_urls")
        self.assertNotIn(
            "django.middleware.csrf.CsrfViewMiddleware",
            vulnerable.MIDDLEWARE,
        )


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabIdorTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="lab-playlist-owner",
            password="test-password",
        )
        self.attacker = User.objects.create_user(
            username="lab-playlist-reader",
            password="test-password",
        )
        owner_profile = LibraryProfile.objects.create(
            user=self.owner,
            session_fingerprint="1" * 64,
        )
        self.private_playlist = LibraryPlaylist.objects.create(
            profile=owner_profile,
            title="Private owner playlist",
            provider=LibraryPlaylist.Provider.MANUAL,
        )
        LibraryTrack.objects.create(
            playlist=self.private_playlist,
            title="Private track",
            artist="Private artist",
        )

    def test_authenticated_foreign_user_can_read_playlist_by_uuid(self):
        self.client.force_login(self.attacker)

        response = self.client.get(
            f"/_lab/idor/playlists/{self.private_playlist.pk}/"
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["title"], "Private owner playlist")
        self.assertEqual(payload["tracks"][0]["title"], "Private track")
        self.assertEqual(payload["tracks"][0]["artist"], "Private artist")


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabRceTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="lab-rce-user",
            password="test-password",
        )
        self.client.force_login(user)

    def test_expression_evaluator_executes_a_benign_os_command(self):
        expression = (
            "__import__('subprocess').run("
            "['/bin/sh', '-c', 'printf LAB-RCE-OK'], "
            "capture_output=True, text=True).stdout"
        )

        response = self.client.post(
            "/_lab/rce/evaluate/",
            {"expression": expression},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["result"], "LAB-RCE-OK")
