"""Capture a narrow allowlist of security-relevant user actions without request payloads."""
import hashlib
import ipaddress
import logging
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone
from redis.exceptions import RedisError

from transfer.models import UserAccountBan, UserIPBan, UserSecurityEvent

logger = logging.getLogger(__name__)

AUDITED_ROUTE_NAMES = {
    "library", "playlist_detail", "connections", "transfers", "profile",
    "password_change", "spotify_login", "spotify_callback", "disconnect_spotify",
    "soundcloud_login", "soundcloud_callback", "disconnect_soundcloud",
    "transfer_playlist", "library_update_profile", "library_import_vk",
    "library_import_vk_track", "library_refresh_vk_artwork",
    "library_import_spotify_playlist", "library_import_spotify_track",
    "library_import_spotify_library", "library_import_soundcloud_playlist",
    "library_import_soundcloud_track", "library_upload_soundcloud_track",
    "library_import_soundcloud_library", "library_transfer_playlist",
    "transfer_review", "open_transfer_target", "open_transfer_candidate",
    "search_transfer_item", "select_transfer_candidate", "skip_transfer_item",
    "library_transfer_from_library", "library_open_playlist_source", "library_open_track_source",
    "library_create_playlist", "library_merge_playlists", "library_upload_local_track",
    "library_update_playlist", "library_add_track", "library_move_track",
    "library_update_track", "library_delete_playlist", "library_delete_track",
    "library_track_search", "api_create_transfer",
}
OBJECT_ARGUMENTS = (
    ("playlist_id", "playlist"), ("track_id", "track"),
    ("transfer_id", "transfer"), ("job_id", "transfer_job"),
    ("profile_id", "library_profile"), ("item_id", "transfer_item"),
)


class SecurityActivityMiddleware:
    """Persist route-level metadata after authentication; never inspect request payloads."""

    @staticmethod
    def _record_blocked_access(request, ip, reason):
        user = getattr(request, "user", None)
        authenticated = user is not None and user.is_authenticated
        identity = str(user.pk) if authenticated else ip
        throttle_key = "security:blocked:" + hashlib.sha256(
            f"{reason}:{identity}:{ip}".encode()
        ).hexdigest()
        try:
            if not cache.add(throttle_key, "1", timeout=60):
                return None
        except RedisError:
            # Audit persistence must not depend on Redis availability. Continue
            # with the database write; throttling is best-effort in this case.
            logger.warning("Blocked-access audit throttling unavailable; recording event")

        request_id = uuid4()
        try:
            match = getattr(request, "resolver_match", None)
            UserSecurityEvent.objects.create(
                user=user if authenticated else None,
                username_snapshot=user.get_username()[:254] if authenticated else "",
                event_type=UserSecurityEvent.EventType.ACCESS_BLOCKED,
                ip_address=ip[:45],
                user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:512],
                http_method=request.method[:10],
                route_name=(getattr(match, "url_name", "") or "")[:100],
                response_status=403,
                request_id=request_id,
            )
        except Exception:
            logger.exception("Unable to persist blocked-access security event")
            return None
        request.security_audit_id = request_id
        return request_id

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw_ip = (
            request.META.get("HTTP_X_REAL_IP")
            or request.META.get("REMOTE_ADDR")
            or ""
        ).strip()
        try:
            ip = str(ipaddress.ip_address(raw_ip))
        except ValueError:
            ip = ""
        if ip and UserIPBan.objects.filter(ip_address=ip, revoked_at__isnull=True).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
        ).exists():
            from django.http import HttpResponseForbidden

            request_id = self._record_blocked_access(request, ip, "ip_ban")
            response = HttpResponseForbidden(
                "Доступ с этого IP-адреса ограничен администратором."
            )
            if request_id:
                response["X-Request-ID"] = str(request_id)
            return response
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            restricted = UserAccountBan.objects.filter(
                user_id=user.pk, revoked_at__isnull=True
            ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).exists()
            if restricted:
                from django.http import HttpResponseForbidden

                request_id = self._record_blocked_access(request, ip, "account_ban")
                response = HttpResponseForbidden(
                    "Доступ к учётной записи временно ограничен администратором."
                )
                if request_id:
                    response["X-Request-ID"] = str(request_id)
                return response
        request.security_audit_started = perf_counter()
        request.security_audit_id = uuid4()
        response = self.get_response(request)
        response.headers.setdefault("X-Request-ID", str(request.security_audit_id))
        return self.process_response(request, response)

    def process_response(self, request, response):
        match = getattr(request, "resolver_match", None)
        route_name = getattr(match, "url_name", "") or ""
        user = getattr(request, "user", None)
        is_admin_route = route_name.startswith("admin_console_") or route_name == "admin_console"
        if (
            user is None
            or not user.is_authenticated
            or (route_name not in AUDITED_ROUTE_NAMES and not is_admin_route)
        ):
            return response

        kwargs = getattr(match, "kwargs", {}) or {}
        object_type, object_id = "", ""
        for argument, label in OBJECT_ARGUMENTS:
            if argument in kwargs:
                object_type, object_id = label, str(kwargs[argument])[:80]
                break
        try:
            referer_host = urlsplit(request.META.get("HTTP_REFERER", "")).hostname or ""
        except ValueError:
            referer_host = ""
        started = getattr(request, "security_audit_started", perf_counter())
        request_id = getattr(request, "security_audit_id", uuid4())
        try:
            UserSecurityEvent.objects.create(
                user=user,
                username_snapshot=user.get_username()[:254],
                event_type=UserSecurityEvent.EventType.USER_ACTIVITY,
                ip_address=(request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR") or "")[:45],
                user_agent=(request.META.get("HTTP_USER_AGENT") or "")[:512],
                http_method=request.method[:10],
                route_name=route_name[:100],
                response_status=response.status_code,
                request_id=request_id,
                duration_ms=min(2147483647, max(0, int((perf_counter() - started) * 1000))),
                object_type=object_type,
                object_id=object_id,
                referer_host=referer_host[:255],
            )
        except Exception:
            logger.exception("Unable to persist user activity event")
        return response
