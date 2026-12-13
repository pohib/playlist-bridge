#!/usr/bin/env python3
"""Verify Django 6.1.4 rejects the malformed CVE-2026-132092 range lookup."""
from django.conf import settings

if not settings.configured:
    settings.configure(
        INSTALLED_APPS=[],
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        SECRET_KEY="lab13-fixed-check",
        USE_I18N=False,
    )

import django

django.setup()

from unittest import mock

from django.db import connection, models
from django.db.models import CharField, Value
from django.db.models.functions import Lower
from django.test.utils import register_lookup


class Lab13Probe(models.Model):
    label = models.CharField(max_length=80)
    data = models.JSONField(default=dict)

    class Meta:
        app_label = "lab13_fixed_probe"
        managed = False


def main():
    version = django.get_version()
    if version != "6.1.4":
        raise SystemExit(f"Expected Django 6.1.4, got {version}")

    with connection.schema_editor() as editor:
        editor.create_model(Lab13Probe)
    try:
        Lab13Probe.objects.create(label="synthetic-canary", data={"x%sy": "LAB-13-IN-CANARY"})
        malformed = Lab13Probe.objects.annotate(
            **{"lab%sy": Value("M", output_field=CharField())}
        ).filter(**{"lab%sy__range": ["A", "Z", "LAB-13-EXTRA-RHS-MARKER"]})
        try:
            list(malformed)
        except ValueError:
            print("PASS: malformed three-value range lookup rejected")
        else:
            raise SystemExit("FAIL: malformed range lookup was not rejected")

        valid = Lab13Probe.objects.annotate(
            **{"lab%sy": Value("M", output_field=CharField())}
        ).filter(**{"lab%sy__range": ["A", "Z"]})
        if valid.count() != 1:
            raise SystemExit("FAIL: valid two-value range lookup regressed")
        print("PASS: valid two-value range lookup remains functional")

        class LabBilateralLower(Lower):
            lookup_name = "lab_bilateral_lower"
            bilateral = True

        with (
            register_lookup(CharField, LabBilateralLower),
            mock.patch.object(connection.ops, "max_in_list_size", return_value=2),
        ):
            malformed_in = Lab13Probe.objects.filter(
                label__lab_bilateral_lower__in=[None, "this", "that"]
            ).values("data__x%sy", "label")
            try:
                list(malformed_in)
            except ValueError:
                print("PASS: malformed bilateral __in/key-transform lookup rejected")
            else:
                raise SystemExit("FAIL: malformed bilateral __in lookup was not rejected")
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(Lab13Probe)


if __name__ == "__main__":
    main()
