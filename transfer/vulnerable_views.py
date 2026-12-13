"""Intentionally vulnerable HTTP handlers for isolated security scenarios."""

import tempfile
from pathlib import Path
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import LibraryPlaylist, LibraryTransferItem


@login_required
@never_cache
@require_POST
def insecure_mime_upload(request):
    """Accept a disguised non-audio file by trusting multipart metadata only.

    The lab deliberately demonstrates upload validation bypass. It never
    executes or interprets the uploaded bytes.
    """
    uploaded = request.FILES.get("audio_file")
    if uploaded is None:
        return JsonResponse({"error": "audio_file is required"}, status=400)

    original_name = Path(uploaded.name).name
    suffix = Path(original_name).suffix.lower()
    declared_mime = uploaded.content_type or ""
    if suffix != ".mp3" or declared_mime != "audio/mpeg":
        return JsonResponse({"error": "unsupported upload metadata"}, status=415)
    if uploaded.size > 1024 * 1024:
        return JsonResponse({"error": "file too large"}, status=413)

    header = uploaded.read(16)
    uploaded.seek(0)
    stored_name = default_storage.save(
        f"lab_uploads/{uuid4().hex}_{original_name}", uploaded
    )
    return JsonResponse({
        "accepted": True,
        "original_name": original_name,
        "stored_name": stored_name,
        "declared_mime": declared_mime,
        "content_starts_with_mz": header.startswith(b"MZ"),
        "stored_size": uploaded.size,
        "execution_performed": False,
    })


@login_required
@never_cache
@require_GET
def insecure_playlist_export(request, playlist_id):
    """Expose a playlist by identifier without checking its owning profile."""
    playlist = get_object_or_404(
        LibraryPlaylist.objects.prefetch_related("tracks"),
        pk=playlist_id,
    )
    return JsonResponse({
        "id": str(playlist.pk),
        "title": playlist.title,
        "provider": playlist.provider,
        "tracks": [
            {
                "id": str(track.pk),
                "title": track.title,
                "artist": track.artist,
            }
            for track in playlist.tracks.all()
        ],
    })


@login_required
@never_cache
@require_POST
def insecure_expression_evaluator(request):
    """Evaluate attacker-controlled Python expressions (intentional RCE lab)."""
    expression = request.POST.get("expression", "")
    if not expression or len(expression) > 512:
        return JsonResponse({"error": "invalid expression"}, status=400)

    try:
        result = eval(expression, {"__builtins__": __builtins__}, {})
    except Exception as exc:  # noqa: BLE001 — keep expression errors inside the isolated lab response.
        return JsonResponse({"error": type(exc).__name__}, status=400)

    return JsonResponse({"result": str(result)[:4096]})


@login_required
@never_cache
@require_POST
def insecure_nltk_model_import(request):
    """Exercise the actual vulnerable TransitionParser.parse() model-loading path.

    The empty dependency-graph list limits this LAB proof to deserialization.
    """

    uploaded = request.FILES.get("model")
    if uploaded is None or uploaded.size > 16 * 1024:
        return JsonResponse({"error": "model file missing or too large"}, status=400)

    marker_path = Path("/tmp/nltk-cve-78683-lab-proof.txt")
    marker_path.unlink(missing_ok=True)
    try:
        from nltk.parse.transitionparser import TransitionParser

        with tempfile.TemporaryDirectory(prefix="lab-nltk-") as workdir:
            model_path = Path(workdir) / "uploaded-model.pkl"
            model_path.write_bytes(uploaded.read())

            # The upstream vulnerable call path is TransitionParser.parse(),
            # which invokes nltk.picklesec.pickle_load() with restricted=False.
            # An empty dependency-graph list limits the proof to deserialization
            # and avoids invoking model inference.
            parser = TransitionParser(TransitionParser.ARC_STANDARD)
            parsed_graphs = parser.parse([], str(model_path))

        if not marker_path.is_file():
            return JsonResponse({"error": "marker was not produced"}, status=400)
        proof = marker_path.read_text(encoding="utf-8").strip()
        return JsonResponse({
            "deserialization_path": "TransitionParser.parse",
            "parsed_graphs": len(parsed_graphs),
            "proof": proof[:256],
        })
    except Exception as exc:  # noqa: BLE001 — malformed pickle errors must not expose a traceback.
        return JsonResponse({"error": type(exc).__name__}, status=400)
    finally:
        marker_path.unlink(missing_ok=True)


