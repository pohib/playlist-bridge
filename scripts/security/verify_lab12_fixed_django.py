#!/usr/bin/env python3
"""Verify patched Django escapes exact-length HTML attribute payloads."""

import importlib
from html import escape

django = importlib.import_module("django")
django_conf = importlib.import_module("django.conf")
django_template = importlib.import_module("django.template")
django_safestring = importlib.import_module("django.utils.safestring")
django_text = importlib.import_module("django.utils.text")


if not django_conf.settings.configured:
    django_conf.settings.configure(USE_I18N=False, DEFAULT_CHARSET="utf-8")


EXPECTED_VERSION = "6.1.4"
PAYLOADS = (
    ('x" data-lab-xss="1', 18, 'data-lab-xss="1'),
    ('x" onmouseover="alert(1)', 24, 'onmouseover="alert(1)'),
)


def render_filter(value: str, limit: int) -> str:
    template = django_template.Engine().from_string(
        '<div id="lab-preview" data-preview="{{ preview|truncatechars_html:limit }}">Preview</div>'
    )
    return template.render(
        django_template.Context({
            "preview": django_safestring.mark_safe(value),
            "limit": limit,
        })
    )


def render_truncator(value: str, limit: int) -> str:
    result = django_safestring.mark_safe(
        django_text.Truncator(value).chars(limit, html=True)
    )
    template = django_template.Engine().from_string(
        '<div id="lab-preview" data-preview="{{ preview }}">Preview</div>'
    )
    return template.render(django_template.Context({"preview": result}))


def main() -> None:
    version = django.get_version()
    if version != EXPECTED_VERSION:
        raise SystemExit(f"Expected patched Django {EXPECTED_VERSION}, got {version}")

    for payload, limit, breakout_marker in PAYLOADS:
        if len(payload) != limit:
            raise SystemExit(f"Invalid exact-length fixture: {payload!r}")
        for api, output in (
            ("truncatechars_html", render_filter(payload, limit)),
            ("Truncator.chars(html=True)", render_truncator(payload, limit)),
        ):
            if breakout_marker in output:
                raise SystemExit(f"FAIL: {api} emitted an attacker-controlled attribute")
            if escape(payload, quote=True) not in output:
                raise SystemExit(f"FAIL: {api} did not escape the exact-length attribute payload")

    control = render_filter("ordinary-preview", 18)
    if 'data-preview="ordinary-preview"' not in control:
        raise SystemExit("FAIL: ordinary preview rendering regressed")

    print(f"PASS: Django {version} escapes exact-length payloads in both APIs")
    print("PASS: no data-lab-xss or onmouseover attribute is emitted")
    print("PASS: ordinary preview remains intact")


if __name__ == "__main__":
    main()
