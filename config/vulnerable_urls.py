"""URL configuration for the isolated vulnerable training environment."""

from django.urls import path

from .urls import urlpatterns as application_urlpatterns
from transfer.vulnerable_views import insecure_playlist_export

urlpatterns = [
    *application_urlpatterns,
    path(
        "_lab/idor/playlists/<uuid:playlist_id>/",
        insecure_playlist_export,
        name="lab_insecure_playlist_export",
    ),
]