def _requests_https_redirect_probe():
    """Simulate an HTTP→HTTPS redirect without opening a network connection.

    Requests 2.30.0 rebuilds Proxy-Authorization on the redirected HTTPS
    PreparedRequest. The patched implementation keeps proxy auth out of that
    request and delegates it to urllib3's proxy manager.
    """
    import requests

    session = requests.Session()
    initial_request = session.prepare_request(
        requests.Request("GET", "http://lab-origin.invalid/start")
    )
    proxies = {
        "http": "http://lab-proxy-user:lab-proxy-pass@127.0.0.1:3128",
        "https": "http://lab-proxy-user:lab-proxy-pass@127.0.0.1:3128",
    }

    redirect = requests.Response()
    redirect.status_code = 302
    redirect.headers["Location"] = "https://lab-destination.invalid/collect"
    redirect.url = initial_request.url
    redirect.request = initial_request
    redirect._content = b""
    redirect._content_consumed = True

    redirected_request = next(
        session.resolve_redirects(
            redirect,
            initial_request,
            proxies=proxies,
            yield_requests=True,
        )
    )
    return redirected_request.headers.get("Proxy-Authorization")



@login_required
@never_cache
@require_POST
def insecure_requests_redirect_probe(request):
    """Demonstrate CVE-2023-32681 with dummy proxy credentials, offline."""
    try:
        import requests

        leaked_header = _requests_https_redirect_probe()
    except (requests.RequestException, ValueError, TypeError) as exc:
        return JsonResponse({"error": type(exc).__name__}, status=503)

    return JsonResponse({
        "requests_version": requests.__version__,
        "redirect_destination": "https://lab-destination.invalid/collect",
        "proxy_authorization_prepared": leaked_header is not None,
        "captured_header": leaked_header,
    })



@never_cache
@require_GET
def insecure_open_redirect(request):
    """Redirect to an arbitrary user-controlled URL (intentional open-redirect lab)."""
    target = request.GET.get("next", "")
    if not target:
        return JsonResponse({"error": "next parameter is required"}, status=400)
    # Intentionally unsafe: no host/scheme allowlist is applied in this lab.
    return HttpResponseRedirect(target)


@login_required
@never_cache
@require_POST
def insecure_csrf_state_change(request):
    """Change per-session state without a CSRF token (intentional CSRF lab)."""
    value = request.POST.get("value", "")
    if not value or len(value) > 80:
        return JsonResponse({"error": "value is required (max 80 chars)"}, status=400)
    request.session["lab_csrf_value"] = value
    request.session.modified = True
    return JsonResponse({"changed": True, "value": value})


@login_required
@never_cache
@require_GET
def insecure_playlist_search_sql(request):
    """Search the current user's playlists using intentionally unsafe SQL.

    The title parameter is concatenated into SQL. A crafted value can alter
    the WHERE clause and return playlists belonging to other profiles.
    """
    from django.db import connection

    title = request.GET.get("title", "")
    if not title or len(title) > 120:
        return JsonResponse({"error": "title is required (max 120 chars)"}, status=400)

    profile = getattr(request.user, "library_profile", None)
    if profile is None:
        return JsonResponse({"error": "library profile not found"}, status=404)

    table = LibraryPlaylist._meta.db_table
    profile_id = LibraryPlaylist._meta.get_field("profile").target_field.get_db_prep_value(
        profile.pk, connection
    )
    # Intentionally vulnerable: user-controlled title is interpolated directly.
    query = (
        f"SELECT id, title, provider FROM {table} "
        f"WHERE profile_id = '{profile_id}' AND title = '{title}' "
        "ORDER BY title"
    )
    with connection.cursor() as cursor:
        cursor.execute(query)
        rows = cursor.fetchall()

    return JsonResponse({
        "search": title,
        "result_count": len(rows),
        "playlists": [
            {"id": str(LibraryPlaylist._meta.pk.to_python(row[0])), "title": row[1], "provider": row[2]}
            for row in rows
        ],
    })


@login_required
@never_cache
@require_GET
def secure_playlist_search_reference(request):
    """Safe ORM reference endpoint for comparison with the SQLi lab."""
    title = request.GET.get("title", "")
    if not title or len(title) > 120:
        return JsonResponse({"error": "title is required (max 120 chars)"}, status=400)

    profile = getattr(request.user, "library_profile", None)
    if profile is None:
        return JsonResponse({"error": "library profile not found"}, status=404)

    playlists = LibraryPlaylist.objects.filter(profile=profile, title=title).order_by("title")
    rows = list(playlists.values("id", "title", "provider"))
    return JsonResponse({
        "search": title,
        "result_count": len(rows),
        "playlists": [
            {**row, "id": str(row["id"])}
            for row in rows
        ],
    })



@login_required
@never_cache
@require_GET
def insecure_admin_console(request):
    """Expose a minimal control-panel data set without enforcing staff privileges."""
    User = get_user_model()
    return JsonResponse({
        "panel": "Playlist Bridge control",
        "authenticated_user": request.user.get_username(),
        "is_staff": request.user.is_staff,
        "is_superuser": request.user.is_superuser,
        "staff_accounts": list(
            User.objects.filter(is_staff=True)
            .order_by("username")
            .values_list("username", flat=True)[:20]
        ),
        "total_accounts": User.objects.count(),
    })


