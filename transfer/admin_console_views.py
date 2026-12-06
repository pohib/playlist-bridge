"""Staff-only, permission-scoped Playlist Bridge control panel."""
import hashlib
import ipaddress
import json
import logging
import re
from datetime import timedelta
from functools import wraps
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import permission_required
from django.contrib.auth.hashers import check_password
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import (
    AdminAuditEvent,
    LibraryPlaylist,
    LibraryProfile,
    LibraryTransfer,
    LibraryTransferEvent,
    LibraryTransferItem,
    LibraryTransferOperation,
    LibraryTransferOperationEvent,
    ProviderIntegrationEvent,
    TransferJob,
    UserAccountBan,
    UserIPBan,
    UserSecurityEvent,
)
from .services.common import TransferError

logger = logging.getLogger(__name__)


ADMIN_AUDIT_ACTION_LABELS = {
    "user.activated": "Пользователь активирован",
    "user.deactivated": "Пользователь отключён",
    "user.account_banned": "Доступ пользователя ограничен",
    "user.account_ban_revoked": "Ограничение доступа снято",
    "security.ip_banned": "IP-адрес заблокирован",
    "security.ip_ban_revoked": "Блокировка IP-адреса снята",
    "role.created": "Роль создана",
    "role.updated": "Роль изменена",
    "role.deleted": "Роль удалена",
    "user.groups_updated": "Группы пользователя изменены",
    "auth.login_failed": "Неудачная попытка входа сотрудника",
    "auth.login_throttled": "Попытка входа заблокирована ограничителем",
    "auth.login_succeeded": "Сотрудник вошёл в систему",
    "security.user_events_viewed": "Просмотрена история безопасности пользователя",
    "security.events_viewed": "Просмотрен журнал безопасности",
    "privilege.updated": "Изменены привилегии пользователя",
    "privilege.change_rejected": "Отклонена попытка изменения привилегий",
    "security.ip_bans_viewed": "Просмотрен реестр IP-блокировок",
    "events.center_viewed": "Открыт центр событий",
    "events.acknowledged": "Событие отмечено как проверенное",
    "library.operation_reconciliation_recorded": "Результат сверки внешней операции записан",
}

_SECRET_VALUE_PATTERN = re.compile(
    r"(?i)\b([\w.-]*(?:token|secret|password(?:hash)?|passwd|authorization|"
    r"proxy[_-]?authorization|cookie|set[_-]?cookie|api[_-]?key|"
    r"session[_-]?(?:id|key)|private[_-]?key|signing[_-]?key))\b[\"']?"
    r"(\s*[:=]\s*)(?:Bearer\s+\S+|Basic\s+\S+|\"[^\"]*\"|'[^']*'|[^\s,;}& #]+)"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/-]+=*")
_SENSITIVE_QUERY_PATTERN = re.compile(
    r"(?i)([?&][\w.-]*(?:token|secret|api[_-]?key|"
    r"session[_-]?(?:id|key)|private[_-]?key|signing[_-]?key)=)[^&#\s]+"
)


def _format_admin_duration(total_seconds):
    elapsed_seconds = max(0, int(total_seconds))
    hours, remainder = divmod(elapsed_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours} ч {minutes:02d} мин"
    if minutes:
        return f"{minutes} мин {seconds:02d} сек"
    return f"{seconds} сек"


def _safe_parse_admin_date(value):
    """Parse untrusted date-filter input without turning malformed queries into HTTP 500s."""
    try:
        return parse_date(value.strip()) if isinstance(value, str) else None
    except (TypeError, ValueError):
        return None


def _redact_audit_metadata(value, *, hide_network=True):
    """Redact credentials for everyone and network identifiers for non-superusers."""
    network_keys = {
        "ipaddress", "useragent", "remoteaddr", "forwardedfor", "xforwardedfor", "xrealip",
    }
    secret_keys = {
        "access_token", "accesstoken", "refresh_token", "refreshtoken",
        "client_secret", "clientsecret", "password", "passwd", "passwordhash",
        "authorization", "proxyauthorization", "proxy_authorization",
        "cookie", "setcookie", "set_cookie", "api_key", "apikey",
        "secret", "token", "sessionid", "privatekey", "signingkey",
    }
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            normalized_key = str(key).casefold().replace("-", "_")
            compact_key = normalized_key.replace("_", "")
            is_secret = (
                normalized_key in secret_keys
                or compact_key in secret_keys
                or compact_key.endswith((
                    "token", "secret", "password", "passwd", "authorization",
                    "cookie", "apikey", "sessionid", "privatekey", "signingkey",
                ))
            )
            if is_secret or (hide_network and compact_key in network_keys):
                redacted[key] = "[скрыто]"
            else:
                redacted[key] = _redact_audit_metadata(item, hide_network=hide_network)
        return redacted
    if isinstance(value, list):
        return [_redact_audit_metadata(item, hide_network=hide_network) for item in value]
    if isinstance(value, str):
        return _safe_admin_error(value)
    return value


def _record_admin_audit(request, **fields):
    """Attach the middleware request ID to every privileged audit event."""
    fields.setdefault("request_id", getattr(request, "security_audit_id", None))
    return AdminAuditEvent.objects.create(**fields)


def _safe_admin_error(error):
    """Redact common credential formats before showing provider errors to staff."""
    if not error:
        return "—"
    safe_error = str(error)
    safe_error = _SECRET_VALUE_PATTERN.sub(r"\1\2[скрыто]", safe_error)
    safe_error = _BEARER_PATTERN.sub(r"\1 [скрыто]", safe_error)
    safe_error = _SENSITIVE_QUERY_PATTERN.sub(r"\1[скрыто]", safe_error)
    return safe_error[:500]

def _staff(view):
    @wraps(view)
    @staff_member_required(login_url="login")
    def wrapped(request, *args, **kwargs):
        return view(request, *args, **kwargs)
    return never_cache(wrapped)


@_staff
@require_GET
def console_dashboard(request):
    permissions = {
        "can_view_users": request.user.has_perm("auth.view_user"),
        "can_view_library": request.user.has_perm("transfer.view_libraryprofile"),
        "can_view_jobs": request.user.has_perm("transfer.view_transferjob"),
        "can_view_audit": request.user.has_perm("transfer.view_adminauditevent"),
    }
    if not any(permissions.values()):
        raise PermissionDenied
    context = {
        **permissions,
        "user_count": get_user_model().objects.count() if permissions["can_view_users"] else None,
        "profile_count": LibraryProfile.objects.count() if permissions["can_view_library"] else None,
        "playlist_count": LibraryPlaylist.objects.count() if permissions["can_view_library"] else None,
        "queued_count": TransferJob.objects.filter(status=TransferJob.Status.QUEUED).count() if permissions["can_view_jobs"] else None,
        "running_count": TransferJob.objects.filter(status=TransferJob.Status.RUNNING).count() if permissions["can_view_jobs"] else None,
        "failed_count": TransferJob.objects.filter(status=TransferJob.Status.FAILED).count() if permissions["can_view_jobs"] else None,
        "recent_jobs": TransferJob.objects.only(
            "id", "status", "progress", "total", "created_at", "error"
        )[:8] if permissions["can_view_jobs"] else [],
        "recent_events": AdminAuditEvent.objects.select_related("actor")[:6] if permissions["can_view_audit"] else [],
        "can_view_operational_analytics": request.user.is_superuser,
        "request_error_counts": None,
        "top_error_routes": [],
        "recent_request_errors": [],
    }
    for event in context["recent_events"]:
        event.action_label = ADMIN_AUDIT_ACTION_LABELS.get(
            event.action, "Системное действие"
        )
    if request.user.is_superuser:
        day_ago = timezone.now() - timedelta(hours=24)
        week_ago = timezone.now() - timedelta(days=7)
        audited_requests = UserSecurityEvent.objects.filter(
            event_type__in=(
                UserSecurityEvent.EventType.USER_ACTIVITY,
                UserSecurityEvent.EventType.ACCESS_BLOCKED,
            )
        )
        errors_24h = audited_requests.filter(created_at__gte=day_ago, response_status__gte=400)
        errors_7d = audited_requests.filter(created_at__gte=week_ago, response_status__gte=400)
        context["request_error_counts"] = {
            "total_24h": errors_24h.count(),
            "server_24h": errors_24h.filter(response_status__gte=500).count(),
            "total_7d": errors_7d.count(),
            "server_7d": errors_7d.filter(response_status__gte=500).count(),
        }
        context["top_error_routes"] = list(
            errors_7d.values("route_name").annotate(total=Count("id"))
            .order_by("-total", "route_name")[:5]
        )
        context["recent_request_errors"] = errors_24h.select_related("user")[:8]
    return render(request, "transfer/admin_console/dashboard.html", context)


def _system_check_database():
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
            detail = "Подключение и простой запрос выполняются."
            status = "ok"
            if connection.vendor == "postgresql":
                cursor.execute(
                    "SELECT current_setting('max_connections')::int, "
                    "(SELECT count(*) FROM pg_stat_activity WHERE datname = current_database())"
                )
                max_connections, used_connections = cursor.fetchone()
                detail = f"PostgreSQL: занято {used_connections} из {max_connections} подключений."
                if max_connections and used_connections / max_connections >= 0.8:
                    status = "warning"
                    detail += " Лимит близок к исчерпанию."
        return {
            "status": status,
            "label": "База данных",
            "detail": detail,
        }
    except DatabaseError:
        logger.exception("Admin system health check: database probe failed")
        return {
            "status": "error",
            "label": "База данных",
            "detail": "Не удалось выполнить проверочный запрос.",
        }


def _system_check_cache():
    from uuid import uuid4

    key = f"control:health:{uuid4().hex}"
    try:
        cache.set(key, "ok", timeout=5)
        if cache.get(key) != "ok":
            raise RuntimeError("Cache read-after-write check failed")
        return {
            "status": "ok",
            "label": "Redis / кэш",
            "detail": "Запись и чтение тестового значения работают.",
        }
    except Exception:
        logger.exception("Admin system health check: cache probe failed")
        return {
            "status": "error",
            "label": "Redis / кэш",
            "detail": "Проверка записи или чтения завершилась ошибкой.",
        }


def _system_check_celery_broker():
    try:
        from config.celery import app as celery_app

        with celery_app.connection_for_read(connect_timeout=1) as broker_connection:
            broker_connection.ensure_connection(max_retries=0)
        return {
            "status": "ok",
            "label": "Celery broker",
            "detail": "Соединение с брокером установлено.",
        }
    except Exception:
        logger.exception("Admin system health check: Celery broker probe failed")
        return {
            "status": "error",
            "label": "Celery broker",
            "detail": "Не удалось подключиться к брокеру задач.",
        }


def _system_check_celery_workers():
    try:
        from config.celery import app as celery_app

        workers = celery_app.control.ping(timeout=1)
        if workers:
            names = ", ".join(sorted(item["worker"] for item in workers if item.get("worker")))
            return {
                "status": "ok",
                "label": "Celery workers",
                "detail": f"Отвечают: {names}.",
            }
        return {
            "status": "warning",
            "label": "Celery workers",
            "detail": "Брокер не сообщил об активных worker-процессах.",
        }
    except Exception:
        logger.exception("Admin system health check: Celery worker probe failed")
        return {
            "status": "warning",
            "label": "Celery workers",
            "detail": "Не удалось получить ответ от worker-процессов.",
        }


@_staff
@require_GET
def console_integrations(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    now = timezone.now()
    events = ProviderIntegrationEvent.objects.select_related("transfer_job").order_by("-created_at", "-pk")
    provider = (request.GET.get("provider") or "").strip()
    category = (request.GET.get("category") or "").strip()
    severity = (request.GET.get("severity") or "").strip()
    raw_status_code = (request.GET.get("status_code") or "").strip()
    status_code = None
    if raw_status_code.isdigit() and 100 <= int(raw_status_code) <= 599:
        status_code = int(raw_status_code)
    else:
        raw_status_code = ""
    date_from_raw = (request.GET.get("date_from") or "").strip()
    date_to_raw = (request.GET.get("date_to") or "").strip()
    query = (request.GET.get("q") or "").strip()[:100]
    date_from = _safe_parse_admin_date(date_from_raw)
    date_to = _safe_parse_admin_date(date_to_raw)

    valid_providers = {value for value, _label in ProviderIntegrationEvent.Provider.choices}
    valid_categories = {value for value, _label in ProviderIntegrationEvent.Category.choices}
    valid_severities = {value for value, _label in ProviderIntegrationEvent.Severity.choices}
    if provider in valid_providers:
        events = events.filter(provider=provider)
    else:
        provider = ""
    if category in valid_categories:
        events = events.filter(category=category)
    else:
        category = ""
    if severity in valid_severities:
        events = events.filter(severity=severity)
    else:
        severity = ""
    if status_code is not None:
        events = events.filter(status_code=status_code)
    if date_from and date_to and date_from > date_to:
        events = events.none()
    else:
        if date_from:
            events = events.filter(created_at__date__gte=date_from)
        if date_to:
            events = events.filter(created_at__date__lte=date_to)
    if query:
        events = events.filter(Q(message__icontains=query) | Q(operation__icontains=query))

    summary = ProviderIntegrationEvent.objects.aggregate(
        total=Count("id"),
        last_24h=Count("id", filter=Q(created_at__gte=now - timedelta(hours=24))),
        errors_24h=Count("id", filter=Q(
            created_at__gte=now - timedelta(hours=24),
            severity=ProviderIntegrationEvent.Severity.ERROR,
        )),
        spotify=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.SPOTIFY)),
        vk=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.VK)),
        soundcloud=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.SOUNDCLOUD)),
        deezer=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.DEEZER)),
        itunes=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.ITUNES)),
        youtube_music=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.YOUTUBE_MUSIC)),
        yandex_music=Count("id", filter=Q(provider=ProviderIntegrationEvent.Provider.YANDEX_MUSIC)),
    )
    latest_provider_event = ProviderIntegrationEvent.objects.filter(
        provider=OuterRef("provider")
    ).order_by("-created_at", "-pk")
    latest_provider_error = ProviderIntegrationEvent.objects.filter(
        provider=OuterRef("provider"),
        severity=ProviderIntegrationEvent.Severity.ERROR,
    ).order_by("-created_at", "-pk")
    provider_stats = {
        item["provider"]: item
        for item in ProviderIntegrationEvent.objects.values("provider").annotate(
            total=Count("id"),
            last_24h=Count("id", filter=Q(created_at__gte=now - timedelta(hours=24))),
            errors_24h=Count("id", filter=Q(
                created_at__gte=now - timedelta(hours=24),
                severity=ProviderIntegrationEvent.Severity.ERROR,
            )),
            latest_at=Subquery(latest_provider_event.values("created_at")[:1]),
            latest_severity=Subquery(latest_provider_event.values("severity")[:1]),
            latest_operation=Subquery(latest_provider_event.values("operation")[:1]),
            latest_error_at=Subquery(latest_provider_error.values("created_at")[:1]),
            latest_error_operation=Subquery(latest_provider_error.values("operation")[:1]),
            latest_error_message=Subquery(latest_provider_error.values("message")[:1]),
        )
    }
    provider_health = []
    severity_labels = {
        ProviderIntegrationEvent.Severity.INFO: "Информация",
        ProviderIntegrationEvent.Severity.WARNING: "Предупреждение",
        ProviderIntegrationEvent.Severity.ERROR: "Ошибка",
    }
    for value, label in ProviderIntegrationEvent.Provider.choices:
        stats = provider_stats.get(value, {})
        latest_severity = stats.get("latest_severity")
        provider_health.append({
            "value": value,
            "label": label,
            "total": stats.get("total", 0),
            "last_24h": stats.get("last_24h", 0),
            "errors_24h": stats.get("errors_24h", 0),
            "latest_at": stats.get("latest_at"),
            "latest_operation": stats.get("latest_operation") or "—",
            "latest_error_at": stats.get("latest_error_at"),
            "latest_error_operation": stats.get("latest_error_operation") or "—",
            "latest_error_message": (
                _safe_admin_error(stats.get("latest_error_message"))
                if stats.get("latest_error_message") else ""
            ),
            "latest_severity": latest_severity,
            "latest_severity_label": severity_labels.get(latest_severity, "Нет событий"),
            "state_class": {
                ProviderIntegrationEvent.Severity.INFO: "tag-success",
                ProviderIntegrationEvent.Severity.WARNING: "tag-warn",
                ProviderIntegrationEvent.Severity.ERROR: "tag-danger",
            }.get(latest_severity, ""),
        })
    page = Paginator(events, 30).get_page(request.GET.get("page"))
    for event in page.object_list:
        event.display_message = _safe_admin_error(event.message)
    return render(request, "transfer/admin_console/integrations.html", {
        "page": page,
        "summary": summary,
        "provider_health": provider_health,
        "provider": provider,
        "category": category,
        "severity": severity,
        "status_code": raw_status_code,
        "providers": ProviderIntegrationEvent.Provider.choices,
        "categories": ProviderIntegrationEvent.Category.choices,
        "severities": ProviderIntegrationEvent.Severity.choices,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "query": query,
        "retention_days": settings.INTEGRATION_EVENT_RETENTION_DAYS,
    })


