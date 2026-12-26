import importlib
import pathlib
import pickle
import subprocess

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import TestCase, override_settings

from transfer.models import (
    LibraryPlaylist,
    LibraryProfile,
    LibraryTrack,
    LibraryTransfer,
    LibraryTransferItem,
)

VULNERABLE_MIDDLEWARE = tuple(
    item
    for item in settings.MIDDLEWARE
    if item != "django.middleware.csrf.CsrfViewMiddleware"
)


class BrokenLabConfigurationTests(TestCase):
    def test_vulnerable_settings_expose_the_documented_misconfigurations(self):
        vulnerable = importlib.import_module("config.settings_vulnerable")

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

    def test_owner_can_read_playlist_and_foreign_user_can_read_it_in_vulnerable_view(self):
        self.client.force_login(self.owner)
        owner_response = self.client.get(
            f"/_lab/idor/playlists/{self.private_playlist.pk}/"
        )
        self.assertEqual(owner_response.status_code, 200)
        self.assertEqual(owner_response.json()["title"], "Private owner playlist")

        self.client.force_login(self.attacker)
        attacker_response = self.client.get(
            f"/_lab/idor/playlists/{self.private_playlist.pk}/"
        )

        self.assertEqual(attacker_response.status_code, 200)
        payload = attacker_response.json()
        self.assertEqual(payload["title"], "Private owner playlist")
        self.assertEqual(payload["tracks"][0]["title"], "Private track")
        self.assertEqual(payload["tracks"][0]["artist"], "Private artist")


