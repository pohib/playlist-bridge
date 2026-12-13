from django.test import SimpleTestCase

from scripts.security.export_django_routes import build_route_inventory

EXPECTED_LAB_ROUTES = {
    "lab_insecure_admin_console": "/_lab/admin/",
    "lab_insecure_open_redirect": "/_lab/redirect/",
    "lab_insecure_mime_upload": "/_lab/upload/mime/",
    "lab_insecure_csrf_state_change": "/_lab/csrf/change-state/",
    "lab_insecure_playlist_export": "/_lab/idor/playlists/<uuid:playlist_id>/",
    "lab_secure_playlist_search_reference": "/_lab/reference/sqli/playlists/",
    "lab_insecure_playlist_search_sql": "/_lab/sqli/playlists/",
    "lab_insecure_expression_evaluator": "/_lab/rce/evaluate/",
    "lab_insecure_nltk_model_import": "/_lab/cve/nltk-model/",
    "lab_insecure_requests_redirect_probe": "/_lab/cve/requests-redirect/",
    "lab_insecure_django_truncatechars_html": "/_lab/cve/django-truncatechars-html/",
    "lab_insecure_django_range_lookup": "/_lab/cve/django-range-lookup/",
    "lab_insecure_django_rasterfield_write": "/_lab/cve/django-rasterfield-write/",
}


class RuntimeRouteInventoryTests(SimpleTestCase):
    def setUp(self):
        self.inventory = build_route_inventory("config.vulnerable_urls")
        self.routes = {route["name"]: route for route in self.inventory["routes"]}

    def test_inventory_contains_application_and_lab_routes(self):
        self.assertGreater(self.inventory["route_count"], 0)
        self.assertIn("login", self.routes)
        self.assertIn("lab_insecure_admin_console", self.routes)
        self.assertEqual(
            self.routes["lab_insecure_admin_console"]["route"],
            "/_lab/admin/",
        )

    def test_inventory_contains_the_complete_exact_lab_route_set(self):
        actual_lab_routes = {
            name: route["route"]
            for name, route in self.routes.items()
            if name and name.startswith("lab_")
        }
        self.assertEqual(actual_lab_routes, EXPECTED_LAB_ROUTES)

    def test_lab_route_callbacks_resolve_to_the_vulnerable_view_module(self):
        for name in EXPECTED_LAB_ROUTES:
            with self.subTest(route=name):
                self.assertTrue(
                    self.routes[name]["callback"].startswith(
                        "transfer.vulnerable_views."
                    )
                )

    def test_function_view_methods_are_not_guessed(self):
        route = self.routes["lab_insecure_admin_console"]
        self.assertEqual(route["view_type"], "function-or-wrapper")
        self.assertIsNone(route["methods"])
        self.assertEqual(route["methods_source"], "not-inferred")

    def test_class_based_view_methods_have_explicit_source(self):
        route = self.routes["password_change"]
        self.assertEqual(route["view_type"], "class-based")
        self.assertIn("GET", route["methods"])
        self.assertIn("POST", route["methods"])
        self.assertEqual(route["methods_source"], "view_class.http_method_names")

    def test_authentication_and_authorization_are_never_inferred(self):
        for route in self.inventory["routes"]:
            self.assertEqual(route["authentication"], "not-assessed")
            self.assertEqual(route["authorization"], "not-assessed")

    def test_inventory_is_sorted_and_has_provenance(self):
        routes = self.inventory["routes"]
        self.assertEqual(
            routes,
            sorted(routes, key=lambda item: (
                item["route"],
                item["name"] or "",
                item["callback"],
            )),
        )
        self.assertTrue(all(
            route["source"] == "runtime-django-url-resolver"
            for route in routes
        ))