@_staff
@require_GET
def console_system(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    checks = [_system_check_database(), _system_check_cache(), _system_check_celery_broker(), _system_check_celery_workers()]
    spotify_configured = bool(settings.SPOTIFY_CLIENT_ID and settings.SPOTIFY_CLIENT_SECRET)
    soundcloud_configured = bool(
        settings.SOUNDCLOUD_CLIENT_ID and settings.SOUNDCLOUD_CLIENT_SECRET
    )
    integrations = [
        {
            "name": "Spotify · поиск по каталогу",
            "configured": spotify_configured,
            "state_label": "Реквизиты заданы" if spotify_configured else "Не настроено",
            "detail": (
                "Client ID и Secret заданы. Фактический доступ подтверждается только "
                "успешным запросом Spotify API; HTTP 403 означает ограничение на стороне Spotify."
                if spotify_configured
                else "Задай SPOTIFY_CLIENT_ID и SPOTIFY_CLIENT_SECRET в окружении сервера."
            ),
        },
        {
            "name": "SoundCloud · поиск по каталогу",
            "configured": soundcloud_configured,
            "state_label": "Реквизиты заданы" if soundcloud_configured else "Не настроено",
            "detail": (
                "App-level Client ID и Secret заданы; поиск работает без OAuth-подключения пользователя."
                if soundcloud_configured
                else "Задай SOUNDCLOUD_CLIENT_ID и SOUNDCLOUD_CLIENT_SECRET в окружении сервера."
            ),
        },
        {
            "name": "Яндекс Музыка",
            "configured": True,
            "state_label": "Вход через Device Flow",
            "detail": (
                "Подключение аккаунта выполняется через Device Flow. Доступ и refresh-токены "
                "хранятся отдельно для пользовательской сессии в зашифрованном виде; "
                "серверные секреты и значения токенов здесь не отображаются."
            ),
        },
        {
            "name": "YouTube Music",
            "configured": False,
            "state_label": "Только ссылка",
            "detail": "Открывается поисковая страница. Официальный публичный API каталога YouTube Music не подключён.",
        },
        {
            "name": "Apple Music",
            "configured": False,
            "state_label": "Только ссылка",
            "detail": "Открывается поисковая страница. Для поиска по каталогу нужна интеграция Apple Music API и developer token.",
        },
        {
            "name": "VK",
            "configured": bool(settings.VK_API_VERSION),
            "state_label": "Настроено" if settings.VK_API_VERSION else "Не настроено",
            "detail": "Версия API задана." if settings.VK_API_VERSION else "Не задана версия API.",
        },
        {
            "name": "Шифрование токенов",
            "configured": bool(settings.TOKEN_ENCRYPTION_KEY),
            "state_label": "Настроено" if settings.TOKEN_ENCRYPTION_KEY else "Не настроено",
            "detail": "Ключ шифрования задан." if settings.TOKEN_ENCRYPTION_KEY else "Ключ шифрования не задан.",
        },
    ]
    database_backend = {"postgresql": "PostgreSQL", "sqlite": "SQLite"}.get(connection.vendor, connection.vendor)
    deployment_checks = [
        {
            "label": "DEBUG",
            "status": "error" if settings.DEBUG else "ok",
            "state_label": "Включён" if settings.DEBUG else "Выключен",
            "detail": "В production DEBUG должен быть выключен.",
        },
        {
            "label": "Принудительный HTTPS",
            "status": "ok" if settings.SECURE_SSL_REDIRECT else "warning",
            "state_label": "Включён" if settings.SECURE_SSL_REDIRECT else "Выключен",
            "detail": "SECURE_SSL_REDIRECT перенаправляет HTTP-запросы на HTTPS.",
        },
        {
            "label": "Secure cookie сессии",
            "status": "ok" if settings.SESSION_COOKIE_SECURE else "warning",
            "state_label": "Включён" if settings.SESSION_COOKIE_SECURE else "Выключен",
            "detail": "SESSION_COOKIE_SECURE запрещает отправку cookie сессии по обычному HTTP.",
        },
        {
            "label": "Secure cookie CSRF",
            "status": "ok" if settings.CSRF_COOKIE_SECURE else "warning",
            "state_label": "Включён" if settings.CSRF_COOKIE_SECURE else "Выключен",
            "detail": "CSRF_COOKIE_SECURE ограничивает передачу CSRF-cookie защищённым соединением.",
        },
        {
            "label": "HSTS",
            "status": "ok" if settings.SECURE_HSTS_SECONDS >= 31536000 else "warning",
            "state_label": f"{settings.SECURE_HSTS_SECONDS} сек.",
            "detail": "Для production рекомендуется HSTS не менее одного года после проверки HTTPS на всех доменах.",
        },
        {
            "label": "Защита MIME-типа",
            "status": "ok" if settings.SECURE_CONTENT_TYPE_NOSNIFF else "warning",
            "state_label": "Включена" if settings.SECURE_CONTENT_TYPE_NOSNIFF else "Выключена",
            "detail": "X-Content-Type-Options: nosniff снижает риск MIME-sniffing.",
        },
        {
            "label": "Защита от clickjacking",
            "status": "ok" if settings.X_FRAME_OPTIONS in {"DENY", "SAMEORIGIN"} else "warning",
            "state_label": settings.X_FRAME_OPTIONS,
            "detail": "Для приложения обычно достаточно DENY или SAMEORIGIN, если встраивание не требуется.",
        },
    ]
    return render(request, "transfer/admin_console/system.html", {
        "checks": checks,
        "integrations": integrations,
        "deployment_checks": deployment_checks,
        "debug_enabled": settings.DEBUG,
        "secure_redirect": settings.SECURE_SSL_REDIRECT,
        "database_backend": database_backend,
        "database_backend_is_sqlite": connection.vendor == "sqlite",
    })


@_staff
@permission_required("auth.view_user", raise_exception=True)
@require_GET
def console_users(request):
    query = (request.GET.get("q") or "").strip()[:100]
    status = (request.GET.get("status") or "").strip()
    access = (request.GET.get("access") or "").strip()
    users = get_user_model().objects.all().order_by("-date_joined", "-pk")
    if query:
        users = users.filter(Q(username__icontains=query) | Q(email__icontains=query))
    active_bans = UserAccountBan.objects.filter(
        user_id=OuterRef("pk"),
        revoked_at__isnull=True,
    ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    users = users.annotate(has_active_ban=Exists(active_bans))
    if status == "active":
        users = users.filter(is_active=True, has_active_ban=False)
    elif status == "inactive":
        users = users.filter(is_active=False)
    elif status == "banned":
        users = users.filter(is_active=True, has_active_ban=True)
    else:
        status = ""
    if access == "staff":
        users = users.filter(is_staff=True)
    elif access == "users":
        users = users.filter(is_staff=False)
    else:
        access = ""
    page = Paginator(users, 25).get_page(request.GET.get("page"))
    return render(request, "transfer/admin_console/users.html", {
        "page": page,
        "query": query,
        "status": status,
        "access": access,
        "can_change_users": request.user.has_perm("auth.change_user"),
    })

@_staff
@permission_required("auth.view_user", raise_exception=True)
@require_GET
@never_cache
def console_user_detail(request, user_id):
    user_model = get_user_model()
    account = get_object_or_404(
        user_model.objects.prefetch_related("groups", "user_permissions__content_type"),
        pk=user_id,
    )
    audit_queryset = AdminAuditEvent.objects.filter(
        target_type=user_model._meta.label,
        target_id=str(account.pk),
    ).select_related("actor").order_by("-created_at", "-pk")
    audit_page = Paginator(audit_queryset, 20).get_page(request.GET.get("audit_page"))
    audit_events = list(audit_page.object_list)
    audit_page_query = request.GET.copy()
    audit_page_query.pop("audit_page", None)
    audit_previous_query = audit_page_query.copy()
    audit_next_query = audit_page_query.copy()
    if audit_page.has_previous():
        audit_previous_query["audit_page"] = audit_page.previous_page_number()
    if audit_page.has_next():
        audit_next_query["audit_page"] = audit_page.next_page_number()
    for event in audit_events:
        event.action_label = ADMIN_AUDIT_ACTION_LABELS.get(
            event.action, "Системное действие"
        )
    can_change_users = request.user.has_perm("auth.change_user")
    current_groups = list(account.groups.prefetch_related("permissions__content_type").order_by("name"))
    has_unsafe_groups = any(not _is_safe_group(group) for group in current_groups)
    for group in current_groups:
        group.is_safe_role = _is_safe_group(group)
        for permission in group.permissions.all():
            _present_permission(permission)
    can_manage_groups = (
        can_change_users
        and request.user.has_perm("auth.view_group")
        and account.pk != request.user.pk
        and not account.is_superuser
        and not has_unsafe_groups
    )
    safe_groups = Group.objects.prefetch_related("permissions__content_type").order_by("name")
    safe_groups = [group for group in safe_groups if _is_safe_group(group)]
    for group in safe_groups:
        for permission in group.permissions.all():
            _present_permission(permission)
    security_events = []
    security_page = None
    security_filters = {
        "activity_type": "",
        "activity_method": "",
        "activity_ip": "",
        "activity_route": "",
        "activity_user_agent": "",
        "activity_status": "",
        "activity_request_id": "",
        "activity_date_from": request.GET.get("activity_date_from", ""),
        "activity_date_to": request.GET.get("activity_date_to", ""),
    }
    security_summary = None
    latest_ip_event = None
    latest_activity_event = None
    if request.user.is_superuser:
        user_security_events = UserSecurityEvent.objects.filter(user=account)
        latest_ip_event = user_security_events.exclude(ip_address="").order_by("-created_at", "-pk").first()
        latest_activity_event = user_security_events.filter(
            event_type__in=(
                UserSecurityEvent.EventType.USER_ACTIVITY,
                UserSecurityEvent.EventType.ACCESS_BLOCKED,
            )
        ).order_by("-created_at", "-pk").first()
        recent_activity = UserSecurityEvent.objects.filter(
            user=account, created_at__gte=timezone.now() - timedelta(days=30)
        )
        security_summary = recent_activity.aggregate(
            successful_logins=Count("id", filter=Q(event_type=UserSecurityEvent.EventType.LOGIN_SUCCEEDED)),
            failed_logins=Count("id", filter=Q(event_type=UserSecurityEvent.EventType.LOGIN_FAILED)),
            throttled_logins=Count("id", filter=Q(event_type=UserSecurityEvent.EventType.LOGIN_THROTTLED)),
            user_actions=Count("id", filter=Q(event_type=UserSecurityEvent.EventType.USER_ACTIVITY)),
            failed_requests=Count(
                "id",
                filter=Q(
                    event_type__in=(
                        UserSecurityEvent.EventType.USER_ACTIVITY,
                        UserSecurityEvent.EventType.ACCESS_BLOCKED,
                    ),
                    response_status__gte=400,
                ),
            ),
            server_errors=Count(
                "id",
                filter=Q(
                    event_type__in=(
                        UserSecurityEvent.EventType.USER_ACTIVITY,
                        UserSecurityEvent.EventType.ACCESS_BLOCKED,
                    ),
                    response_status__gte=500,
                ),
            ),
        )
        activity_queryset = UserSecurityEvent.objects.filter(user=account)
        valid_event_types = {value for value, _label in UserSecurityEvent.EventType.choices}
        activity_type = (request.GET.get("activity_type") or "").strip()
        if activity_type in valid_event_types:
            activity_queryset = activity_queryset.filter(event_type=activity_type)
            security_filters["activity_type"] = activity_type
        activity_method = (request.GET.get("activity_method") or "").strip().upper()[:12]
        if activity_method:
            activity_queryset = activity_queryset.filter(
                event_type__in=(
                    UserSecurityEvent.EventType.USER_ACTIVITY,
                    UserSecurityEvent.EventType.ACCESS_BLOCKED,
                ),
                http_method=activity_method,
            )
            security_filters["activity_method"] = activity_method
        activity_ip = (request.GET.get("activity_ip") or "").strip()[:45]
        if activity_ip:
            activity_queryset = activity_queryset.filter(ip_address=activity_ip)
            security_filters["activity_ip"] = activity_ip
        activity_route = (request.GET.get("activity_route") or "").strip()[:100]
        if activity_route:
            activity_queryset = activity_queryset.filter(
                event_type__in=(
                    UserSecurityEvent.EventType.USER_ACTIVITY,
                    UserSecurityEvent.EventType.ACCESS_BLOCKED,
                ),
                route_name=activity_route,
            )
            security_filters["activity_route"] = activity_route
        activity_user_agent = (request.GET.get("activity_user_agent") or "").strip()[:160]
        if activity_user_agent:
            activity_queryset = activity_queryset.filter(user_agent__icontains=activity_user_agent)
            security_filters["activity_user_agent"] = activity_user_agent
        raw_activity_status = (request.GET.get("activity_status") or "").strip()
        activity_status = None
        if raw_activity_status.isdigit():
            candidate_status = int(raw_activity_status)
            if 100 <= candidate_status <= 599:
                activity_status = candidate_status
                activity_queryset = activity_queryset.filter(
                    event_type__in=(
                        UserSecurityEvent.EventType.USER_ACTIVITY,
                        UserSecurityEvent.EventType.ACCESS_BLOCKED,
                    ),
                    response_status=activity_status,
                )
                security_filters["activity_status"] = str(activity_status)
        raw_request_id = (request.GET.get("activity_request_id") or "").strip()
        if raw_request_id:
            try:
                request_id = UUID(raw_request_id)
            except (TypeError, ValueError, AttributeError):
                security_filters["activity_request_id"] = ""
            else:
                activity_queryset = activity_queryset.filter(request_id=request_id)
                security_filters["activity_request_id"] = str(request_id)
        activity_date_from = _safe_parse_admin_date(security_filters["activity_date_from"])
        activity_date_to = _safe_parse_admin_date(security_filters["activity_date_to"])
        if security_filters["activity_date_from"] and not activity_date_from:
            security_filters["activity_date_from"] = ""
        if security_filters["activity_date_to"] and not activity_date_to:
            security_filters["activity_date_to"] = ""
        if activity_date_from and activity_date_to and activity_date_from > activity_date_to:
            activity_queryset = activity_queryset.none()
        else:
            if activity_date_from:
                activity_queryset = activity_queryset.filter(created_at__date__gte=activity_date_from)
            if activity_date_to:
                activity_queryset = activity_queryset.filter(created_at__date__lte=activity_date_to)
        activity_queryset = activity_queryset.order_by("-created_at", "-pk")
        security_page = Paginator(activity_queryset, 20).get_page(request.GET.get("activity_page"))
        security_events = list(security_page.object_list)
        for event in security_events:
            event.audit_url = (
                f"{reverse('admin_console_audit')}?q={event.request_id}"
                if event.event_type in {
                    UserSecurityEvent.EventType.USER_ACTIVITY,
                    UserSecurityEvent.EventType.ACCESS_BLOCKED,
                } and event.request_id
                else ""
            )
        security_filters["activity_count"] = security_page.paginator.count
        security_filters["event_types"] = UserSecurityEvent.EventType.choices
        _record_admin_audit(request, 
            actor=request.user,
            action="security.user_events_viewed",
            target_type=user_model._meta.label,
            target_id=str(account.pk),
            metadata={
                "event_count": len(security_events),
                "filters_applied": bool(
                    security_filters["activity_type"] or security_filters["activity_method"]
                    or security_filters["activity_ip"]
                    or security_filters["activity_route"] or security_filters["activity_user_agent"]
                    or security_filters["activity_status"]
                    or security_filters["activity_request_id"] or activity_date_from or activity_date_to
                ),
            },
        )
    account_ban_queryset = UserAccountBan.objects.filter(user=account).select_related(
        "created_by", "revoked_by"
    ).order_by("-created_at", "-pk")
    account_ban_page = Paginator(account_ban_queryset, 20).get_page(
        request.GET.get("ban_page")
    )
    ban_page_query = request.GET.copy()
    ban_page_query.pop("ban_page", None)
    ban_previous_query = ban_page_query.copy()
    ban_next_query = ban_page_query.copy()
    if account_ban_page.has_previous():
        ban_previous_query["ban_page"] = account_ban_page.previous_page_number()
    if account_ban_page.has_next():
        ban_next_query["ban_page"] = account_ban_page.next_page_number()
    individual_permissions = list(account.user_permissions.all().order_by(
        "content_type__app_label", "codename"
    ))
    for permission in individual_permissions:
        _present_permission(permission)
    return render(request, "transfer/admin_console/user_detail.html", {
        "account": account,
        "account_ban_page": account_ban_page,
        "ban_previous_query": ban_previous_query.urlencode(),
        "ban_next_query": ban_next_query.urlencode(),
        "audit_page": audit_page,
        "audit_previous_query": audit_previous_query.urlencode(),
        "audit_next_query": audit_next_query.urlencode(),
        "can_manage_account_bans": request.user.has_perm("auth.change_user") and account.pk != request.user.pk and not account.is_superuser,
        "security_events": security_events,
        "security_page": security_page,
        "security_filters": security_filters,
        "security_summary": security_summary,
        "latest_ip_event": latest_ip_event,
        "latest_activity_event": latest_activity_event,
        "can_view_security": request.user.is_superuser,
        "groups": current_groups,
        "safe_groups": safe_groups,
        "has_unsafe_groups": has_unsafe_groups,
        "can_manage_groups": can_manage_groups,
        "permissions": individual_permissions,
        "audit_events": audit_events,
        "can_toggle_account": (
            can_change_users and account.pk != request.user.pk and not account.is_superuser
        ),
    })


@_staff
@permission_required("auth.change_user", raise_exception=True)
@require_POST
@transaction.atomic
def console_toggle_user(request, user_id):
    target = get_object_or_404(get_user_model().objects.select_for_update(), pk=user_id)
    if target.pk == request.user.pk or target.is_superuser:
        raise PermissionDenied("Нельзя менять состояние собственной или superuser-учётной записи.")

    requested_state = request.POST.get("is_active")
    if requested_state not in {"0", "1"}:
        messages.error(request, "Не удалось определить требуемое состояние учётной записи.")
        return redirect("admin_console_user_detail", user_id=target.pk)

    desired_is_active = requested_state == "1"
    if target.is_active == desired_is_active:
        messages.info(
            request,
            f"Учётная запись {target.get_username()} уже "
            f"{'активна' if target.is_active else 'отключена'}.",
        )
        return redirect("admin_console_users")

    before = {"is_active": target.is_active}
    target.is_active = desired_is_active
    target.save(update_fields=["is_active"])
    _record_admin_audit(
        request,
        actor=request.user,
        action="user.activated" if target.is_active else "user.deactivated",
        target_type=get_user_model()._meta.label,
        target_id=str(target.pk),
        metadata={"username": target.get_username(), "before": before, "after": {"is_active": target.is_active}},
    )
    messages.success(
        request,
        f"Учётная запись {target.get_username()} "
        f"{'активирована' if target.is_active else 'деактивирована'}.",
    )
    return redirect("admin_console_users")




@_staff
@permission_required("auth.change_user", raise_exception=True)
@require_POST
@transaction.atomic
def console_create_account_ban(request, user_id):
    target = get_object_or_404(get_user_model().objects.select_for_update(), pk=user_id)
    if target.pk == request.user.pk or target.is_superuser:
        raise PermissionDenied("Нельзя блокировать собственную или superuser-учётную запись.")
    reason = (request.POST.get("reason") or "").strip()[:240]
    if not reason:
        messages.error(request, "Укажите причину блокировки.")
        return redirect("admin_console_user_detail", user_id=target.pk)
    raw_hours = (request.POST.get("duration_hours") or "").strip()
    expires_at = None
    if raw_hours:
        try:
            hours = int(raw_hours)
            if not 1 <= hours <= 8760:
                raise ValueError
            expires_at = timezone.now() + timedelta(hours=hours)
        except ValueError:
            messages.error(request, "Срок блокировки должен быть от 1 до 8760 часов.")
            return redirect("admin_console_user_detail", user_id=target.pk)
    ban = UserAccountBan.objects.create(user=target, reason=reason, created_by=request.user, expires_at=expires_at)
    _record_admin_audit(
        request,
        actor=request.user,
        action="user.account_banned",
        target_type=get_user_model()._meta.label,
        target_id=str(target.pk),
        metadata={
            "ban_id": str(ban.pk),
            "before": None,
            "after": {
                "active": True,
                "expires_at": expires_at.isoformat() if expires_at else None,
            },
        },
    )
    messages.success(request, f"Доступ для {target.get_username()} ограничен.")
    return redirect("admin_console_user_detail", user_id=target.pk)


@_staff
@permission_required("auth.change_user", raise_exception=True)
@require_POST
@transaction.atomic
def console_revoke_account_ban(request, user_id, ban_id):
    target = get_object_or_404(get_user_model().objects.select_for_update(), pk=user_id)
    if target.pk == request.user.pk or target.is_superuser:
        raise PermissionDenied("Нельзя изменять собственную или superuser-учётную запись.")
    ban = get_object_or_404(
        UserAccountBan.objects.select_for_update().filter(
            user=target,
            revoked_at__isnull=True,
        ).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())),
        pk=ban_id,
    )
    before = {
        "active": ban.is_active,
        "expires_at": ban.expires_at.isoformat() if ban.expires_at else None,
    }
    ban.revoked_at, ban.revoked_by = timezone.now(), request.user
    ban.save(update_fields=["revoked_at", "revoked_by"])
    _record_admin_audit(
        request,
        actor=request.user,
        action="user.account_ban_revoked",
        target_type=get_user_model()._meta.label,
        target_id=str(target.pk),
        metadata={
            "ban_id": str(ban.pk),
            "before": before,
            "after": {"active": False, "revoked": True},
        },
    )
    messages.success(request, "Ограничение снято.")
    return redirect("admin_console_user_detail", user_id=target.pk)