@override_settings(
    ROOT_URLCONF="config.vulnerable_urls",
    MIDDLEWARE=VULNERABLE_MIDDLEWARE,
)
class BrokenLabCsrfTests(TestCase):
    def test_post_without_csrf_token_changes_session_state(self):
        from django.test import Client

        user = get_user_model().objects.create_user(
            username="lab-csrf-user",
            password="test-password",
        )
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)

        response = client.post(
            "/_lab/csrf/change-state/",
            {"value": "csrf-state-was-changed"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["value"], "csrf-state-was-changed")
        self.assertEqual(
            client.session["lab_csrf_value"],
            "csrf-state-was-changed",
        )

    def test_restoring_csrf_middleware_rejects_missing_token_and_accepts_valid_token(self):
        from django.test import Client
        from django.test import override_settings as local_override_settings

        middleware = list(settings.MIDDLEWARE)
        auth_index = middleware.index("django.contrib.auth.middleware.AuthenticationMiddleware")
        middleware.insert(auth_index, "django.middleware.csrf.CsrfViewMiddleware")

        user = get_user_model().objects.create_user(
            username="lab-csrf-protected-user",
            password="test-password",
        )
        with local_override_settings(MIDDLEWARE=middleware):
            client = Client(enforce_csrf_checks=True)
            client.force_login(user)

            rejected = client.post(
                "/_lab/csrf/change-state/",
                {"value": "must-not-change-without-token"},
            )
            self.assertEqual(rejected.status_code, 403)

            token = "a" * 32
            client.cookies["csrftoken"] = token
            accepted = client.post(
                "/_lab/csrf/change-state/",
                {"value": "valid-token-request"},
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(accepted.json()["value"], "valid-token-request")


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


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabCveTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="lab-cve-user",
            password="test-password",
        )
        self.client.force_login(user)

    def test_nltk_cve_unsafe_model_deserialization_executes_benign_marker(self):
        import nltk

        self.assertEqual(nltk.__version__, "3.9.4")

        marker_path = pathlib.Path("/tmp/nltk-cve-78683-lab-proof.txt")
        marker_path.unlink(missing_ok=True)

        class MarkerPayload:
            def __reduce__(self):
                command = f"printf NLTK-CVE-78683-OK > {marker_path}"
                return (
                    subprocess.check_output,
                    (["/bin/sh", "-c", command],),
                )

        payload = pickle.dumps(MarkerPayload())
        upload = SimpleUploadedFile("lab-model.pkl", payload)

        response = self.client.post(
            "/_lab/cve/nltk-model/",
            {"model": upload},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deserialization_path"], "TransitionParser.parse")
        self.assertEqual(response.json()["parsed_graphs"], 0)
        self.assertEqual(response.json()["proof"], "NLTK-CVE-78683-OK")
        self.assertFalse(marker_path.exists())

    def test_requests_cve_attaches_dummy_proxy_auth_to_https_redirect_request(self):
        import requests

        from transfer.vulnerable_views import _requests_https_redirect_probe

        self.assertEqual(requests.__version__, "2.30.0")
        header = _requests_https_redirect_probe()

        self.assertEqual(header, "Basic bGFiLXByb3h5LXVzZXI6bGFiLXByb3h5LXBhc3M=")

        response = self.client.post("/_lab/cve/requests-redirect/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["proxy_authorization_prepared"])
        self.assertEqual(response.json()["captured_header"], header)


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabSqlInjectionTests(TestCase):
    def test_sql_injection_regression_runs_on_postgresql_in_ci(self):
        if connection.vendor != "postgresql":
            self.skipTest("PostgreSQL-specific SQLi behavior is exercised in the PostgreSQL CI service.")

        self.assertEqual(connection.vendor, "postgresql")

    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="lab-sqli-owner",
            password="test-password",
        )
        self.attacker = User.objects.create_user(
            username="lab-sqli-attacker",
            password="test-password",
        )
        self.owner_profile = LibraryProfile.objects.create(
            user=self.owner,
            session_fingerprint="2" * 64,
        )
        self.attacker_profile = LibraryProfile.objects.create(
            user=self.attacker,
            session_fingerprint="3" * 64,
        )
        self.private_playlist = LibraryPlaylist.objects.create(
            profile=self.owner_profile,
            title="Confidential owner playlist",
            provider=LibraryPlaylist.Provider.MANUAL,
        )
        self.own_playlist = LibraryPlaylist.objects.create(
            profile=self.attacker_profile,
            title="Attacker playlist",
            provider=LibraryPlaylist.Provider.MANUAL,
        )
        self.client.force_login(self.attacker)

    def test_normal_search_is_scoped_to_the_authenticated_profile(self):
        response = self.client.get(
            "/_lab/sqli/playlists/",
            {"title": "Attacker playlist"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["result_count"], 1)
        self.assertEqual(payload["playlists"][0]["id"], str(self.own_playlist.pk))
        self.assertNotIn(
            str(self.private_playlist.pk),
            [item["id"] for item in payload["playlists"]],
        )

    def test_sql_injection_bypasses_profile_filter_and_reads_foreign_playlist(self):
        response = self.client.get(
            "/_lab/sqli/playlists/",
            {"title": "' OR 1=1 -- "},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        returned_ids = {item["id"] for item in payload["playlists"]}
        self.assertIn(str(self.own_playlist.pk), returned_ids)
        self.assertIn(str(self.private_playlist.pk), returned_ids)
        self.assertGreaterEqual(payload["result_count"], 2)

    def test_parameterized_orm_reference_does_not_disclose_foreign_playlist(self):
        response = self.client.get(
            "/_lab/reference/sqli/playlists/",
            {"title": "' OR 1=1 -- "},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["result_count"], 0)
        self.assertEqual(payload["playlists"], [])



@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabMimeUploadTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="lab-mime-upload-user",
            password="test-password",
        )
        self.client.force_login(user)

    def test_double_extension_and_spoofed_mime_accept_pe_like_bytes_without_execution(
        self,
    ):
        from django.core.files.storage import default_storage

        upload = SimpleUploadedFile(
            "proof.exe.mp3",
            b"MZ" + b"LAB-PE-CONTENT" * 8,
            content_type="audio/mpeg",
        )
        response = self.client.post(
            "/_lab/upload/mime/",
            {"audio_file": upload},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["accepted"])
        self.assertEqual(payload["original_name"], "proof.exe.mp3")
        self.assertEqual(payload["declared_mime"], "audio/mpeg")
        self.assertTrue(payload["content_starts_with_mz"])
        self.assertFalse(payload["execution_performed"])
        self.assertTrue(default_storage.exists(payload["stored_name"]))
        default_storage.delete(payload["stored_name"])

    def test_upload_rejects_non_mp3_suffix_or_untrusted_declared_mime(self):
        upload = SimpleUploadedFile(
            "proof.exe",
            b"MZ" + b"LAB-PE-CONTENT",
            content_type="application/x-msdownload",
        )
        response = self.client.post(
            "/_lab/upload/mime/",
            {"audio_file": upload},
        )
        self.assertEqual(response.status_code, 415)


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabOpenRedirectTests(TestCase):
    def test_user_controlled_next_parameter_becomes_redirect_location(self):
        target = "https://redirect-target.invalid/lab-proof"
        response = self.client.get("/_lab/redirect/", {"next": target})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], target)

    def test_relative_internal_target_is_preserved_as_location(self):
        response = self.client.get(
            "/_lab/redirect/",
            {"next": "/accounts/login/"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/accounts/login/")

    def test_missing_target_is_rejected(self):
        response = self.client.get("/_lab/redirect/")

        self.assertEqual(response.status_code, 400)

    def test_endpoint_rejects_non_get_methods(self):
        response = self.client.post("/_lab/redirect/", {"next": "/library/"})

        self.assertEqual(response.status_code, 405)



@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabAdminBypassTests(TestCase):
    def test_authenticated_regular_user_can_read_admin_console_lab_endpoint(self):
        User = get_user_model()
        admin = User.objects.create_user(
            username="lab-admin-account",
            password="throwaway-weak-lab-password",
            is_staff=True,
            is_superuser=True,
        )
        regular = User.objects.create_user(
            username="lab-regular-account",
            password="test-password",
            is_staff=False,
            is_superuser=False,
        )

        self.client.force_login(regular)
        response = self.client.get("/_lab/admin/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertFalse(payload["is_staff"])
        self.assertFalse(payload["is_superuser"])
        self.assertIn(admin.username, payload["staff_accounts"])
        self.assertEqual(payload["authenticated_user"], regular.username)

    def test_protected_control_panel_rejects_regular_user(self):
        regular = get_user_model().objects.create_user(
            username="lab-control-regular",
            password="test-password",
        )
        self.client.force_login(regular)

        response = self.client.get("/control/")

        # The protected control panel uses staff_member_required and redirects
        # authenticated non-staff users to login rather than returning HTTP 403.
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_admin_lab_endpoint_requires_authentication(self):
        response = self.client.get("/_lab/admin/")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    @override_settings(ROOT_URLCONF="config.urls")
    def test_admin_lab_route_is_not_registered_in_protected_urlconf(self):
        response = self.client.get("/_lab/admin/")

        self.assertEqual(response.status_code, 404)


@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabDjangoTruncatecharsHtmlTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="lab-django-xss-user",
            password="test-password",
        )
        self.client.force_login(user)

    def test_django_cve_exact_length_text_breaks_html_attribute(self):
        from django import get_version

        self.assertEqual(get_version(), "6.1.3")
        payload = 'x" data-lab-xss="1'
        self.assertEqual(len(payload), 18)

        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": payload, "limit": "18"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="x" data-lab-xss="1">',
            html=False,
        )
        self.assertContains(response, 'data-django-version="6.1.3"', html=False)

    def test_django_cve_exact_length_truncator_chars_breaks_html_attribute(self):
        from django import get_version

        self.assertEqual(get_version(), "6.1.3")
        payload = 'x" data-lab-xss="1'
        self.assertEqual(len(payload), 18)

        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": payload, "limit": "18", "method": "truncator"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="x" data-lab-xss="1">',
            html=False,
        )
        self.assertContains(response, 'data-django-version="6.1.3"', html=False)

    def test_django_cve_exact_length_event_handler_executes_in_filter_context(self):
        from django import get_version

        self.assertEqual(get_version(), "6.1.3")
        payload = 'x" onmouseover="alert(1)'
        self.assertEqual(len(payload), 24)

        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": payload, "limit": "24", "method": "filter"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="x" onmouseover="alert(1)">',
            html=False,
        )

    def test_django_cve_exact_length_event_handler_executes_in_truncator_context(self):
        from django import get_version

        self.assertEqual(get_version(), "6.1.3")
        payload = 'x" onmouseover="alert(1)'
        self.assertEqual(len(payload), 24)

        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": payload, "limit": "24", "method": "truncator"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="x" onmouseover="alert(1)">',
            html=False,
        )

    def test_markup_is_rejected_by_text_only_fixture(self):
        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": "<script>alert(1)</script>", "limit": "18"},
        )

        self.assertEqual(response.status_code, 400)

    def test_normal_preview_does_not_create_an_extra_attribute_in_truncator_mode(self):
        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": "ordinary-preview", "limit": "18", "method": "truncator"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="ordinary-preview">',
            html=False,
        )
        self.assertNotContains(response, 'data-lab-xss="1"', html=False)

    def test_normal_preview_does_not_create_an_extra_attribute(self):
        response = self.client.get(
            "/_lab/cve/django-truncatechars-html/",
            {"text": "ordinary-preview", "limit": "18"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<div id="lab-preview" data-preview="ordinary-preview">',
            html=False,
        )
        self.assertNotContains(response, 'data-lab-xss="1"', html=False)

    @override_settings(ROOT_URLCONF="config.urls")
    def test_cve_lab_route_is_not_registered_in_protected_urlconf(self):
        response = self.client.get("/_lab/cve/django-truncatechars-html/")

        self.assertEqual(response.status_code, 404)



@override_settings(ROOT_URLCONF="config.vulnerable_urls")
class BrokenLabDjangoCve2026Tests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="lab-django-cve-user",
            password="test-password",
        )
        self.profile = LibraryProfile.objects.create(
            user=self.user,
            session_fingerprint="2" * 64,
        )
        playlist = LibraryPlaylist.objects.create(
            profile=self.profile,
            title="LAB-13 synthetic range canary",
            provider=LibraryPlaylist.Provider.MANUAL,
        )
        track = LibraryTrack.objects.create(
            playlist=playlist,
            title="LAB-13-IN-FIRST-MARKER",
            artist="Synthetic LAB artist",
        )
        transfer = LibraryTransfer.objects.create(
            profile=self.profile,
            source_playlist=playlist,
            target_provider=LibraryPlaylist.Provider.SPOTIFY,
            provider_playlist_id="lab13-synthetic-target",
        )
        LibraryTransferItem.objects.create(
            transfer=transfer,
            source_track=track,
            position=0,
            candidates={"x%sy": "LAB-13-IN-CANARY"},
        )
        self.client.force_login(self.user)

    def test_cve_2026_132092_range_alias_poc_is_owner_scoped(self):
        from django import get_version

        self.assertEqual(get_version(), "6.1.3")
        response = self.client.get(
            "/_lab/cve/django-range-lookup/",
            {
                "lower": "LAB-13-ALIAS-PARAM",
                "upper": "A",
                "extra": "LAB-13-EXTRA-RHS-MARKER",
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["cve"], "CVE-2026-132092")
        self.assertIn("range_variant", payload)
        self.assertEqual(payload["range_variant"]["alias"], "lab%sy")
        self.assertEqual(payload["range_variant"]["rhs_count"], 3)
        self.assertEqual(
            payload["range_variant"]["extra_rhs_marker"],
            "LAB-13-EXTRA-RHS-MARKER",
        )
        self.assertTrue(payload["range_variant"]["query_completed"], payload["range_variant"])
        self.assertGreaterEqual(payload["range_variant"]["synthetic_result_count"], 1)
        self.assertEqual(payload["range_variant"]["synthetic_titles"], ["LAB-13 synthetic range canary"])
        self.assertEqual(payload["in_variant"]["transform"], "bilateral")
        self.assertEqual(payload["in_variant"]["json_key_transform"], "candidates__x%sy")
        self.assertEqual(payload["in_variant"]["rhs_count"], 3)
        self.assertFalse(payload["in_variant"]["query_completed"])
        self.assertEqual(payload["in_variant"]["query_error"], "ProgrammingError")
        self.assertIn("4 placeholders but 3 parameters", payload["in_variant"]["query_error_detail"])
        self.assertTrue(payload["in_variant"]["driver_rejected"])
        self.assertEqual(payload["in_variant"]["synthetic_result_count"], 0)

    def test_cve_2026_124827_rasterfield_assignment_writes_only_temp_tiff(self):
        from django import get_version

        try:
            from django.contrib.gis.gdal import GDAL_VERSION
        except Exception as exc:  # noqa: BLE001 - optional GIS runtime is explicit.
            self.skipTest(f"GDAL runtime unavailable: {type(exc).__name__}")

        self.assertEqual(get_version(), "6.1.3")
        self.assertTrue(GDAL_VERSION)
        response = self.client.post(
            "/_lab/cve/django-rasterfield-write/",
            {"name": "lab14-test-proof.tif"},
        )
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual(payload["cve"], "CVE-2026-124827")
        self.assertTrue(payload["written"])
        self.assertFalse(payload["blocked"])
        self.assertFalse(payload["execution_performed"])
        self.assertFalse(payload["file_content_executed"])
        self.assertGreater(payload["file_size"], 0)

        from pathlib import Path

        output_path = Path(payload["output_directory"]) / payload["file_name"]
        self.assertTrue(output_path.is_file())
        output_path.unlink(missing_ok=True)
        if output_path.parent.exists() and not any(output_path.parent.iterdir()):
            output_path.parent.rmdir()

    def test_cve_2026_124827_rejects_path_traversal_and_get(self):
        traversal = self.client.post(
            "/_lab/cve/django-rasterfield-write/",
            {"name": "../outside.tif"},
        )
        self.assertEqual(traversal.status_code, 400)
        method = self.client.get("/_lab/cve/django-rasterfield-write/")
        self.assertEqual(method.status_code, 405)

    @override_settings(ROOT_URLCONF="config.urls")
    def test_new_cve_routes_are_not_registered_in_protected_urlconf(self):
        self.assertEqual(
            self.client.get("/_lab/cve/django-range-lookup/").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/_lab/cve/django-rasterfield-write/").status_code,
            404,
        )
