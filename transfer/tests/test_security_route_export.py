from django.test import SimpleTestCase

from scripts.security.export_django_routes import build_route_inventory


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