@_staff
@require_GET
def console_ip_bans(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    query = (request.GET.get("q") or "").strip()[:100]
    status = (request.GET.get("status") or "active").strip()
    now = timezone.now()
    bans = UserIPBan.objects.select_related("created_by", "revoked_by")
    active_filter = Q(revoked_at__isnull=True) & (
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    )
    expired_filter = Q(revoked_at__isnull=True, expires_at__lte=now)
    if status == "active":
        bans = bans.filter(active_filter)
    elif status == "expired":
        bans = bans.filter(expired_filter)
    elif status == "revoked":
        bans = bans.filter(revoked_at__isnull=False)
    else:
        status = "all"
    if query:
        bans = bans.filter(
            Q(ip_address__icontains=query)
            | Q(reason__icontains=query)
            | Q(created_by__username__icontains=query)
            | Q(revoked_by__username__icontains=query)
        )
    page = Paginator(bans.order_by("-created_at", "-pk"), 30).get_page(request.GET.get("page"))
    context = {
        "page": page,
        "query": query,
        "status": status,
        "now": now,
        "active_count": UserIPBan.objects.filter(active_filter).count(),
        "expired_count": UserIPBan.objects.filter(expired_filter).count(),
        "revoked_count": UserIPBan.objects.filter(revoked_at__isnull=False).count(),
    }
    _record_admin_audit(request, 
        actor=request.user,
        action="security.ip_bans_viewed",
        target_type="transfer.UserIPBan",
        metadata={"result_count": page.paginator.count, "status": status, "search": bool(query)},
    )
    return render(request, "transfer/admin_console/ip_bans.html", context)


def _lock_ip_ban_address(address):
    """Serialize concurrent first-time bans for the same address on PostgreSQL."""
    if connection.vendor != "postgresql":
        return
    lock_key = int.from_bytes(
        hashlib.sha256(address.encode("utf-8")).digest()[:8],
        byteorder="big",
        signed=True,
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_key])


