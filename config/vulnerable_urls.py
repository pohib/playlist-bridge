"""URL configuration for the isolated vulnerable training environment."""

from django.urls import path

from .urls import urlpatterns as application_urlpatterns
from transfer.vulnerable_views import (
    insecure_expression_evaluator,
    insecure_playlist_export,
)

urlpatterns = [
    *application_urlpatterns,
    path(
        "_lab/idor/playlists/<uuid:playlist_id>/",
        insecure_playlist_export,
        name="lab_insecure_playlist_export",
    ),
    path(
        "_lab/rce/evaluate/",
        insecure_expression_evaluator,
        name="lab_insecure_expression_evaluator",
    ),
]
