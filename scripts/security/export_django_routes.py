#!/usr/bin/env python3
"""Export the active Django URL resolver without guessing authorization or methods."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def _callback_metadata(callback: Any) -> tuple[str, str, list[str] | None, str]:
    view_class = getattr(callback, "view_class", None)
    if view_class is not None:
        methods = sorted(
            method.upper()
            for method in getattr(view_class, "http_method_names", [])
        )
        method_source = "view_class.http_method_names"
        callback_name = f"{view_class.__module__}.{view_class.__qualname__}"
        view_type = "class-based"
    else:
        module = getattr(callback, "__module__", "unknown")
        name = getattr(callback, "__qualname__", getattr(callback, "__name__", "unknown"))
        callback_name = f"{module}.{name}"
        methods = None
        method_source = "not-inferred"
        view_type = "function-or-wrapper"
    return callback_name, view_type, methods, method_source


def build_route_inventory(urlconf: str | None = None) -> dict[str, Any]:
    """Return resolver patterns and explicit metadata, never inferred access rules."""
    import django
    from django.urls import URLPattern, URLResolver, get_resolver

    django.setup()
    resolver = get_resolver(urlconf)
    routes: list[dict[str, Any]] = []

    def walk(node: Any, prefix: str = "", namespaces: tuple[str, ...] = ()) -> None:
        for entry in node.url_patterns:
            route_part = str(entry.pattern)
            full_route = f"{prefix}{route_part}"
            if isinstance(entry, URLResolver):
                child_namespaces = namespaces
                if entry.namespace:
                    child_namespaces += (entry.namespace,)
                walk(entry, full_route, child_namespaces)
                continue
            if not isinstance(entry, URLPattern):
                continue

            callback_name, view_type, methods, method_source = _callback_metadata(entry.callback)
            routes.append({
                "route": f"/{full_route.lstrip('/')}",
                "name": entry.name,
                "namespaces": list(namespaces),
                "callback": callback_name,
                "view_type": view_type,
                "methods": methods,
                "methods_source": method_source,
                "authorization": "not-assessed",
                "authentication": "not-assessed",
                "source": "runtime-django-url-resolver",
            })

    walk(resolver)
    routes.sort(key=lambda item: (item["route"], item["name"] or "", item["callback"]))
    return {
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "urlconf": urlconf or resolver.urlconf_name,
        "route_count": len(routes),
        "routes": routes,
        "interpretation": {
            "methods": "For class-based views, methods come from http_method_names. For function views and wrappers, methods are deliberately left unknown.",
            "authentication": "Not inferred from route registration; verify with HTTP requests using isolated role sessions.",
            "authorization": "Not inferred from route registration; verify object-level access and permissions on the running lab.",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--urlconf", help="Optional Django URLconf, e.g. config.vulnerable_urls")
    parser.add_argument("--output", type=Path, help="Write JSON to this path instead of stdout")
    args = parser.parse_args()

    try:
        payload = build_route_inventory(args.urlconf)
    except Exception as exc:  # noqa: BLE001 - CLI must report setup/resolver errors cleanly.
        print(f"Route inventory failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