@_staff
@require_POST
@transaction.atomic
def console_create_ip_ban(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    try:
        address = str(ipaddress.ip_address((request.POST.get("ip_address") or "").strip()))
    except ValueError:
        messages.error(request, "Укажите корректный IP-адрес.")
        return redirect("admin_console_ip_bans")
    _lock_ip_ban_address(address)
    reason = (request.POST.get("reason") or "").strip()[:240]
    if not reason:
        messages.error(request, "Укажите причину блокировки.")
        return redirect("admin_console_ip_bans")
    raw_hours = (request.POST.get("duration_hours") or "").strip()
    expires_at = None
    if raw_hours:
        try:
            hours = int(raw_hours)
            if not 1 <= hours <= 8760:
                raise ValueError
            expires_at = timezone.now() + timedelta(hours=hours)
        except ValueError:
            messages.error(request, "Срок блокировки должен быть от 1 до 8760 часов.")
            return redirect("admin_console_ip_bans")
    now = timezone.now()
    existing_active_ban = (
        UserIPBan.objects.select_for_update()
        .filter(ip_address=address, revoked_at__isnull=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        .order_by("-created_at", "-pk")
        .first()
    )
    if existing_active_ban:
        messages.info(
            request,
            f"IP-адрес {address} уже заблокирован. Сначала снимите действующую блокировку.",
        )
        return redirect("admin_console_ip_bans")

    ban = UserIPBan.objects.create(
        ip_address=address,
        reason=reason,
        created_by=request.user,
        expires_at=expires_at,
    )
    _record_admin_audit(request, 
        actor=request.user,
        action="security.ip_banned",
        target_type="transfer.UserIPBan",
        target_id=str(ban.pk),
        metadata={"before": None, "after": {"ip_address": address, "reason": reason, "expires_at": expires_at.isoformat() if expires_at else None, "created_by_id": request.user.pk, "active": True}, "source": "ip_ban_registry"},
    )
    messages.success(request, f"IP-адрес {address} заблокирован.")
    return redirect("admin_console_ip_bans")


@_staff
@require_POST
@transaction.atomic
def console_revoke_ip_ban_global(request, ban_id):
    if not request.user.is_superuser:
        raise PermissionDenied
    ban = get_object_or_404(
        UserIPBan.objects.select_for_update()
        .filter(revoked_at__isnull=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())),
        pk=ban_id,
    )
    ban.revoked_at, ban.revoked_by = timezone.now(), request.user
    ban.save(update_fields=["revoked_at", "revoked_by"])
    _record_admin_audit(request, 
        actor=request.user,
        action="security.ip_ban_revoked",
        target_type="transfer.UserIPBan",
        target_id=str(ban.pk),
        metadata={"before": {"ip_address": str(ban.ip_address), "reason": ban.reason, "expires_at": ban.expires_at.isoformat() if ban.expires_at else None, "active": True}, "after": {"ip_address": str(ban.ip_address), "reason": ban.reason, "expires_at": ban.expires_at.isoformat() if ban.expires_at else None, "revoked_by_id": request.user.pk, "active": False}, "source": "ip_ban_registry"},
    )
    messages.success(request, f"Блокировка IP {ban.ip_address} снята.")
    return redirect("admin_console_ip_bans")


@_staff
@permission_required("transfer.view_transferjob", raise_exception=True)
@require_GET
def console_jobs(request):
    status = (request.GET.get("status") or "").strip()
    query = (request.GET.get("q") or "").strip()[:100]
    now = timezone.now()
    stale_cutoff = now - timedelta(minutes=5)
    dispatch_retry_cutoff = now - timedelta(seconds=120)
    all_jobs = TransferJob.objects.all().order_by("-created_at", "-pk")
    job_summary = all_jobs.aggregate(
        queued=Count("id", filter=Q(status=TransferJob.Status.QUEUED)),
        running=Count("id", filter=Q(status=TransferJob.Status.RUNNING)),
        succeeded=Count("id", filter=Q(status=TransferJob.Status.SUCCEEDED)),
        failed=Count("id", filter=Q(status=TransferJob.Status.FAILED)),
        stale_running=Count(
            "id",
            filter=Q(status=TransferJob.Status.RUNNING) & (
                Q(heartbeat_at__lt=stale_cutoff)
                | Q(heartbeat_at__isnull=True, started_at__lt=stale_cutoff)
            ),
        ),
        awaiting_dispatch=Count(
            "id",
            filter=Q(status=TransferJob.Status.QUEUED) & (
                Q(dispatch_attempted_at__isnull=True)
                | Q(dispatch_attempted_at__lte=dispatch_retry_cutoff)
            ),
        ),
        failed_24h=Count(
            "id",
            filter=Q(
                status=TransferJob.Status.FAILED,
                finished_at__gte=now - timedelta(hours=24),
            ),
        ),
    )
    jobs = all_jobs
    valid_statuses = {value for value, _label in TransferJob.Status.choices}
    if status in valid_statuses:
        jobs = jobs.filter(status=status)
    else:
        status = ""
    if query:
        jobs = jobs.filter(Q(source_url__icontains=query) | Q(error__icontains=query))

    attention = (request.GET.get("attention") or "").strip()
    if attention == "stale":
        jobs = jobs.filter(
            status=TransferJob.Status.RUNNING,
        ).filter(
            Q(heartbeat_at__lt=stale_cutoff)
            | Q(heartbeat_at__isnull=True, started_at__lt=stale_cutoff)
        )
    elif attention == "awaiting_dispatch":
        jobs = jobs.filter(
            status=TransferJob.Status.QUEUED,
        ).filter(
            Q(dispatch_attempted_at__isnull=True)
            | Q(dispatch_attempted_at__lte=dispatch_retry_cutoff)
        )
    elif attention == "failed_24h":
        jobs = jobs.filter(
            status=TransferJob.Status.FAILED,
            finished_at__gte=now - timedelta(hours=24),
        )
    else:
        attention = ""

    page = Paginator(jobs, 25).get_page(request.GET.get("page"))
    for job in page.object_list:
        job.source_host = urlsplit(job.source_url).hostname or "—"
        job.admin_error = _safe_admin_error(job.error)
        job.is_stale = bool(
            job.status == TransferJob.Status.RUNNING
            and (
                (job.heartbeat_at and job.heartbeat_at < stale_cutoff)
                or (
                    job.heartbeat_at is None
                    and job.started_at
                    and job.started_at < stale_cutoff
                )
            )
        )
        if job.status == TransferJob.Status.QUEUED:
            if job.dispatch_attempted_at is None:
                job.dispatch_state = "Ещё не отправлялась"
                job.dispatch_state_detail = "Нет зарегистрированной попытки публикации в Celery."
            elif job.dispatch_attempted_at <= dispatch_retry_cutoff:
                job.dispatch_state = "Можно повторить dispatch"
                job.dispatch_state_detail = "Прошло не менее 120 секунд после последней попытки."
            else:
                job.dispatch_state = "Ожидает подтверждения worker"
                job.dispatch_state_detail = "Попытка публикации была менее 120 секунд назад."
        elif job.status == TransferJob.Status.RUNNING:
            job.dispatch_state = "Выполняется"
            job.dispatch_state_detail = "Heartbeat просрочен." if job.is_stale else "Heartbeat актуален."
        elif job.status == TransferJob.Status.SUCCEEDED:
            job.dispatch_state = "Завершена"
            job.dispatch_state_detail = "Задача завершилась успешно."
        else:
            job.dispatch_state = "Завершилась с ошибкой"
            job.dispatch_state_detail = "Изучите безопасно отфильтрованное сообщение об ошибке."
    can_view_library_transfers = request.user.has_perm("transfer.view_libraryprofile")
    library_transfer_summary = None
    library_transfers = []
    library_page = None
    oldest_library_queued = None
    oldest_library_running = None
    library_oldest_queued_age = "—"
    library_oldest_running_heartbeat_age = "—"
    library_status = ""
    library_provider = ""
    library_providers = LibraryPlaylist.Provider.choices
    library_attention = ""
    library_query = (request.GET.get("library_q") or "").strip()[:100]
    if can_view_library_transfers:
        library_stale_filter = (
            Q(status=LibraryTransfer.Status.QUEUED, created_at__lt=stale_cutoff)
            | (
                Q(status=LibraryTransfer.Status.RUNNING)
                & (
                    Q(heartbeat_at__lt=stale_cutoff)
                    | Q(heartbeat_at__isnull=True, created_at__lt=stale_cutoff)
                )
            )
        )
        failure_event_cutoff = now - timedelta(hours=24)
        all_library_transfers = LibraryTransfer.objects.select_related(
            "profile", "source_playlist"
        ).annotate(
            has_recent_failure_event=Exists(
                LibraryTransferEvent.objects.filter(
                    transfer_id=OuterRef("pk"),
                    event_type=LibraryTransferEvent.Type.FAILED,
                    created_at__gte=failure_event_cutoff,
                )
            )
        )
        oldest_library_queued = all_library_transfers.filter(
            status=LibraryTransfer.Status.QUEUED
        ).order_by("created_at").first()
        oldest_library_running = all_library_transfers.filter(
            status=LibraryTransfer.Status.RUNNING,
            heartbeat_at__isnull=False,
        ).order_by("heartbeat_at").first()
        if oldest_library_queued:
            library_oldest_queued_age = _format_admin_duration(
                (now - oldest_library_queued.created_at).total_seconds()
            )
        if oldest_library_running:
            library_oldest_running_heartbeat_age = _format_admin_duration(
                (now - oldest_library_running.heartbeat_at).total_seconds()
            )
        uncertain_operation_statuses = (LibraryTransferOperation.Status.UNCERTAIN,)
        uncertain_operation_count = LibraryTransferOperation.objects.filter(
            status__in=uncertain_operation_statuses,
        ).count()
        transfers_with_uncertain_operations = all_library_transfers.filter(
            operations__status__in=uncertain_operation_statuses,
        ).distinct().count()
        stale_operation_cutoff = now - timedelta(minutes=5)
        stale_operation_count = LibraryTransferOperation.objects.filter(
            status=LibraryTransferOperation.Status.IN_PROGRESS,
            updated_at__lt=stale_operation_cutoff,
        ).count()
        transfers_with_stale_operations = all_library_transfers.filter(
            operations__status=LibraryTransferOperation.Status.IN_PROGRESS,
            operations__updated_at__lt=stale_operation_cutoff,
        ).distinct().count()
        library_transfer_summary = all_library_transfers.aggregate(
            queued=Count("id", filter=Q(status=LibraryTransfer.Status.QUEUED)),
            running=Count("id", filter=Q(status=LibraryTransfer.Status.RUNNING)),
            review=Count("id", filter=Q(status=LibraryTransfer.Status.REVIEW)),
            completed=Count("id", filter=Q(status=LibraryTransfer.Status.COMPLETED)),
            failed=Count("id", filter=Q(status=LibraryTransfer.Status.FAILED)),
            stale=Count("id", filter=library_stale_filter),
            failed_24h=Count(
                "id",
                filter=Q(
                    status=LibraryTransfer.Status.FAILED,
                    has_recent_failure_event=True,
                ),
            ),
            awaiting_dispatch=Count(
                "id",
                filter=Q(status=LibraryTransfer.Status.QUEUED) & (
                    Q(dispatch_attempted_at__isnull=True)
                    | Q(dispatch_attempted_at__lte=dispatch_retry_cutoff)
                ),
            ),
        )
        library_transfers_query = all_library_transfers.annotate(
            uncertain_operation_count=Count(
                "operations",
                filter=Q(operations__status__in=uncertain_operation_statuses),
                distinct=True,
            ),
            stale_operation_count=Count(
                "operations",
                filter=Q(
                    operations__status=LibraryTransferOperation.Status.IN_PROGRESS,
                    operations__updated_at__lt=stale_operation_cutoff,
                ),
                distinct=True,
            ),
        )
        valid_library_statuses = {
            value for value, _label in LibraryTransfer.Status.choices
        }
        library_status = (request.GET.get("library_status") or "").strip()
        if library_status in valid_library_statuses:
            library_transfers_query = library_transfers_query.filter(
                status=library_status
            )
        else:
            library_status = ""
        valid_library_providers = {
            value for value, _label in LibraryPlaylist.Provider.choices
        }
        library_provider = (request.GET.get("library_provider") or "").strip()
        if library_provider in valid_library_providers:
            library_transfers_query = library_transfers_query.filter(
                target_provider=library_provider
            )
        else:
            library_provider = ""
        library_attention = (request.GET.get("library_attention") or "").strip()
        if library_attention == "stale":
            library_transfers_query = library_transfers_query.filter(
                library_stale_filter
            )
        elif library_attention == "failed_24h":
            library_transfers_query = library_transfers_query.filter(
                status=LibraryTransfer.Status.FAILED,
                has_recent_failure_event=True,
            )
        elif library_attention == "awaiting_dispatch":
            library_transfers_query = library_transfers_query.filter(
                status=LibraryTransfer.Status.QUEUED,
            ).filter(
                Q(dispatch_attempted_at__isnull=True)
                | Q(dispatch_attempted_at__lte=dispatch_retry_cutoff)
            )
        elif library_attention == "needs_reconciliation":
            library_transfers_query = library_transfers_query.filter(
                operations__status__in=uncertain_operation_statuses,
            ).distinct()
        elif library_attention == "stale_operations":
            library_transfers_query = library_transfers_query.filter(
                operations__status=LibraryTransferOperation.Status.IN_PROGRESS,
                operations__updated_at__lt=stale_operation_cutoff,
            ).distinct()
        else:
            library_attention = ""
        if library_query:
            library_transfers_query = library_transfers_query.filter(
                Q(source_playlist__title__icontains=library_query)
                | Q(profile__display_name__icontains=library_query)
                | Q(target_provider__icontains=library_query)
                | Q(error__icontains=library_query)
            )
        library_page = Paginator(library_transfers_query.order_by("-created_at", "-pk"), 20).get_page(request.GET.get("library_page"))
        library_transfers = list(library_page.object_list)
        for library_transfer in library_transfers:
            library_transfer.target_label = library_transfer.get_target_provider_display()
            library_transfer.stage_label = (
                library_transfer.stage_detail or library_transfer.stage
            )
            if library_transfer.status == LibraryTransfer.Status.QUEUED:
                if library_transfer.dispatch_attempted_at is None:
                    library_transfer.dispatch_state = "Ожидает первой отправки"
                elif library_transfer.dispatch_attempted_at <= dispatch_retry_cutoff:
                    library_transfer.dispatch_state = "Ожидает повторной отправки"
                else:
                    library_transfer.dispatch_state = "Отправлена, ожидает worker"
            elif library_transfer.status == LibraryTransfer.Status.RUNNING:
                library_transfer.dispatch_state = "Worker выполняет задачу"
            else:
                library_transfer.dispatch_state = ""
            library_transfer.admin_error = _safe_admin_error(library_transfer.error)
            library_transfer.is_stale = bool(
                (
                    library_transfer.status == LibraryTransfer.Status.QUEUED
                    and library_transfer.created_at < stale_cutoff
                )
                or (
                    library_transfer.status == LibraryTransfer.Status.RUNNING
                    and (
                        (
                            library_transfer.heartbeat_at
                            and library_transfer.heartbeat_at < stale_cutoff
                        )
                        or (
                            library_transfer.heartbeat_at is None
                            and library_transfer.created_at < stale_cutoff
                        )
                    )
                )
            )
            finished_at = library_transfer.completed_at
            if (
                finished_at is None
                and library_transfer.status in {
                    LibraryTransfer.Status.REVIEW,
                    LibraryTransfer.Status.COMPLETED,
                    LibraryTransfer.Status.FAILED,
                }
            ):
                finished_at = library_transfer.heartbeat_at
            library_transfer.duration_display = _format_admin_duration(
                ((finished_at or now) - library_transfer.created_at).total_seconds()
            )
    return render(request, "transfer/admin_console/jobs.html", {
        "page": page, "status": status, "query": query,
        "statuses": TransferJob.Status.choices,
        "attention": attention,
        "job_summary": job_summary,
        "can_view_library_transfers": can_view_library_transfers,
        "library_transfer_summary": library_transfer_summary,
        "uncertain_operation_count": uncertain_operation_count if can_view_library_transfers else 0,
        "transfers_with_uncertain_operations": (
            transfers_with_uncertain_operations if can_view_library_transfers else 0
        ),
        "stale_operation_count": stale_operation_count if can_view_library_transfers else 0,
        "transfers_with_stale_operations": (
            transfers_with_stale_operations if can_view_library_transfers else 0
        ),
        "library_transfers": library_transfers,
        "library_page": library_page,
        "library_statuses": LibraryTransfer.Status.choices,
        "library_status": library_status,
        "library_provider": library_provider,
        "library_providers": library_providers,
        "library_attention": library_attention,
        "library_query": library_query,
        "oldest_library_queued": oldest_library_queued,
        "oldest_library_running": oldest_library_running,
        "library_oldest_queued_age": library_oldest_queued_age,
        "library_oldest_running_heartbeat_age": library_oldest_running_heartbeat_age,
    })


@_staff
@permission_required("transfer.view_transferjob", raise_exception=True)
@require_GET
def console_job_detail(request, job_id):
    job = get_object_or_404(TransferJob, pk=job_id)
    profile = LibraryProfile.objects.filter(
        session_fingerprint=job.session_fingerprint
    ).select_related("user").first()
    now = timezone.now()
    activity_at = job.heartbeat_at or job.started_at
    stale_cutoff = now - timedelta(minutes=5)
    stale = bool(
        job.status == TransferJob.Status.RUNNING
        and activity_at
        and activity_at < stale_cutoff
    )
    dispatch_retry_cutoff = now - timedelta(seconds=120)
    if job.status == TransferJob.Status.QUEUED:
        if job.dispatch_attempted_at is None:
            dispatch_state = "Ожидает первой отправки"
            dispatch_state_detail = "Публикация задачи в Celery ещё не регистрировалась. Проверьте периодический dispatcher и брокер."
        elif job.dispatch_attempted_at <= dispatch_retry_cutoff:
            dispatch_state = "Ожидает повторной отправки"
            dispatch_state_detail = "Последняя попытка старше 120 секунд. Dispatcher должен повторно подобрать задачу."
        else:
            dispatch_state = "Ожидает запуска worker"
            dispatch_state_detail = "Попытка публикации недавняя. Проверьте worker, если ожидание затянулось."
    elif job.status == TransferJob.Status.RUNNING:
        dispatch_state = "Worker выполняет задачу"
        dispatch_state_detail = (
            "Heartbeat не обновлялся более пяти минут. Проверьте worker и логи."
            if stale else "Heartbeat обновляется в пределах контрольного интервала."
        )
    elif job.status == TransferJob.Status.SUCCEEDED:
        dispatch_state = "Задача завершена"
        dispatch_state_detail = "Перенос отмечен как успешно завершённый."
    else:
        dispatch_state = "Задача завершилась с ошибкой"
        dispatch_state_detail = "Изучите сообщение об ошибке и связанные события интеграций."
    integration_events = []
    integration_event_count = 0
    if request.user.is_superuser:
        integration_events = list(
            job.integration_events.select_related("user").order_by("-created_at")[:20]
        )
        for event in integration_events:
            event.display_message = _safe_admin_error(event.message)
        integration_event_count = job.integration_events.count()
    return render(request, "transfer/admin_console/job_detail.html", {
        "job": job, "profile": profile,
        "source_host": urlsplit(job.source_url).hostname or "—",
        "display_error": _safe_admin_error(job.error),
        "stale": stale,
        "dispatch_state": dispatch_state,
        "dispatch_state_detail": dispatch_state_detail,
        "activity_at": activity_at,
        "integration_events": integration_events,
        "integration_event_count": integration_event_count,
        "can_view_integration_events": request.user.is_superuser,
    })


@_staff
@permission_required("transfer.view_libraryprofile", raise_exception=True)
@require_GET
def console_library_transfer_detail(request, transfer_id):
    transfer = get_object_or_404(
        LibraryTransfer.objects.select_related(
            "profile__user", "source_playlist", "target_playlist"
        ),
        pk=transfer_id,
    )
    now = timezone.now()
    activity_at = (
        transfer.dispatch_attempted_at or transfer.created_at
        if transfer.status == LibraryTransfer.Status.QUEUED
        else transfer.heartbeat_at or transfer.created_at
    )
    stale = bool(
        transfer.status in {LibraryTransfer.Status.QUEUED, LibraryTransfer.Status.RUNNING}
        and activity_at < now - timedelta(minutes=5)
    )
    all_items = transfer.items.all()
    item_summary = all_items.aggregate(
        total=Count("id"),
        pending=Count("id", filter=Q(status=LibraryTransferItem.Status.PENDING)),
        matched=Count("id", filter=Q(status=LibraryTransferItem.Status.MATCHED)),
        skipped=Count("id", filter=Q(status=LibraryTransferItem.Status.SKIPPED)),
    )
    items = all_items.select_related("source_track").order_by("position", "pk")
    item_status = (request.GET.get("status") or "").strip()
    valid_item_statuses = {
        value for value, _label in LibraryTransferItem.Status.choices
    }
    if item_status in valid_item_statuses:
        items = items.filter(status=item_status)
    else:
        item_status = ""
    query = (request.GET.get("q") or "").strip()[:100]
    if query:
        items = items.filter(
            Q(source_track__title__icontains=query)
            | Q(source_track__artist__icontains=query)
            | Q(source_track__album__icontains=query)
        )
    page = Paginator(items, 50).get_page(request.GET.get("page"))
    transfer_event_count = transfer.events.count()
    transfer_events = list(
        transfer.events.order_by("-created_at", "-pk")[:50]
    )
    transfer_events.reverse()
    transfer_operation_count = transfer.operations.count()
    operations = transfer.operations.select_related("item__source_track")
    operation_status = (request.GET.get("operation_status") or "").strip()
    valid_operation_statuses = {
        value for value, _label in LibraryTransferOperation.Status.choices
    }
    if operation_status in valid_operation_statuses:
        operations = operations.filter(status=operation_status)
    else:
        operation_status = ""
    operation_type = (request.GET.get("operation_type") or "").strip()
    valid_operation_types = {
        value for value, _label in LibraryTransferOperation.Type.choices
    }
    if operation_type in valid_operation_types:
        operations = operations.filter(operation_type=operation_type)
    else:
        operation_type = ""
    filtered_operation_count = operations.count()
    transfer_operations = list(
        operations.order_by("-created_at", "-pk")[:30]
    )
    operation_history = {}
    if transfer_operations:
        history_rows = (
            LibraryTransferOperationEvent.objects.filter(
                operation_id__in=[operation.pk for operation in transfer_operations]
            )
            .order_by("-created_at", "-pk")[:300]
        )
        for history_event in history_rows:
            rows = operation_history.setdefault(history_event.operation_id, [])
            if len(rows) < 10:
                rows.append(history_event)
    operation_stage_labels = {
        "intent_recorded": "Намерение сохранено",
        "playlist_created": "Плейлист создан",
        "provider_mutation_pending": "Ожидается подтверждение изменения",
        "provider_confirmed": "Провайдер подтвердил изменение",
        "provider_confirmed_by_read_only_reconciliation": "Провайдер подтвердил изменение после сверки",
    }
    stale_operation_cutoff = now - timedelta(minutes=5)
    for operation in transfer_operations:
        operation.history = list(reversed(operation_history.get(operation.pk, [])))
        operation.display_error = _safe_admin_error(operation.error_message)
        operation.is_stale = bool(
            operation.status == LibraryTransferOperation.Status.IN_PROGRESS
            and operation.updated_at < stale_operation_cutoff
        )
        operation.age_display = _format_admin_duration(
            (now - operation.updated_at).total_seconds()
        )
        result = operation.result if isinstance(operation.result, dict) else {}
        provider_result = result.get("provider_result")
        checkpoint = (
            result.get("playlist_id")
            or result.get("target_playlist_id")
            or (
                provider_result.get("id")
                if isinstance(provider_result, dict)
                else None
            )
        )
        operation.has_remote_checkpoint = bool(checkpoint)
        operation.checkpoint_suffix = str(checkpoint)[-4:] if checkpoint else ""
        stage = result.get("stage", "")
        operation.stage_display = operation_stage_labels.get(stage, stage or "Этап не зафиксирован")
        if operation.status == LibraryTransferOperation.Status.UNCERTAIN:
            operation.recovery_mode_label = "Требуется сверка · автоматический повтор заблокирован"
            operation.recovery_block_reason = (
                "Внешний запрос мог завершиться на стороне провайдера. Контрольный ID "
                "позволяет найти объект, но сам по себе не подтверждает полноту изменения."
                if checkpoint else
                "Нет сохранённого контрольного ID. Нельзя надёжно определить созданный объект "
                "только по локальным данным."
            )
            operation.recovery_guidance = (
                "Сверьте состав целевого плейлиста у провайдера. "
                "Не запускайте повторную публикацию или добавление трека."
                if checkpoint else
                "Проверьте целевой аккаунт и плейлисты по времени создания и названию. "
                "Без подтверждения результата повторный запуск запрещён."
            )
        elif operation.status == LibraryTransferOperation.Status.IN_PROGRESS and operation.is_stale:
            operation.recovery_mode_label = "Требуется диагностика worker · повтор заблокирован"
            operation.recovery_block_reason = (
                "Истёк интервал активности, но это не доказывает остановку worker: "
                "внешний запрос может ещё выполняться или ожидать ответа."
            )
            operation.recovery_guidance = (
                "Проверьте состояние worker и журнал интеграций. "
                "Сначала установите, завершился ли внешний запрос."
            )
        elif operation.status == LibraryTransferOperation.Status.IN_PROGRESS:
            operation.recovery_mode_label = "Выполняется · вмешательство не требуется"
            operation.recovery_block_reason = "Операция обновлялась недавно; дождитесь результата."
            operation.recovery_guidance = "Операция ещё выполняется. Дождитесь обновления статуса."
        elif operation.status == LibraryTransferOperation.Status.SUCCEEDED:
            operation.recovery_mode_label = "Подтверждена · восстановление не требуется"
            operation.recovery_block_reason = "Операция отмечена как успешно завершённая."
            operation.recovery_guidance = ""
        else:
            operation.recovery_mode_label = "Состояние не классифицировано"
            operation.recovery_block_reason = "Проверьте журнал операции перед любыми действиями."
            operation.recovery_guidance = ""
        operation.related_track_title = (
            operation.item.source_track.title
            if operation.item_id and operation.item
            else ""
        )
        operation.can_record_reconciliation = (
            operation.status == LibraryTransferOperation.Status.UNCERTAIN
            and request.user.has_perm("transfer.add_adminauditevent")
            and request.user.has_perm("transfer.view_adminauditevent")
        )
        operation.can_verify_reconciliation = (
            operation.status == LibraryTransferOperation.Status.UNCERTAIN
            and operation.operation_type == LibraryTransferOperation.Type.MANUAL_MATCH
            and operation.item_id is not None
            and request.user.has_perm("transfer.add_adminauditevent")
            and request.user.has_perm("transfer.view_adminauditevent")
        )

    can_view_operation_audit = request.user.has_perm("transfer.view_adminauditevent")
    reconciliation_records = {}
    if can_view_operation_audit and transfer_operations:
        audit_rows = (
            AdminAuditEvent.objects.filter(
                action="library.operation_reconciliation_recorded",
                target_type=LibraryTransferOperation._meta.label,
                target_id__in=[str(operation.pk) for operation in transfer_operations],
            )
            .select_related("actor")
            .order_by("-created_at")[:100]
        )
        for audit in audit_rows:
            metadata = audit.metadata if isinstance(audit.metadata, dict) else {}
            audit.display_note = _safe_admin_error(metadata.get("note", ""))
            audit.outcome_label = _RECONCILIATION_OUTCOMES.get(
                metadata.get("outcome"),
                "Результат не указан",
            )
            audit.actor_label = audit.actor.get_username() if audit.actor else "Система"
            reconciliation_records.setdefault(audit.target_id, []).append(audit)
    for operation in transfer_operations:
        operation.reconciliation_records = reconciliation_records.get(str(operation.pk), [])
        timeline = []
        for event in operation.history:
            if event.event_type == LibraryTransferOperationEvent.Type.CREATED:
                title = "Операция создана"
                detail = ""
            elif event.event_type == LibraryTransferOperationEvent.Type.STATUS_CHANGED:
                title = "Изменение статуса"
                detail = f"{event.from_status_display} — {event.to_status_display}"
            else:
                title = "Изменение этапа"
                detail = f"{event.from_stage or '—'} — {event.to_stage or '—'}"
            timeline.append({
                "created_at": event.created_at,
                "title": title,
                "detail": detail,
                "actor": "Система",
                "kind": "lifecycle",
            })
        for record in operation.reconciliation_records:
            metadata = record.metadata if isinstance(record.metadata, dict) else {}
            timeline.append({
                "created_at": record.created_at,
                "title": f"Сверка: {record.outcome_label}",
                "detail": record.display_note,
                "actor": record.actor_label,
                "kind": "reconciliation",
            })
        operation.recovery_timeline = sorted(
            timeline, key=lambda entry: entry["created_at"]
        )[-20:]
    dispatch_retry_cutoff = now - timedelta(seconds=120)
    if transfer.status == LibraryTransfer.Status.QUEUED:
        if transfer.dispatch_attempted_at is None:
            dispatch_state = "Ожидает первой отправки"
        elif transfer.dispatch_attempted_at <= dispatch_retry_cutoff:
            dispatch_state = "Ожидает автоматической повторной отправки"
        else:
            dispatch_state = "Отправлена, ожидает подтверждения worker"
    elif transfer.status == LibraryTransfer.Status.RUNNING:
        dispatch_state = "Worker выполняет задачу"
    else:
        dispatch_state = "Не требуется"
    duration_display = _format_admin_duration(
        ((transfer.completed_at or now) - transfer.created_at).total_seconds()
    )
    activity_age_display = (
        _format_admin_duration((now - activity_at).total_seconds())
        if transfer.status in {LibraryTransfer.Status.QUEUED, LibraryTransfer.Status.RUNNING}
        else "—"
    )
    return render(request, "transfer/admin_console/library_transfer_detail.html", {
        "transfer": transfer,
        "page": page,
        "item_summary": item_summary,
        "transfer_events": transfer_events,
        "transfer_event_count": transfer_event_count,
        "transfer_operations": transfer_operations,
        "transfer_operation_count": transfer_operation_count,
        "filtered_operation_count": filtered_operation_count,
        "can_view_operation_audit": can_view_operation_audit,
        "operation_status": operation_status,
        "operation_statuses": LibraryTransferOperation.Status.choices,
        "operation_type": operation_type,
        "operation_types": LibraryTransferOperation.Type.choices,
        "item_status": item_status,
        "item_statuses": LibraryTransferItem.Status.choices,
        "query": query,
        "activity_at": activity_at,
        "activity_age_display": activity_age_display,
        "stale": stale,
        "display_error": _safe_admin_error(transfer.error),
        "duration_display": duration_display,
        "dispatch_state": dispatch_state,
        "dispatch_attempts": transfer.dispatch_attempts,
        "dispatch_attempted_at": transfer.dispatch_attempted_at,
    })


_RECONCILIATION_OUTCOMES = {
    "confirmed_present": "Изменение найдено у провайдера",
    "confirmed_absent": "Изменение не найдено у провайдера",
    "inconclusive": "Результат сверки не определён",
}


@_staff
@permission_required("transfer.view_libraryprofile", raise_exception=True)
@permission_required("transfer.add_adminauditevent", raise_exception=True)
@require_POST
@transaction.atomic
def console_record_library_operation_reconciliation(request, transfer_id, operation_id):
    """Append an operator's read-only provider-check result without changing transfer state."""
    transfer = get_object_or_404(
        LibraryTransfer.objects.select_for_update(),
        pk=transfer_id,
    )
    operation = get_object_or_404(
        LibraryTransferOperation.objects.select_for_update(),
        pk=operation_id,
        transfer=transfer,
    )
    if operation.status != LibraryTransferOperation.Status.UNCERTAIN:
        messages.error(request, "Записывать результат сверки можно только для операций, требующих сверки.")
        return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)

    outcome = (request.POST.get("outcome") or "").strip()
    if outcome not in _RECONCILIATION_OUTCOMES:
        messages.error(request, "Выберите корректный результат сверки.")
        return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)

    note = " ".join((request.POST.get("note") or "").split())
    if len(note) < 10:
        messages.error(request, "Добавьте пояснение к результату сверки (не менее 10 символов).")
        return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)

    _record_admin_audit(
        request,
        actor=request.user,
        action="library.operation_reconciliation_recorded",
        target_type=LibraryTransferOperation._meta.label,
        target_id=str(operation.pk),
        metadata={
            "outcome": outcome,
            "outcome_label": _RECONCILIATION_OUTCOMES[outcome],
            "operation_type": operation.operation_type,
            "note": _safe_admin_error(note),
            "transfer_id": str(transfer.pk),
        },
    )
    messages.success(
        request,
        "Результат сверки записан в аудит. Статус операции не изменён; повторная отправка по-прежнему заблокирована.",
    )
    return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)