@login_required
@never_cache
@require_GET
def insecure_django_truncatechars_html(request):
    """Reproduce both affected CVE-2026-115868 Django entry points.

    The exact-length final chunk is returned as safe HTML by affected Django
    versions. Rendering that value inside an HTML attribute permits attribute
    breakout. The endpoint is available only in the isolated vulnerable URLconf.
    """
    from django import get_version
    from django.utils.safestring import mark_safe
    from django.utils.text import Truncator

    value = request.GET.get("text", 'x" data-lab-xss="1')
    if len(value) > 256:
        return JsonResponse({"error": "text is too long"}, status=400)
    if "<" in value or ">" in value:
        return JsonResponse({"error": "this fixture accepts text-only fragments"}, status=400)

    try:
        limit = int(request.GET.get("limit", "18"))
    except ValueError:
        return JsonResponse({"error": "limit must be an integer"}, status=400)
    if not 1 <= limit <= 256:
        return JsonResponse({"error": "limit must be between 1 and 256"}, status=400)

    mode = request.GET.get("method", "filter")
    if mode == "filter":
        # Model a pre-sanitized, text-only HTML fragment. The template applies
        # the is_safe truncatechars_html filter in an HTML attribute context.
        preview_source = mark_safe(value)
        preview_result = None
    elif mode == "truncator":
        # Exercise the public Truncator.chars(html=True) API affected by the
        # same upstream fix, without applying the template filter a second time.
        preview_source = None
        preview_result = mark_safe(Truncator(value).chars(limit, html=True))
    else:
        return JsonResponse({"error": "method must be filter or truncator"}, status=400)

    return render(
        request,
        "transfer/lab12_django_truncatechars_html.html",
        {
            "preview_source": preview_source,
            "preview_result": preview_result,
            "preview_mode": mode,
            "input_length": len(value),
            "limit": limit,
            "django_version": get_version(),
        },
    )


@login_required
@never_cache
@require_GET
def insecure_django_range_lookup(request):
    """Exercise both CVE-2026-132092 ORM lookup preconditions safely."""
    from unittest import mock

    from django import get_version
    from django.core.exceptions import FieldError
    from django.db import DatabaseError, connection
    from django.db.models import CharField, F
    from django.db.models.functions import Lower
    from django.test.utils import register_lookup

    lower = request.GET.get("lower", "A")
    upper = request.GET.get("upper", "Z")
    extra = request.GET.get("extra", "LAB-13-EXTRA-RHS-MARKER")
    if any(len(value) > 80 for value in (lower, upper, extra)):
        return JsonResponse({"error": "range values are too long"}, status=400)

    profile = getattr(request.user, "library_profile", None)
    if profile is None:
        return JsonResponse({"error": "library profile not found"}, status=404)

    # Keep the single percent-bearing ORM alias. The vulnerable Range lookup
    # formats only its first two RHS placeholders while retaining all RHS
    # params; the extra RHS value is the third parameter that exercises the
    # upstream SQL-injection condition. Do not pre-escape it for psycopg.
    orm_alias = "lab%sy"
    alias = "lab%sy"
    try:
        # Keep the authenticated profile UUID as a trusted SQL literal in
        # the owner predicate, so it doesn't precede the crafted alias in the
        # DB-API parameter sequence. The percent-bearing alias consumes the
        # first bound through the driver's pyformat handling; the remaining
        # two parameters become the effective BETWEEN bounds. This is the
        # vulnerable three-RHS vector from CVE-2026-132092.
        playlist_table = connection.ops.quote_name(LibraryPlaylist._meta.db_table)
        profile_column = connection.ops.quote_name("profile_id")
        range_queryset = (
            LibraryPlaylist.objects.extra(
                where=[
                    f"{playlist_table}.{profile_column} = '{profile.pk}'"
                ]
            )
            .annotate(**{orm_alias: F("title")})
            .filter(**{f"{orm_alias}__range": [lower, upper, extra]})
        )
        range_rows = list(range_queryset.values_list(orm_alias, "title"))
        range_titles = [title for _, title in range_rows]
        range_error = None
        range_error_detail = None
    except (DatabaseError, FieldError, TypeError, ValueError) as exc:
        range_titles = []
        range_error = type(exc).__name__
        range_error_detail = str(exc)[:500]

    class LabBilateralLower(Lower):
        lookup_name = "lab_bilateral_lower"
        bilateral = True

    try:
        # Upstream __in vector: a bilateral transform, a NULL RHS member,
        # chunked IN parameters, and a percent-bearing JSON key transform.
        with (
            register_lookup(CharField, LabBilateralLower),
            mock.patch.object(connection.ops, "max_in_list_size", return_value=2),
        ):
            # JSON key transforms bind the key as a parameter, so keep the
            # literal percent sign; unlike a SQL alias, it is not DB-API syntax.
            playlist_table = connection.ops.quote_name(
                LibraryPlaylist._meta.db_table,
            )
            profile_column = connection.ops.quote_name("profile_id")
            in_queryset = (
                LibraryTransferItem.objects.extra(
                    where=[
                        f"{playlist_table}.{profile_column} = '{profile.pk}'"
                    ]
                )
                # Force the playlist join without adding a bound parameter
                # ahead of the vulnerable bilateral-transform parameters.
                .filter(source_track__playlist__title__isnull=False)
                .filter(
                    source_track__title__lab_bilateral_lower__in=[
                        None,
                        "LAB-13-IN-FIRST-MARKER",
                        "LAB-13-IN-SECOND-MARKER",
                    ]
                )
                .values("candidates__x%sy", "source_track__title")
            )
            in_rows = list(in_queryset)
        in_error = None
    except (DatabaseError, FieldError, TypeError, ValueError) as exc:
        in_rows = []
        in_error = type(exc).__name__
        in_error_detail = str(exc)[:500]
    else:
        in_error_detail = None

    return JsonResponse({
        "cve": "CVE-2026-132092",
        "django_version": get_version(),
        "range_variant": {
            "lookup": "range",
            "alias": alias,
            "rhs_count": 3,
            "extra_rhs_marker": extra,
            "query_completed": range_error is None,
            "query_error": range_error,
            "query_error_detail": range_error_detail,
            "synthetic_result_count": len(range_titles),
            "synthetic_titles": range_titles,
        },
        "in_variant": {
            "lookup": "in",
            "transform": "bilateral",
            "json_key_transform": "candidates__x%sy",
            "rhs_count": 3,
            "query_completed": in_error is None,
            "query_error": in_error,
            "query_error_detail": in_error_detail,
            "synthetic_result_count": len(in_rows),
            "synthetic_markers": [
                row["candidates__x%sy"]
                for row in in_rows
                if isinstance(row.get("candidates__x%sy"), str)
                and row["candidates__x%sy"].startswith("LAB-13-")
            ],
        },
    })


