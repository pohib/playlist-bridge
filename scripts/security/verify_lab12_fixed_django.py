#!/usr/bin/env python3
"""Verify the fixed Django truncatechars_html behavior in an isolated runtime."""

import importlib


django = importlib.import_module("django")
django_conf = importlib.import_module("django.conf")
django_template = importlib.import_module("django.template")
django_safestring = importlib.import_module("django.utils.safestring")


if not django_conf.settings.configured:
    django_conf.settings.configure(USE_I18N=False, DEFAULT_CHARSET="utf-8")


EXPECTED_VERSION = "6.1.4"
PAYLOAD = 'x" data-lab-xss="1'
LIMIT = len(PAYLOAD)


def render(value: str) -> str:
    template = django_template.Engine().from_string(
        '<div id="lab-preview" data-preview="{{ preview|truncatechars_html:limit }}">Preview</div>'
    )
    return template.render(
        django_template.Context({"preview": django_safestring.mark_safe(value), "limit": LIMIT})
    )


def main() -> None:
    version = django.get_version()
    if version != EXPECTED_VERSION:
        raise SystemExit(
            f"Expected patched Django {EXPECTED_VERSION}, got {version}"
        )

    positive = render(PAYLOAD)
    if 'data-lab-xss="1"' in positive:
        raise SystemExit(
            "FAIL: exact-length input created a separate HTML attribute"
        )
    if "&quot;" not in positive:
        raise SystemExit(
            "FAIL: the quote was not HTML-escaped in the attribute value"
        )

    control = render("ordinary-preview")
    if 'data-preview="ordinary-preview"' not in control:
        raise SystemExit("FAIL: ordinary preview rendering regressed")
    if 'data-lab-xss="1"' in control:
        raise SystemExit("FAIL: negative control contains the breakout marker")

    print(f"PASS: Django {version} escapes the exact-length final chunk")
    print("PASS: no sibling data-lab-xss attribute is emitted")
    print("PASS: ordinary preview remains intact")


if __name__ == "__main__":
    main()