@_staff
@permission_required("transfer.view_libraryprofile", raise_exception=True)
@permission_required("transfer.add_adminauditevent", raise_exception=True)
@permission_required("transfer.view_adminauditevent", raise_exception=True)
@require_POST
def console_verify_library_operation_reconciliation(request, transfer_id, operation_id):
    """Run a read-only provider check for a checkpointed manual-match operation."""
    transfer = get_object_or_404(LibraryTransfer, pk=transfer_id)
    operation = get_object_or_404(
        LibraryTransferOperation,
        pk=operation_id,
        transfer=transfer,
    )
    if (
        operation.status != LibraryTransferOperation.Status.UNCERTAIN
        or operation.operation_type != LibraryTransferOperation.Type.MANUAL_MATCH
        or operation.item_id is None
    ):
        messages.error(request, "Автоматическая сверка для этой операции недоступна.")
        return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)

    from .services.library_transfer_reconciliation import reconcile_uncertain_manual_match

    try:
        result = reconcile_uncertain_manual_match(operation.pk)
    except TransferError as exc:
        result = {
            "outcome": "inconclusive",
            "message": _safe_admin_error(str(exc)) or "Не удалось завершить сверку.",
        }
    except Exception:
        logger.exception(
            "Admin read-only reconciliation failed for operation %s",
            operation.pk,
        )
        result = {
            "outcome": "inconclusive",
            "message": "Не удалось выполнить проверку у провайдера. Подробности сохранены в журнале сервера.",
        }

    _record_admin_audit(
        request,
        actor=request.user,
        action="library.operation_reconciliation_recorded",
        target_type=LibraryTransferOperation._meta.label,
        target_id=str(operation.pk),
        metadata={
            "outcome": result["outcome"],
            "outcome_label": _RECONCILIATION_OUTCOMES[result["outcome"]],
            "operation_type": operation.operation_type,
            "note": _safe_admin_error(result["message"]),
            "transfer_id": str(transfer.pk),
            "verification_method": "read_only_provider_snapshot",
        },
    )
    if result["outcome"] == "confirmed_present":
        messages.success(request, result["message"])
    else:
        messages.warning(request, result["message"])
    return redirect("admin_console_library_transfer_detail", transfer_id=transfer.pk)