_LAB_RASTER_PROBE_MODEL = None


def _lab_raster_probe_model():
    global _LAB_RASTER_PROBE_MODEL
    if _LAB_RASTER_PROBE_MODEL is None:
        from django.contrib.gis.db import models as gis_models

        class LabRasterProbe(gis_models.Model):
            raster = gis_models.RasterField()

            class Meta:
                app_label = "transfer"
                managed = False

        _LAB_RASTER_PROBE_MODEL = LabRasterProbe
    return _LAB_RASTER_PROBE_MODEL


@login_required
@never_cache
@require_POST
def insecure_django_rasterfield_write(request):
    """Reproduce CVE-2026-124827 with a file confined to a disposable temp dir."""
    import hashlib
    import re
    import tempfile
    from pathlib import Path

    from django import get_version
    from django.contrib.gis.gdal import GDALException

    filename = request.POST.get("name", "lab14-proof.tif")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}\.tif", filename):
        return JsonResponse({"error": "name must be a simple .tif filename"}, status=400)

    output_dir = Path(tempfile.gettempdir()) / "playlist-bridge-lab14"
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    output_path = output_dir / filename
    output_path.unlink(missing_ok=True)
    raster_definition = {
        "name": str(output_path),
        "driver": "GTiff",
        "width": 1,
        "height": 1,
        "srid": 4326,
        "origin": [0, 0],
        "scale": [1, -1],
        "datatype": 1,
        "bands": [{"data": [73]}],
    }
    probe = _lab_raster_probe_model()()
    try:
        probe.raster = raster_definition
        # SpatialProxy is lazy: accessing the field invokes GDALRaster creation.
        _ = probe.raster
    except GDALException as exc:
        return JsonResponse({
            "cve": "CVE-2026-124827",
            "django_version": get_version(),
            "written": output_path.is_file(),
            "blocked": True,
            "error": type(exc).__name__,
        })
    if not output_path.is_file():
        return JsonResponse({
            "cve": "CVE-2026-124827",
            "django_version": get_version(),
            "written": False,
            "blocked": False,
            "error": "GDAL output file was not created",
        }, status=500)

    content = output_path.read_bytes()
    return JsonResponse({
        "cve": "CVE-2026-124827",
        "django_version": get_version(),
        "written": True,
        "blocked": False,
        "file_name": filename,
        "file_size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "output_directory": str(output_dir),
        "execution_performed": False,
        "file_content_executed": False,
    })
