"""URL configuration for the isolated vulnerable training environment."""

from django.urls import path

from transfer.vulnerable_views import (
    insecure_admin_console,
    insecure_csrf_state_change,
    insecure_django_truncatechars_html,
    insecure_django_range_lookup,
    insecure_django_rasterfield_write,
    insecure_expression_evaluator,
    insecure_mime_upload,
    insecure_nltk_model_import,
    insecure_open_redirect,
    insecure_playlist_export,
    insecure_playlist_search_sql,
    insecure_requests_redirect_probe,
    secure_playlist_search_reference,
)

from .urls import urlpatterns as application_urlpatterns

urlpatterns = [
    path(
        "_lab/admin/",
        insecure_admin_console,
        name="lab_insecure_admin_console",
    ),
    path(
        "_lab/redirect/",
        insecure_open_redirect,
        name="lab_insecure_open_redirect",
    ),
    *application_urlpatterns,
    path(
        "_lab/upload/mime/",
        insecure_mime_upload,
        name="lab_insecure_mime_upload",
    ),
    path(
        "_lab/csrf/change-state/",
        insecure_csrf_state_change,
        name="lab_insecure_csrf_state_change",
    ),
    path(
        "_lab/idor/playlists/<uuid:playlist_id>/",
        insecure_playlist_export,
        name="lab_insecure_playlist_export",
    ),
    path(
        "_lab/reference/sqli/playlists/",
        secure_playlist_search_reference,
        name="lab_secure_playlist_search_reference",
    ),
    path(
        "_lab/sqli/playlists/",
        insecure_playlist_search_sql,
        name="lab_insecure_playlist_search_sql",
    ),
    path(
        "_lab/rce/evaluate/",
        insecure_expression_evaluator,
        name="lab_insecure_expression_evaluator",
    ),
    path(
        "_lab/cve/nltk-model/",
        insecure_nltk_model_import,
        name="lab_insecure_nltk_model_import",
    ),
    path(
        "_lab/cve/requests-redirect/",
        insecure_requests_redirect_probe,
        name="lab_insecure_requests_redirect_probe",
    ),
    path(
        "_lab/cve/django-range-lookup/",
        insecure_django_range_lookup,
        name="lab_insecure_django_range_lookup",
    ),
    path(
        "_lab/cve/django-rasterfield-write/",
        insecure_django_rasterfield_write,
        name="lab_insecure_django_rasterfield_write",
    ),
    path(
        "_lab/cve/django-truncatechars-html/",
        insecure_django_truncatechars_html,
        name="lab_insecure_django_truncatechars_html",
    ),
]