@_staff
@permission_required("transfer.view_libraryprofile", raise_exception=True)
@require_GET
def console_library(request):
    query = (request.GET.get("q") or "").strip()[:100]
    profiles = LibraryProfile.objects.select_related("user").annotate(
        playlists_count=Count("playlists", distinct=True),
        tracks_count=Count("playlists__tracks", distinct=True),
    ).order_by("-updated_at", "-pk")
    if query:
        profiles = profiles.filter(
            Q(display_name__icontains=query) | Q(user__username__icontains=query)
        )
    page = Paginator(profiles, 25).get_page(request.GET.get("page"))
    return render(request, "transfer/admin_console/library.html", {
        "page": page, "query": query,
    })


@_staff
@permission_required("transfer.view_libraryprofile", raise_exception=True)
@require_GET
def console_library_detail(request, profile_id):
    profile = get_object_or_404(
        LibraryProfile.objects.select_related("user"), pk=profile_id
    )
    playlists = profile.playlists.annotate(
        tracks_count=Count("tracks", distinct=True)
    ).order_by("-updated_at", "-pk")
    playlist_page = Paginator(playlists, 10).get_page(
        request.GET.get("playlist_page")
    )

    selected_playlist_id = (request.GET.get("playlist") or "").strip()
    selected_playlist = None
    track_page = None
    if selected_playlist_id:
        selected_playlist = get_object_or_404(
            LibraryPlaylist.objects.filter(profile=profile),
            pk=selected_playlist_id,
        )
        tracks = selected_playlist.tracks.order_by("position", "created_at", "pk")
        track_page = Paginator(tracks, 50).get_page(
            request.GET.get("track_page")
        )

    transfers = profile.transfers.select_related(
        "source_playlist", "target_playlist"
    ).order_by("-created_at", "-pk")
    transfer_page = Paginator(transfers, 20).get_page(
        request.GET.get("transfer_page")
    )
    return render(request, "transfer/admin_console/library_detail.html", {
        "profile": profile,
        "playlist_page": playlist_page,
        "selected_playlist": selected_playlist,
        "track_page": track_page,
        "transfer_page": transfer_page,
        "playlist_count": playlist_page.paginator.count,
        "track_count": LibraryPlaylist.objects.filter(
            profile=profile
        ).aggregate(total=Count("tracks"))["total"] or 0,
        "transfer_count": transfer_page.paginator.count,
    })


@_staff
@permission_required("transfer.view_adminauditevent", raise_exception=True)
@require_GET
def console_audit(request):
    query = (request.GET.get("q") or "").strip()[:100]
    action = (request.GET.get("action") or "").strip()[:100]
    actor = (request.GET.get("actor") or "").strip()[:150]
    target_type = (request.GET.get("target_type") or "").strip()[:100]
    date_from = _safe_parse_admin_date((request.GET.get("date_from") or "").strip())
    date_to = _safe_parse_admin_date((request.GET.get("date_to") or "").strip())
    events = AdminAuditEvent.objects.select_related("actor").order_by("-created_at", "-pk")
    if query:
        query_filter = (
            Q(actor__username__icontains=query)
            | Q(target_id__icontains=query)
            | Q(target_type__icontains=query)
            | Q(action__icontains=query)
        )
        # Full audit metadata may contain network identifiers. Only superusers,
        # who can already view those fields, may search inside it.
        if request.user.is_superuser:
            query_filter |= Q(metadata__icontains=query)
        try:
            query_filter |= Q(request_id=UUID(query))
        except (TypeError, ValueError, AttributeError):
            pass
        events = events.filter(query_filter)
    if action:
        events = events.filter(action=action)
    if actor:
        events = events.filter(actor__username__icontains=actor)
    available_target_types = list(
        AdminAuditEvent.objects.order_by().values_list("target_type", flat=True).distinct()
    )
    if target_type in available_target_types:
        events = events.filter(target_type=target_type)
    else:
        target_type = ""
    if date_from and date_to and date_from > date_to:
        events = events.none()
    else:
        if date_from:
            events = events.filter(created_at__date__gte=date_from)
        if date_to:
            events = events.filter(created_at__date__lte=date_to)
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    action_labels = ADMIN_AUDIT_ACTION_LABELS
    user_model = get_user_model()
    for event in page.object_list:
        event.action_label = action_labels.get(event.action, "Системное действие")
        event.target_url = (
            reverse("admin_console_user_detail", args=[event.target_id])
            if event.target_type == user_model._meta.label and event.target_id.isdigit()
            else ""
        )
        event.request_id_url = (
            f"{reverse('admin_console_security')}?q={event.request_id}"
            if request.user.is_superuser and event.request_id
            else ""
        )
        event.display_metadata = _redact_audit_metadata(
            event.metadata, hide_network=not request.user.is_superuser
        )
        event.display_metadata_text = json.dumps(
            event.display_metadata, ensure_ascii=False, sort_keys=True, indent=2, default=str
        )
    return render(request, "transfer/admin_console/audit.html", {
        "page": page, "query": query, "action": action, "actor": actor,
        "target_type": target_type, "target_types": available_target_types,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "actions": AdminAuditEvent.objects.order_by().values_list("action", flat=True).distinct(),
        "action_options": [
            {
                "value": value,
                "label": action_labels.get(value, "Системное действие"),
            }
            for value in AdminAuditEvent.objects.order_by()
            .values_list("action", flat=True).distinct()
        ],
    })



