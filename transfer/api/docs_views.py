"""Public API documentation, OpenAPI schema and API fallback views."""
from django.http import HttpResponseNotFound, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .common import api_error


@never_cache
@require_GET
def api_openapi(request):
    schema = {
        "openapi": "3.1.0",
        "info": {"title": "Playlist Bridge API", "version": "1.1.0"},
        "servers": [{"url": "/api/v1"}],
        "paths": {
            "/status/": {"get": {"summary": "Состояние подключений", "responses": {"200": {"description": "Connection state"}}}},
            "/transfers/": {"post": {
                "summary": "Запустить перенос",
                "description": "Требует браузерную сессию, подключённый Spotify и CSRF-токен; источник VK должен быть публичным.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["source_url"], "properties": {
                        "source_url": {"type": "string", "format": "uri"},
                        "target_playlist": {"type": "string"},
                    },
                }}}},
                "responses": {
                    "202": {"description": "Задача поставлена в очередь или уже выполняется"},
                    "400": {"description": "Ошибка запроса"},
                    "401": {"description": "Spotify не подключён для текущей сессии"},
                    "415": {"description": "Требуется Content-Type application/json"},
                    "503": {"description": "Сервис временно недоступен или не настроено шифрование credentials"},
                },
            }},
            "/transfers/{job_id}/": {"get": {"summary": "Получить прогресс задачи", "parameters": [{"name": "job_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}], "responses": {"200": {"description": "Состояние задачи"}}}},
            "/transfers/{job_id}/report/": {"get": {"summary": "Получить отчёт", "parameters": [{"name": "job_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}], "responses": {"200": {"description": "Отчёт в JSON"}}}},
            "/library/tracks/search/": {"post": {
                "summary": "Поиск композиций во внешних каталогах",
                "description": "Требует аутентифицированную браузерную сессию. Принимает title, optional artist и providers из auto/deezer/itunes/youtube_music.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["title"], "properties": {
                        "title": {"type": "string", "maxLength": 180},
                        "artist": {"type": "string", "maxLength": 180},
                        "providers": {"type": "array", "items": {"type": "string", "enum": ["auto", "deezer", "itunes", "youtube_music"]}},
                    },
                }}}},
                "responses": {"200": {"description": "Результаты и статусы поиска"}, "400": {"description": "Некорректный запрос"}},
            }},
            "/library/tracks/{track_id}/vk-stream/": {"post": {
                "summary": "Получить same-origin URL потока VK",
                "description": "Требует аутентифицированную сессию и владение треком. Поддерживаемые форматы: mp3, hls_ts.",
                "parameters": [{"name": "track_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
                "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"format": {"type": "string", "enum": ["mp3", "hls_ts"], "default": "mp3"}}}}}},
                "responses": {"200": {"description": "Same-origin URL и формат потока"}, "400": {"description": "Неверный провайдер, формат или JSON"}, "404": {"description": "Трек не найден в библиотеке пользователя"}, "422": {"description": "VK не предоставил поток"}, "502": {"description": "Ошибка соединения с CDN VK"}},
            }},
            "/library/tracks/{track_id}/yandex-stream/": {"post": {
                "summary": "Получить same-origin URL потока Яндекс Музыки",
                "description": "Требует аутентифицированную сессию и владение треком Яндекс Музыки.",
                "parameters": [{"name": "track_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
                "responses": {"200": {"description": "Same-origin URL потока"}, "400": {"description": "Трек относится к другому провайдеру"}, "404": {"description": "Трек не найден"}, "422": {"description": "Не удалось получить аудиопоток"}},
            }},
            "/player/eq-presets/": {"get": {
                "summary": "Получить пресеты эквалайзера текущего пользователя",
                "description": "Требует аутентифицированную сессию. Возвращает только принадлежащие пользователю пресеты.",
                "responses": {"200": {"description": "Список пресетов"}},
            }},
            "/player/eq-presets/create/": {"post": {
                "summary": "Создать пресет эквалайзера",
                "description": "Требует аутентифицированную сессию. Лимит 20 пресетов на пользователя; gains, frequencies и qs содержат по пять значений.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["name", "gains", "frequencies", "qs"], "properties": {
                        "name": {"type": "string", "minLength": 1, "maxLength": 40},
                        "gains": {"type": "array", "minItems": 5, "maxItems": 5, "items": {"type": "number", "minimum": -12, "maximum": 12}},
                        "frequencies": {"type": "array", "minItems": 5, "maxItems": 5, "items": {"type": "number", "minimum": 20, "maximum": 20000}},
                        "qs": {"type": "array", "minItems": 5, "maxItems": 5, "items": {"type": "number", "minimum": 0.3, "maximum": 8}},
                    },
                }}}},
                "responses": {"201": {"description": "Созданный пресет"}, "400": {"description": "Некорректные значения или достигнут лимит"}, "409": {"description": "Пресет с таким именем уже существует"}},
            }},
            "/player/eq-presets/{preset_id}/": {"delete": {
                "summary": "Удалить пресет эквалайзера текущего пользователя",
                "description": "Удаление разрешено только владельцу пресета.",
                "parameters": [{"name": "preset_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
                "responses": {"200": {"description": "Пресет удалён"}, "404": {"description": "Пресет не найден у текущего пользователя"}},
            }},
        },
    }
    return JsonResponse(schema)


@never_cache
@require_GET
def api_docs(request):
    """Render the safe, user-facing API guide."""
    return render(request, "transfer/api_docs.html")


def api_not_found(request, exception=None):
    """Keep unknown API routes on the JSON error contract."""
    if request.path == "/api/v1" or request.path.startswith("/api/v1/"):
        return api_error("API endpoint not found.", 404)
    return HttpResponseNotFound("Not found")
