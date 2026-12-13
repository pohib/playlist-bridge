from django.test import Client, TestCase

from scripts.security.compare_openapi_routes import compare_route_coverage
from scripts.security.export_django_routes import build_route_inventory


class OpenAPIRouteCoverageTests(TestCase):
    def test_published_openapi_covers_every_versioned_runtime_route(self):
        response = Client().get("/api/v1/openapi.json")
        self.assertEqual(response.status_code, 200)
        result = compare_route_coverage(
            build_route_inventory("config.urls"),
            response.json(),
        )
        self.assertTrue(
            result["complete"],
            msg=(
                f"Undocumented runtime API paths: {result['undocumented_runtime_paths']}; "
                f"stale OpenAPI paths: {result['documented_paths_without_runtime_route']}"
            ),
        )

    def test_openapi_document_endpoint_is_not_a_business_api_path(self):
        result = compare_route_coverage(
            {"routes": [
                {"route": "/api/v1/openapi.json"},
                {"route": "/api/v1/status/"},
            ]},
            {"servers": [{"url": "/api/v1"}], "paths": {"/status/": {"get": {}}}},
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["runtime_api_path_count"], 1)

    def test_comparison_normalizes_django_converters_and_openapi_parameters(self):
        result = compare_route_coverage(
            {"routes": [{"route": "/api/v1/tracks/<uuid:track_id>/"}]},
            {"servers": [{"url": "/api/v1"}], "paths": {"/tracks/{track_id}/": {}}},
        )
        self.assertTrue(result["complete"])

    def test_comparison_reports_both_undocumented_and_stale_paths(self):
        result = compare_route_coverage(
            {"routes": [{"route": "/api/v1/status/"}]},
            {"servers": [{"url": "/api/v1"}], "paths": {"/transfers/": {"get": {}}}},
        )
        self.assertEqual(result["undocumented_runtime_paths"], ["/api/v1/status/"])
        self.assertEqual(result["documented_paths_without_runtime_route"], ["/api/v1/transfers/"])