@_staff
@require_GET
def console_security(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    query = (request.GET.get("q") or "").strip()[:100]
    event_type = (request.GET.get("event_type") or "").strip()
    raw_response_status = (request.GET.get("response_status") or "").strip()
    response_status = None
    if raw_response_status.isdigit():
        candidate_status = int(raw_response_status)
        if 100 <= candidate_status <= 599:
            response_status = candidate_status
        else:
            raw_response_status = ""
    else:
        raw_response_status = ""
    date_from = _safe_parse_admin_date((request.GET.get("date_from") or "").strip())
    date_to = _safe_parse_admin_date((request.GET.get("date_to") or "").strip())
    events = UserSecurityEvent.objects.select_related("user").order_by("-created_at", "-pk")
    valid_types = {value for value, _label in UserSecurityEvent.EventType.choices}
    if event_type in valid_types:
        events = events.filter(event_type=event_type)
    else:
        event_type = ""
    if response_status is not None:
        events = events.filter(
            event_type__in=(
                UserSecurityEvent.EventType.USER_ACTIVITY,
                UserSecurityEvent.EventType.ACCESS_BLOCKED,
            ),
            response_status=response_status,
        )
    if query:
        search_filter = (
            Q(username_snapshot__icontains=query)
            | Q(ip_address__icontains=query)
            | Q(user_agent__icontains=query)
            | Q(http_method__icontains=query)
            | Q(route_name__icontains=query)
            | Q(object_type__icontains=query)
            | Q(object_id__icontains=query)
            | Q(referer_host__icontains=query)
        )
        try:
            search_filter |= Q(request_id=UUID(query))
        except (TypeError, ValueError, AttributeError):
            pass
        if query.isdecimal():
            candidate_status = int(query)
            if 100 <= candidate_status <= 599:
                search_filter |= Q(response_status=candidate_status)
        events = events.filter(search_filter)
    if date_from and date_to and date_from > date_to:
        events = events.none()
    else:
        if date_from:
            events = events.filter(created_at__date__gte=date_from)
        if date_to:
            events = events.filter(created_at__date__lte=date_to)
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    for event in page.object_list:
        event.audit_url = (
            f"{reverse('admin_console_audit')}?q={event.request_id}"
            if event.event_type in {
                UserSecurityEvent.EventType.USER_ACTIVITY,
                UserSecurityEvent.EventType.ACCESS_BLOCKED,
            } and event.request_id
            else ""
        )
    _record_admin_audit(request, 
        actor=request.user,
        action="security.events_viewed",
        target_type="transfer.UserSecurityEvent",
        metadata={"event_count": len(page.object_list), "filters_applied": bool(query or event_type or response_status or date_from or date_to)},
    )
    return render(request, "transfer/admin_console/security.html", {
        "page": page, "query": query, "event_type": event_type,
        "response_status": raw_response_status,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
        "event_types": UserSecurityEvent.EventType.choices,
    })



@_staff
@require_GET
def console_events(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    now = timezone.now()
    stale_before = now - timedelta(minutes=5)
    category = (request.GET.get("category") or "").strip()
    if category not in {"admin", "security", "transfer"}:
        category = ""
    acknowledged_at_by_key = {}
    for target_type, target_id, acknowledged_at in (
        AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type__in=("security", "transfer", "library_transfer"),
        )
        .order_by("created_at", "pk")
        .values_list("target_type", "target_id", "created_at")
    ):
        acknowledged_at_by_key[(target_type, target_id)] = acknowledged_at

    def _was_acknowledged(target_type, target_id, occurred_at):
        acknowledged_at = acknowledged_at_by_key.get((target_type, str(target_id)))
        return acknowledged_at is not None and acknowledged_at >= occurred_at

    feed_limits = []
    if not category or category == "admin":
        feed_limits.append(
            AdminAuditEvent.objects.exclude(action="events.center_viewed").count() > 300
        )
    if not category or category == "security":
        feed_limits.append(
            UserSecurityEvent.objects.exclude(
                event_type=UserSecurityEvent.EventType.USER_ACTIVITY
            ).count() > 300
        )
    if not category or category == "transfer":
        feed_limits.extend((
            TransferJob.objects.filter(status=TransferJob.Status.FAILED).count() > 150,
            TransferJob.objects.filter(status=TransferJob.Status.RUNNING).filter(
                Q(heartbeat_at__lt=stale_before)
                | Q(heartbeat_at__isnull=True, started_at__lt=stale_before)
            ).count() > 150,
            LibraryTransfer.objects.filter(status=LibraryTransfer.Status.FAILED).count() > 150,
            LibraryTransfer.objects.filter(
                Q(status=LibraryTransfer.Status.RUNNING)
                & (
                    Q(heartbeat_at__lt=stale_before)
                    | Q(heartbeat_at__isnull=True, created_at__lt=stale_before)
                )
                | Q(status=LibraryTransfer.Status.QUEUED, created_at__lt=stale_before)
                & (
                    Q(dispatch_attempted_at__isnull=True)
                    | Q(dispatch_attempted_at__lt=stale_before)
                )
                & (Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=stale_before))
            ).count() > 150,
        ))
    feed_truncated = any(feed_limits)
    events = []
    labels = ADMIN_AUDIT_ACTION_LABELS
    user_label = get_user_model()._meta.label
    for item in (
        AdminAuditEvent.objects.exclude(action="events.center_viewed")
        .select_related("actor")
        .order_by("-created_at")[:300]
    ):
        target_url = (
            reverse("admin_console_user_detail", args=[item.target_id])
            if item.target_type == user_label and item.target_id.isdigit()
            else ""
        )
        events.append({
            "occurred_at": item.created_at,
            "category": "admin",
            "event_id": str(item.pk),
            "category_label": "Администрирование",
            "severity": "info",
            "severity_label": "Информация",
            "title": labels.get(item.action, "Системное действие"),
            "actor": item.actor.get_username() if item.actor else "Система",
            "target": f"{item.target_type} · {item.target_id}".strip(" ·") or "—",
            "target_url": target_url,
            "detail": "Изменение записано в журнал аудита.",
            "acknowledgeable": False,
            "is_acknowledged": False,
        })

    security_labels = {
        UserSecurityEvent.EventType.LOGIN_SUCCEEDED: ("Успешный вход", "info", "Информация"),
        UserSecurityEvent.EventType.LOGIN_FAILED: ("Неудачная попытка входа", "warning", "Предупреждение"),
        UserSecurityEvent.EventType.LOGIN_THROTTLED: ("Попытка входа ограничена", "danger", "Высокий риск"),
        UserSecurityEvent.EventType.ACCESS_BLOCKED: ("Заблокированная попытка доступа", "danger", "Высокий риск"),
    }
    for item in UserSecurityEvent.objects.exclude(
        event_type=UserSecurityEvent.EventType.USER_ACTIVITY
    ).select_related("user").order_by("-created_at")[:300]:
        title, severity, severity_label = security_labels.get(
            item.event_type,
            ("Событие безопасности", "warning", "Предупреждение"),
        )
        acknowledgeable = item.event_type in {
            UserSecurityEvent.EventType.LOGIN_FAILED,
            UserSecurityEvent.EventType.LOGIN_THROTTLED,
            UserSecurityEvent.EventType.ACCESS_BLOCKED,
        }
        events.append({
            "occurred_at": item.created_at,
            "category": "security",
            "category_label": "Безопасность",
            "severity": severity,
            "severity_label": severity_label,
            "title": title,
            "actor": item.username_snapshot or "Неизвестный пользователь",
            "target": item.user.get_username() if item.user else "Удалённая учётная запись",
            "target_url": reverse("admin_console_user_detail", args=[item.user_id]) if item.user_id else "",
            "detail": "Событие авторизации. Подробности доступны в журнале безопасности.",
            "acknowledgeable": acknowledgeable,
            "is_acknowledged": _was_acknowledged("security", item.pk, item.created_at),
            "event_type": "security",
            "event_id": str(item.pk),
        })

    failed_jobs = TransferJob.objects.filter(
        status=TransferJob.Status.FAILED
    ).order_by("-finished_at", "-created_at")[:150]
    stale_jobs = TransferJob.objects.filter(status=TransferJob.Status.RUNNING).filter(
        Q(heartbeat_at__lt=stale_before)
        | Q(heartbeat_at__isnull=True, started_at__lt=stale_before)
    ).order_by("heartbeat_at", "started_at")[:150]
    for item in failed_jobs:
        events.append({
            "occurred_at": item.finished_at or item.created_at,
            "category": "transfer",
            "category_label": "Переносы",
            "severity": "danger",
            "severity_label": "Ошибка",
            "title": "Перенос завершился ошибкой",
            "actor": "Система",
            "target": str(item.pk),
            "target_url": reverse("admin_console_job_detail", args=[item.pk]),
            "detail": "Откройте карточку задачи для безопасной диагностики.",
            "acknowledgeable": True,
            "is_acknowledged": _was_acknowledged("transfer", item.pk, item.finished_at or item.created_at),
            "event_type": "transfer",
            "event_id": str(item.pk),
        })
    for item in stale_jobs:
        events.append({
            "occurred_at": item.heartbeat_at or item.started_at or item.created_at,
            "category": "transfer",
            "category_label": "Переносы",
            "severity": "warning",
            "severity_label": "Требует внимания",
            "title": "Возможно, задача зависла",
            "actor": "Система",
            "target": str(item.pk),
            "target_url": reverse("admin_console_job_detail", args=[item.pk]),
            "detail": "Нет обновления состояния более пяти минут.",
            "acknowledgeable": True,
            "is_acknowledged": _was_acknowledged("transfer", item.pk, item.heartbeat_at or item.started_at or item.created_at),
            "event_type": "transfer",
            "event_id": str(item.pk),
        })

    failed_library_transfers = (
        LibraryTransfer.objects.filter(status=LibraryTransfer.Status.FAILED)
        .select_related("source_playlist")
        .order_by("-completed_at", "-created_at")[:150]
    )
    stale_library_transfers = (
        LibraryTransfer.objects.filter(
            Q(status=LibraryTransfer.Status.RUNNING)
            & (
                Q(heartbeat_at__lt=stale_before)
                | Q(heartbeat_at__isnull=True, created_at__lt=stale_before)
            )
            | Q(status=LibraryTransfer.Status.QUEUED, created_at__lt=stale_before)
            & (
                Q(dispatch_attempted_at__isnull=True)
                | Q(dispatch_attempted_at__lt=stale_before)
            )
            & (Q(heartbeat_at__isnull=True) | Q(heartbeat_at__lt=stale_before))
        )
        .select_related("source_playlist")
        .order_by("heartbeat_at", "dispatch_attempted_at", "created_at")[:150]
    )
    for item in failed_library_transfers:
        events.append({
            "occurred_at": item.completed_at or item.created_at,
            "category": "transfer",
            "category_label": "Переносы",
            "severity": "danger",
            "severity_label": "Ошибка",
            "title": "Перенос медиатеки завершился ошибкой",
            "actor": "Система",
            "target": item.source_playlist.title,
            "target_url": reverse("admin_console_library_transfer_detail", args=[item.pk]),
            "detail": "Откройте карточку переноса для просмотра этапов и журнала операций.",
            "acknowledgeable": True,
            "is_acknowledged": _was_acknowledged("library_transfer", item.pk, item.completed_at or item.created_at),
            "event_type": "library_transfer",
            "event_id": str(item.pk),
        })
    for item in stale_library_transfers:
        events.append({
            "occurred_at": (
                max(value for value in (
                    item.heartbeat_at, item.dispatch_attempted_at, item.created_at
                ) if value is not None)
                if item.status == LibraryTransfer.Status.QUEUED
                else item.heartbeat_at or item.created_at
            ),
            "category": "transfer",
            "category_label": "Переносы",
            "severity": "warning",
            "severity_label": "Требует внимания",
            "title": "Возможно, перенос медиатеки завис",
            "actor": "Система",
            "target": item.source_playlist.title,
            "target_url": reverse("admin_console_library_transfer_detail", args=[item.pk]),
            "detail": "Нет обновления heartbeat более пяти минут.",
            "acknowledgeable": True,
            "is_acknowledged": _was_acknowledged(
                "library_transfer",
                item.pk,
                (
                    max(value for value in (
                        item.heartbeat_at, item.dispatch_attempted_at, item.created_at
                    ) if value is not None)
                    if item.status == LibraryTransfer.Status.QUEUED
                    else item.heartbeat_at or item.created_at
                ),
            ),
            "event_type": "library_transfer",
            "event_id": str(item.pk),
        })

    severity = (request.GET.get("severity") or "").strip()
    state = (request.GET.get("state") or "").strip()
    query = (request.GET.get("q") or "").strip()[:100]
    date_from_raw = (request.GET.get("date_from") or "").strip()
    date_to_raw = (request.GET.get("date_to") or "").strip()
    date_from = _safe_parse_admin_date(date_from_raw)
    date_to = _safe_parse_admin_date(date_to_raw)
    if category in {"admin", "security", "transfer"}:
        events = [event for event in events if event["category"] == category]
    else:
        category = ""
    if severity in {"info", "warning", "danger"}:
        events = [event for event in events if event["severity"] == severity]
    else:
        severity = ""
    if state == "open":
        events = [
            event for event in events
            if event["acknowledgeable"] and not event["is_acknowledged"]
        ]
    elif state == "acknowledged":
        events = [
            event for event in events
            if event["acknowledgeable"] and event["is_acknowledged"]
        ]
    else:
        state = ""
    if query:
        needle = query.casefold()
        events = [
            event for event in events
            if needle in " ".join((
                event["title"], event["actor"], event["target"], event["detail"]
            )).casefold()
        ]
    if date_from and date_to and date_from > date_to:
        events = []
    else:
        if date_from:
            events = [
                event for event in events
                if timezone.localtime(event["occurred_at"]).date() >= date_from
            ]
        if date_to:
            events = [
                event for event in events
                if timezone.localtime(event["occurred_at"]).date() <= date_to
            ]
    events.sort(
        key=lambda event: (
            event["occurred_at"],
            event["category"],
            event.get("event_id") or event["target"],
        ),
        reverse=True,
    )
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    _record_admin_audit(request, 
        actor=request.user,
        action="events.center_viewed",
        target_type="transfer.AdminEventFeed",
        metadata={
            "result_count": len(events),
            "filters_applied": bool(category or severity or state or query or date_from or date_to),
        },
    )
    return render(request, "transfer/admin_console/events.html", {
        "page": page,
        "feed_truncated": feed_truncated,
        "query": query,
        "category": category,
        "severity": severity,
        "state": state,
        "date_from": date_from.isoformat() if date_from else "",
        "date_to": date_to.isoformat() if date_to else "",
    })


@_staff
@require_POST
def _redirect_event_center(request):
    """Return to the filtered event feed without accepting an arbitrary redirect URL."""
    filters = {}
    query = (request.POST.get("return_q") or "").strip()[:100]
    category = (request.POST.get("return_category") or "").strip()
    severity = (request.POST.get("return_severity") or "").strip()
    state = (request.POST.get("return_state") or "").strip()
    date_from = _safe_parse_admin_date((request.POST.get("return_date_from") or "")[:10])
    date_to = _safe_parse_admin_date((request.POST.get("return_date_to") or "")[:10])

    if query:
        filters["q"] = query
    if category in {"admin", "security", "transfer"}:
        filters["category"] = category
    if severity in {"info", "warning", "danger"}:
        filters["severity"] = severity
    if state in {"open", "acknowledged"}:
        filters["state"] = state
    if date_from:
        filters["date_from"] = date_from.isoformat()
    if date_to:
        filters["date_to"] = date_to.isoformat()

    if filters:
        return redirect(f"{reverse('admin_console_events')}?{urlencode(filters)}")
    return redirect("admin_console_events")


@_staff
@require_POST
def console_acknowledge_event(request):
    if not request.user.is_superuser:
        raise PermissionDenied

    event_type = (request.POST.get("event_type") or "").strip()
    raw_event_id = (request.POST.get("event_id") or "").strip()
    try:
        event_id = UUID(raw_event_id)
    except (TypeError, ValueError, AttributeError):
        messages.error(request, "Не удалось определить событие для подтверждения.")
        return _redirect_event_center(request)

    with transaction.atomic():
        if event_type == "security":
            event = get_object_or_404(
                UserSecurityEvent.objects.select_for_update(),
                pk=event_id,
            )
            if event.event_type not in {
                UserSecurityEvent.EventType.LOGIN_FAILED,
                UserSecurityEvent.EventType.LOGIN_THROTTLED,
            }:
                messages.error(request, "Это событие не требует подтверждения.")
                return _redirect_event_center(request)
            target_type = "security"
        elif event_type == "transfer":
            event = get_object_or_404(
                TransferJob.objects.select_for_update(),
                pk=event_id,
            )
            activity_at = event.heartbeat_at or event.started_at
            stale = bool(
                event.status == TransferJob.Status.RUNNING
                and activity_at
                and activity_at < timezone.now() - timedelta(minutes=5)
            )
            if event.status != TransferJob.Status.FAILED and not stale:
                messages.error(request, "Задача больше не требует подтверждения.")
                return _redirect_event_center(request)
            target_type = "transfer"
        elif event_type == "library_transfer":
            event = get_object_or_404(
                LibraryTransfer.objects.select_for_update(),
                pk=event_id,
            )
            if event.status == LibraryTransfer.Status.QUEUED:
                activity_candidates = [
                    event.created_at,
                    event.dispatch_attempted_at,
                    event.heartbeat_at,
                ]
                activity_at = max(
                    value for value in activity_candidates if value is not None
                )
            else:
                activity_at = event.heartbeat_at or event.created_at
            stale = bool(
                event.status in {
                    LibraryTransfer.Status.QUEUED,
                    LibraryTransfer.Status.RUNNING,
                }
                and activity_at < timezone.now() - timedelta(minutes=5)
            )
            if event.status != LibraryTransfer.Status.FAILED and not stale:
                messages.error(request, "Перенос медиатеки больше не требует подтверждения.")
                return _redirect_event_center(request)
            target_type = "library_transfer"
        else:
            messages.error(request, "Неизвестный тип события.")
            return _redirect_event_center(request)

        already_acknowledged = AdminAuditEvent.objects.filter(
            action="events.acknowledged",
            target_type=target_type,
            target_id=str(event.pk),
        ).exists()
        if already_acknowledged:
            messages.info(request, "Это событие уже подтверждено.")
        else:
            _record_admin_audit(request, 
                actor=request.user,
                action="events.acknowledged",
                target_type=target_type,
                target_id=str(event.pk),
                metadata={"source_event_type": event_type},
            )
            messages.success(request, "Событие отмечено как проверенное.")

    return _redirect_event_center(request)

