#!/usr/bin/env python3
"""Compare Django's runtime API URL patterns with the published OpenAPI paths."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROUTE_PARAMETER = re.compile(r"<(?:(?:str|int|slug|uuid|path):)?([A-Za-z_][A-Za-z0-9_]*)>")
OPENAPI_DOCUMENT_PATH = "/api/v1/openapi.json"


def _normalize_path(value: str) -> str:
    path = ROUTE_PARAMETER.sub(r"{\1}", value)
    if not path.startswith("/"):
        path = "/" + path
    return path


def _openapi_paths(schema: dict[str, Any]) -> set[str]:
    servers = schema.get("servers") or [{"url": "/"}]
    server_url = str(servers[0].get("url", "/"))
    base_path = urlsplit(server_url).path.rstrip("/")
    paths = schema.get("paths") or {}
    return {
        _normalize_path(f"{base_path}/{path.lstrip('/')}")
        for path in paths
    }


def compare_route_coverage(
    inventory: dict[str, Any], schema: dict[str, Any]
) -> dict[str, Any]:
    # The schema document serves the contract; requiring it to document itself
    # would create a circular, non-API entry in the coverage comparison.
    runtime_paths = {
        _normalize_path(route["route"])
        for route in inventory.get("routes", [])
        if str(route.get("route", "")).startswith("/api/v1/")
        and _normalize_path(str(route.get("route", ""))) != OPENAPI_DOCUMENT_PATH
    }
    documented_paths = _openapi_paths(schema)
    missing_docs = sorted(runtime_paths - documented_paths)
    stale_docs = sorted(documented_paths - runtime_paths)
    return {
        "schema_version": 1,
        "runtime_api_path_count": len(runtime_paths),
        "documented_api_path_count": len(documented_paths),
        "undocumented_runtime_paths": missing_docs,
        "documented_paths_without_runtime_route": stale_docs,
        "complete": not missing_docs and not stale_docs,
        "interpretation": (
            "Path-level comparison only. The OpenAPI document endpoint is excluded "
            "because it publishes the contract being checked. This does not prove HTTP "
            "methods, authentication, authorization, request schemas, or runtime behavior."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route_inventory", type=Path)
    parser.add_argument("openapi_schema", type=Path)
    args = parser.parse_args()
    try:
        inventory = json.loads(args.route_inventory.read_text(encoding="utf-8"))
        schema = json.loads(args.openapi_schema.read_text(encoding="utf-8"))
        result = compare_route_coverage(inventory, schema)
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        print(f"OpenAPI route comparison failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
