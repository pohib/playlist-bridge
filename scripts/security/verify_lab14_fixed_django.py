#!/usr/bin/env python3
"""Verify patched RasterField blocks untrusted non-MEM driver definitions."""
import tempfile
from pathlib import Path

from django.conf import settings

if not settings.configured:
    settings.configure(
        INSTALLED_APPS=[],
        DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}},
        SECRET_KEY="lab14-fixed-check",
        USE_I18N=False,
    )

import django

django.setup()

from django.contrib.gis.db import models as gis_models
from django.contrib.gis.gdal import GDALException


class Lab14Probe(gis_models.Model):
    raster = gis_models.RasterField()

    class Meta:
        app_label = "lab14_fixed_probe"
        managed = False


def main():
    version = django.get_version()
    if version != "6.1.4":
        raise SystemExit(f"Expected Django 6.1.4, got {version}")

    output_dir = Path(tempfile.gettempdir()) / "playlist-bridge-lab14-fixed-check"
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    output_path = output_dir / "must-not-exist.tif"
    output_path.unlink(missing_ok=True)
    definition = {
        "name": str(output_path),
        "driver": "GTiff",
        "width": 1,
        "height": 1,
        "srid": 4326,
        "origin": [0, 0],
        "scale": [1, -1],
        "datatype": 1,
        "bands": [{"data": [[73]]}],
    }
    try:
        probe = Lab14Probe()
        try:
            probe.raster = definition
            _ = probe.raster
        except GDALException:
            if output_path.exists():
                raise SystemExit("FAIL: GDAL wrote a file before rejecting the definition")
            print("PASS: patched RasterField rejected untrusted non-default driver")
        else:
            raise SystemExit("FAIL: patched RasterField accepted untrusted file driver")
    finally:
        output_path.unlink(missing_ok=True)
        if output_dir.exists() and not any(output_dir.iterdir()):
            output_dir.rmdir()


if __name__ == "__main__":
    main()