@_staff
@require_GET
def console_privileges(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    user_model = get_user_model()
    accounts = user_model.objects.all()
    query = (request.GET.get("q") or "").strip()[:100]
    role = (request.GET.get("role") or "all").strip()
    active = (request.GET.get("active") or "all").strip()
    if query:
        accounts = accounts.filter(
            Q(username__icontains=query) | Q(email__icontains=query)
        )
    if role == "superuser":
        accounts = accounts.filter(is_superuser=True)
    elif role == "staff":
        accounts = accounts.filter(is_staff=True, is_superuser=False)
    elif role == "user":
        accounts = accounts.filter(is_staff=False, is_superuser=False)
    else:
        role = "all"
    if active == "active":
        accounts = accounts.filter(is_active=True)
    elif active == "inactive":
        accounts = accounts.filter(is_active=False)
    else:
        active = "all"
    accounts = accounts.order_by("-is_superuser", "-is_staff", "username")
    page = Paginator(accounts, 25).get_page(request.GET.get("page"))
    pagination_params = request.GET.copy()
    pagination_params.pop("page", None)
    return render(request, "transfer/admin_console/privileges.html", {
        "page": page,
        "query": query,
        "role": role,
        "active": active,
        "pagination_query": pagination_params.urlencode(),
        "role_filters": (
            ("all", "Все роли"),
            ("superuser", "Главные администраторы"),
            ("staff", "Сотрудники"),
            ("user", "Обычные пользователи"),
        ),
        "active_filters": (
            ("all", "Любой статус"),
            ("active", "Активные"),
            ("inactive", "Отключённые"),
        ),
        "active_superuser_count": user_model.objects.filter(
            is_superuser=True, is_active=True
        ).count(),
    })


def _record_privilege_rejection(request, user_model, user_id, privilege, enabled, reason):
    """Record denied privilege changes without ever persisting submitted credentials."""
    safe_privilege = privilege if privilege in {"staff", "superuser"} else "unknown"
    return _record_admin_audit(
        request,
        actor=request.user,
        action="privilege.change_rejected",
        target_type=user_model._meta.label,
        target_id=str(user_id),
        metadata={
            "reason": reason,
            "privilege": safe_privilege,
            "enabled": enabled,
        },
    )


@_staff
@require_POST
def console_update_privilege(request, user_id):
    user_model = get_user_model()
    privilege = (request.POST.get("privilege") or "").strip()
    enabled = request.POST.get("enabled") == "true"
    confirmation = (request.POST.get("confirmation") or "").strip()
    password = request.POST.get("password") or ""
    if not request.user.is_superuser:
        _record_privilege_rejection(
            request, user_model, user_id, privilege, enabled, "actor_not_superuser"
        )
        raise PermissionDenied
    if privilege not in {"staff", "superuser"}:
        _record_privilege_rejection(
            request, user_model, user_id, privilege, enabled, "invalid_privilege"
        )
        messages.error(request, "Выбран неизвестный тип привилегии.")
        return redirect("admin_console_privileges")
    if not check_password(password, request.user.password):
        _record_privilege_rejection(
            request, user_model, user_id, privilege, enabled, "password_confirmation_failed"
        )
        messages.error(request, "Не удалось подтвердить пароль суперпользователя.")
        return redirect("admin_console_privileges")
    if privilege == "superuser" and confirmation != "ПОДТВЕРЖДАЮ":
        _record_privilege_rejection(
            request, user_model, user_id, privilege, enabled, "explicit_confirmation_missing"
        )
        messages.error(request, "Для изменения прав суперпользователя введите фразу «ПОДТВЕРЖДАЮ».")
        return redirect("admin_console_privileges")
    if str(user_id) == str(request.user.pk):
        _record_privilege_rejection(
            request, user_model, user_id, privilege, enabled, "self_modification"
        )
        messages.error(request, "Нельзя изменять собственные привилегии.")
        return redirect("admin_console_privileges")

    with transaction.atomic():
        list(
            user_model.objects.select_for_update()
            .filter(is_superuser=True, is_active=True)
            .order_by("pk")
        )
        target = get_object_or_404(user_model.objects.select_for_update(), pk=user_id)
        before = {"is_staff": target.is_staff, "is_superuser": target.is_superuser}
        if privilege == "staff" and not enabled and target.is_superuser:
            _record_privilege_rejection(
                request, user_model, user_id, privilege, enabled, "superuser_requires_staff"
            )
            messages.error(request, "Сначала сними права суперпользователя. Активный суперпользователь должен иметь доступ сотрудника.")
            return redirect("admin_console_privileges")
        if privilege == "staff":
            target.is_staff = enabled
        elif enabled:
            target.is_superuser = True
            target.is_staff = True
        else:
            active_superusers = user_model.objects.filter(
                is_superuser=True, is_active=True
            ).count()
            if target.is_active and target.is_superuser and active_superusers <= 1:
                _record_privilege_rejection(
                    request, user_model, user_id, privilege, enabled, "last_active_superuser"
                )
                messages.error(request, "Нельзя снять права: в системе должен остаться хотя бы один активный суперпользователь.")
                return redirect("admin_console_privileges")
            target.is_superuser = False
        after = {"is_staff": target.is_staff, "is_superuser": target.is_superuser}
        if before == after:
            messages.info(request, "Указанные привилегии уже имеют выбранное состояние.")
            return redirect("admin_console_privileges")
        target.save(update_fields=["is_staff", "is_superuser"])
        _record_admin_audit(request, 
            actor=request.user,
            action="privilege.updated",
            target_type=user_model._meta.label,
            target_id=str(target.pk),
            metadata={
                "username": target.get_username(),
                "privilege": privilege,
                "before": before,
                "after": after,
            },
        )
    messages.success(request, f"Привилегии пользователя {target.get_username()} обновлены.")
    return redirect("admin_console_privileges")



_PERMISSION_LABELS = {
    "auth.view_user": (
        "Просмотр учётных записей",
        "Просмотр списка пользователей и карточек аккаунтов. Не позволяет изменять учётные записи.",
    ),
    "transfer.view_libraryprofile": (
        "Просмотр профилей библиотек",
        "Просмотр пользовательских библиотек и связанных профилей. Не даёт доступа к секретам OAuth.",
    ),
    "transfer.view_libraryplaylist": (
        "Просмотр плейлистов",
        "Просмотр названий, состава и метаданных плейлистов.",
    ),
    "transfer.view_transferjob": (
        "Просмотр заданий переноса",
        "Просмотр очереди переносов, их статусов и диагностических сведений.",
    ),
    "transfer.view_adminauditevent": (
        "Просмотр журнала действий",
        "Просмотр записей об административных действиях без права изменять журнал.",
    ),
}

_PERMISSION_MODEL_LABELS = {
    "user": "учётные записи",
    "group": "группы доступа",
    "permission": "разрешения",
    "libraryprofile": "профили библиотек",
    "libraryplaylist": "плейлисты",
    "librarytrack": "музыкальные композиции",
    "librarytransfer": "переносы библиотек",
    "librarytransferitem": "элементы переноса",
    "transferjob": "задания переноса",
    "adminauditevent": "записи журнала действий",
    "usersecurityevent": "события безопасности",
    "useripban": "блокировки IP-адресов",
    "usereqpreset": "пользовательские пресеты эквалайзера",
    "oauthcredential": "данные подключения сервисов",
}
_PERMISSION_ACTION_LABELS = {
    "add": "Создание",
    "change": "Изменение",
    "delete": "Удаление",
    "view": "Просмотр",
}


def _present_permission(permission):
    """Attach a Russian, human-readable description without changing its actual grant."""
    key = f"{permission.content_type.app_label}.{permission.codename}"
    known = _PERMISSION_LABELS.get(key)
    if known:
        permission.display_name, permission.display_description = known
        return permission

    action, separator, model = permission.codename.partition("_")
    action_label = _PERMISSION_ACTION_LABELS.get(action)
    model_label = _PERMISSION_MODEL_LABELS.get(model)
    if separator and action_label and model_label:
        permission.display_name = f"{action_label}: {model_label}"
        permission.display_description = (
            f"Разрешает действие «{action_label.lower()}» для объекта «{model_label}»."
        )
    else:
        permission.display_name = "Специальное разрешение"
        permission.display_description = (
            "Разрешение приложения. Перед назначением требуется отдельная проверка его назначения."
        )
    return permission


def _safe_role_permissions():
    """Only expose read-only permissions for explicitly supported admin sections."""
    return Permission.objects.filter(
        content_type__app_label__in=("auth", "transfer"),
        content_type__model__in=(
            "user", "libraryprofile", "libraryplaylist", "transferjob", "adminauditevent"
        ),
        codename__startswith="view_",
    ).select_related("content_type").order_by(
        "content_type__app_label", "content_type__model", "name"
    )


@_staff
@permission_required("auth.view_group", raise_exception=True)
@require_GET
def console_groups(request):
    from django.contrib.auth.models import Group

    groups = list(Group.objects.annotate(
        members_count=Count("user", distinct=True)
    ).prefetch_related("permissions__content_type").order_by("name"))
    for group in groups:
        group.is_safe_role = _is_safe_group(group)
        for permission in group.permissions.all():
            _present_permission(permission)
    safe_permissions = [_present_permission(item) for item in _safe_role_permissions()]
    return render(request, "transfer/admin_console/groups.html", {
        "groups": groups,
        "safe_permissions": safe_permissions,
        "can_create_groups": request.user.has_perm("auth.add_group"),
        "can_edit_groups": request.user.has_perm("auth.change_group"),
        "can_delete_groups": request.user.has_perm("auth.delete_group"),
    })


def _lock_group_name_namespace():
    """Serialize role-name checks across concurrent admin-console mutations.

    This lock coordinates the create/update endpoints in this panel. Writes made
    directly through other interfaces must enforce the same rule separately.
    """
    content_type = ContentType.objects.get_for_model(Group)
    ContentType.objects.select_for_update().get(pk=content_type.pk)


def _group_name_exists(name, *, exclude_pk=None):
    normalized_name = name.casefold()
    groups = Group.objects.only("pk", "name").iterator()
    return any(
        group.name.casefold() == normalized_name and group.pk != exclude_pk
        for group in groups
    )


@_staff
@permission_required("auth.view_group", raise_exception=True)
@permission_required("auth.add_group", raise_exception=True)
@require_POST
@transaction.atomic
def console_create_group(request):
    name = (request.POST.get("name") or "").strip()[:150]
    selected_ids = request.POST.getlist("permissions")
    if not name:
        messages.error(request, "Укажите название роли.")
        return redirect("admin_console_groups")
    _lock_group_name_namespace()
    if _group_name_exists(name):
        messages.error(request, "Роль с таким названием уже существует.")
        return redirect("admin_console_groups")
    allowed = _safe_role_permissions()
    selected = allowed.filter(pk__in=selected_ids)
    if (
        not selected_ids
        or any(not value.isdecimal() for value in selected_ids)
        or len(selected_ids) != len(set(selected_ids))
        or selected.count() != len(selected_ids)
    ):
        messages.error(request, "Выберите только разрешённые права чтения.")
        return redirect("admin_console_groups")
    group = Group.objects.create(name=name)
    group.permissions.set(selected)
    _record_admin_audit(
        request,
        actor=request.user,
        action="role.created",
        target_type=Group._meta.label,
        target_id=str(group.pk),
        metadata={
            "before": None,
            "after": {
                "name": group.name,
                "permissions": sorted(
                    f"{item.content_type.app_label}.{item.codename}"
                    for item in selected.select_related("content_type")
                ),
            },
        },
    )
    messages.success(request, f"Роль «{group.name}» создана.")
    return redirect("admin_console_groups")



def _is_safe_group(group):
    """A role is manageable only when every attached permission is allowlisted."""
    allowed_ids = _safe_role_permissions().values("pk")
    return not group.permissions.exclude(pk__in=allowed_ids).exists()


@_staff
@permission_required("auth.view_group", raise_exception=True)
@permission_required("auth.change_group", raise_exception=True)
@require_POST
@transaction.atomic
def console_update_group(request, group_id):
    group = get_object_or_404(
        Group.objects.select_for_update().prefetch_related("permissions__content_type"),
        pk=group_id,
    )
    if not _is_safe_group(group):
        raise PermissionDenied("Роль содержит права, которыми нельзя управлять через эту панель.")

    name = (request.POST.get("name") or "").strip()[:150]
    selected_ids = request.POST.getlist("permissions")
    if not name:
        messages.error(request, "Укажите название роли.")
        return redirect("admin_console_groups")
    _lock_group_name_namespace()
    if _group_name_exists(name, exclude_pk=group.pk):
        messages.error(request, "Роль с таким названием уже существует.")
        return redirect("admin_console_groups")
    if any(not value.isdecimal() for value in selected_ids) or len(selected_ids) != len(set(selected_ids)):
        messages.error(request, "Выберите только разрешённые права чтения.")
        return redirect("admin_console_groups")

    selected = _safe_role_permissions().filter(pk__in=selected_ids)
    if selected.count() != len(selected_ids):
        messages.error(request, "Выберите только разрешённые права чтения.")
        return redirect("admin_console_groups")

    before = {
        "name": group.name,
        "permissions": sorted(
            f"{item.content_type.app_label}.{item.codename}"
            for item in group.permissions.all()
        ),
    }
    after = {
        "name": name,
        "permissions": sorted(
            f"{item.content_type.app_label}.{item.codename}"
            for item in selected.select_related("content_type")
        ),
    }
    if before == after:
        messages.info(request, "Роль уже содержит выбранное название и набор прав.")
        return redirect("admin_console_groups")

    group.name = name
    group.save(update_fields=["name"])
    group.permissions.set(selected)
    _record_admin_audit(
        request,
        actor=request.user,
        action="role.updated",
        target_type=Group._meta.label,
        target_id=str(group.pk),
        metadata={"before": before, "after": after},
    )
    messages.success(request, f"Роль «{group.name}» обновлена.")
    return redirect("admin_console_groups")


@_staff
@permission_required("auth.view_group", raise_exception=True)
@permission_required("auth.delete_group", raise_exception=True)
@require_POST
@transaction.atomic
def console_delete_group(request, group_id):
    # PostgreSQL rejects SELECT FOR UPDATE on an aggregate/GROUP BY query.
    # Lock the base row first, then calculate the M2M member count separately.
    group = get_object_or_404(Group.objects.select_for_update(), pk=group_id)
    group.members_count = group.user_set.count()
    if not _is_safe_group(group):
        raise PermissionDenied("Роль содержит расширенные права. Удаление через эту панель запрещено.")
    if group.members_count:
        messages.error(
            request,
            "Нельзя удалить роль, пока она назначена пользователям. Сначала переназначьте участников.",
        )
        return redirect("admin_console_groups")

    group_name = group.name
    _record_admin_audit(
        request,
        actor=request.user,
        action="role.deleted",
        target_type=Group._meta.label,
        target_id=str(group.pk),
        metadata={
            "before": {
                "name": group_name,
                "permissions": sorted(
                    f"{item.content_type.app_label}.{item.codename}"
                    for item in group.permissions.select_related("content_type")
                ),
            },
            "after": None,
        },
    )
    group.delete()
    messages.success(request, f"Роль «{group_name}» удалена.")
    return redirect("admin_console_groups")


@_staff
@permission_required("auth.view_group", raise_exception=True)
@permission_required("auth.change_user", raise_exception=True)
@require_POST
@transaction.atomic
def console_update_user_groups(request, user_id):
    user_model = get_user_model()
    account = get_object_or_404(
        user_model.objects.select_for_update().prefetch_related("groups__permissions__content_type"),
        pk=user_id,
    )
    if account.pk == request.user.pk or account.is_superuser:
        raise PermissionDenied("Нельзя изменять собственные роли или роли суперпользователя.")
    if any(not _is_safe_group(group) for group in account.groups.all()):
        raise PermissionDenied("У пользователя есть роль с расширенными правами. Требуется отдельная проверка.")

    selected_ids = request.POST.getlist("groups")
    if any(not value.isdecimal() for value in selected_ids) or len(selected_ids) != len(set(selected_ids)):
        messages.error(request, "Выберите только разрешённые роли.")
        return redirect("admin_console_user_detail", user_id=account.pk)

    selected = list(
        Group.objects.select_for_update()
        .filter(pk__in=selected_ids)
        .prefetch_related("permissions__content_type")
        .order_by("pk")
    )
    if len(selected) != len(selected_ids) or any(not _is_safe_group(group) for group in selected):
        messages.error(request, "Нельзя назначить роль с расширенными правами.")
        return redirect("admin_console_user_detail", user_id=account.pk)

    before = sorted(
        ({"id": group.pk, "name": group.name} for group in account.groups.all()),
        key=lambda item: item["id"],
    )
    after = sorted(
        ({"id": group.pk, "name": group.name} for group in selected),
        key=lambda item: item["id"],
    )
    if before == after:
        messages.info(request, "У пользователя уже назначены выбранные роли.")
        return redirect("admin_console_user_detail", user_id=account.pk)

    account.groups.set(selected)
    _record_admin_audit(request, 
        actor=request.user,
        action="user.groups_updated",
        target_type=user_model._meta.label,
        target_id=str(account.pk),
        metadata={"before": before, "after": after},
    )
    messages.success(request, f"Группы пользователя {account.get_username()} обновлены.")
    return redirect("admin_console_user_detail", user_id=account.pk)
