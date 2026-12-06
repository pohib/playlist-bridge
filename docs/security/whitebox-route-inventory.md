# Whitebox-карта маршрутов Playlist Bridge

> **Важно:** этот документ сформирован по исходному URLconf и предназначен только для этапа Whitebox после фиксации Blackbox-карты. Не использовать его как замену внешней разведке и не считать перечисление маршрута доказательством доступности/уязвимости.

## Источник и границы

- Источник: `transfer/urls.py`, подключённый из `config/urls.py`.
- Конфигурация broken добавляет отдельные `/_lab/*` маршруты через `config/vulnerable_urls.py`.
- Путь, HTTP-метод, middleware и фактический ответ необходимо подтвердить на запущенном стенде.
- Имена обработчиков ниже приведены как ориентир для Whitebox-трассировки, а не как Blackbox-артефакты.

## Приоритет A — границы доступа и изменение состояния

| Поверхность | Маршруты из URLconf | Что проверять после Blackbox |
|---|---|---|
| Администрирование | `/control/`, `/control/users/*`, `/control/groups/*`, `/control/privileges/*`, `/control/ip-bans/*`, `/control/audit/`, `/control/events/*`, `/control/library/*`, `/control/jobs/*` | staff/superuser/permission boundaries, object-level checks, POST-only mutations, CSRF, audit trail |
| Плейлисты | `/library/playlists/create/`, `/library/playlists/merge/`, `/library/playlists/<uuid>/edit/`, `/library/playlists/<uuid>/delete/` | профиль-владелец, IDOR, mass assignment, CSRF, валидация полей |
| Треки | `/library/playlists/<uuid>/tracks/*`, `/library/tracks/<uuid>/delete/`, `/library/tracks/<uuid>/stream/` | ownership цепочки playlist→track, IDOR, типы методов, безопасная выдача файла |
| Загрузка | `/library/upload/local/`, `/library/upload/soundcloud/` | auth, размер, расширение, MIME, magic bytes, storage, downstream consumers |
| Переносы | `/library/transfer/`, `/library/playlists/<uuid>/transfer/`, `/transfers/<uuid>/*` | ownership, state transitions, повторные операции, внешние побочные эффекты, race conditions |
| Импорт | `/library/import/{vk,spotify,soundcloud,yandex-music}/*` | авторизация провайдера, ownership, лимиты, валидация URL/ID, SSRF boundary |
| API | `/api/v1/transfers/*`, `/api/v1/library/tracks/*`, `/api/v1/player/eq-presets/*` | session binding, object ownership, serialization, methods, cache headers |
| Профиль / подключения | `/profile/`, `/connections/`, `/spotify/*`, `/soundcloud/*`, `/yandex-music/*` | session rotation, OAuth state/PKCE, credential binding, CSRF, account separation |

## Приоритет B — чтение, редиректы и раскрытие информации

| Поверхность | Маршруты из URLconf | Что проверять |
|---|---|---|
| Библиотека | `/library/`, `/library/<uuid>/`, `/library/cover/` | приватность, cache isolation, прокси внешних ресурсов |
| Источники | `/library/playlists/<uuid>/source/`, `/library/tracks/<uuid>/source/` | ownership и provider URL allowlist |
| Рецензирование переноса | `/transfers/<uuid>/review/`, `/status/`, `/items/*` | владение переносом и вложенными объектами, чувствительные поля |
| Отчёты | `/report.csv`, API report | доступ по владельцу, CSV injection, cache headers |
| Диагностика | `/healthz/`, `/api/v1/status/`, `/api/docs/`, `/api/v1/openapi.json` | отсутствие секретов/stack trace, разумная публичность |
| Аутентификация | `/accounts/register/`, `/accounts/login/`, `/accounts/logout/`, `/accounts/password_change/` | throttling, enumeration, session fixation, CSRF |

## Критические цепочки Whitebox

1. Для каждого state-changing endpoint проследить URL → декораторы/middleware → view → service → model mutation.
2. Для каждого object ID установить, где именно ограничивается queryset текущим `LibraryProfile` или правами staff.
3. Для файлов проследить upload → validation → storage → retrieval/streaming → downstream parser.
4. Для внешних URL проследить источник значения → парсер → allowlist → redirect/request; отдельно различать redirect и server-side fetch.
5. Для OAuth проследить state/nonce/PKCE, callback, session fingerprint, rotation, credential encryption and deletion.
6. Для админки построить матрицу `is_staff`, `is_superuser` и конкретных Django permissions; не считать UI-скрытие проверкой доступа.

## Текущие наблюдения по исходному коду — не результаты Blackbox

- `library_playlist_management_views` ограничивает изменение плейлистов через `profile=_profile(request)`.
- `library_track_management_views` дополнительно связывает track с принадлежащим профилю playlist.
- `library_transfer_review_queries` ограничивает перенос по профилю, а item — по выбранному transfer.
- `library_source_links.safe_provider_source_url` проверяет HTTPS, hostname из provider allowlist, порт и userinfo перед внешним redirect.
- Локальное воспроизведение должно оцениваться отдельно от загрузки: потоковая выдача байтов не означает исполнение файла.
- Эти наблюдения требуют подтверждения тестами и на реальном запущенном стенде; они не заменяют фактический Blackbox-результат.

## Рабочий журнал Whitebox

| Hypothesis ID | Blackbox evidence | URL/view/service | Проверка владения/валидации | Результат | Следующий тест |
|---|---|---|---|---|---|
| H-001 | [E-XX] | [ ] | [ ] | [ ] | [ ] |
