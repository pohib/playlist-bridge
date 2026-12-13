# LAB-03 — Отсутствие CSRF-защиты изменяющего endpoint (CWE-352)

**Контрольный маршрут (ориентир для Whitebox после discovery):** `POST /_lab/csrf/change-state/`. В Blackbox сначала обнаружить изменяющую операцию через интерфейс и HTTP history; не использовать этот путь как начальную точку разведки.
**Порядок:** Blackbox → Whitebox → remediation → retest

## 1. Цель

Проверить, можно ли изменить состояние сессии аутентифицированного пользователя запросом без CSRF-токена, а затем отдельно установить, возможна ли отправка такого запроса с другого сайта с учётом браузерных cookie-политик. Эти две проверки нельзя смешивать.

## 2. Подготовка

**Общая подготовка Kali, запуск уязвимого overlay, synthetic accounts и cookie sessions:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md). Выполните разделы 1–4 перед аутентифицированными проверками; для анонимных LAB cookie jar не требуется.


Локальный vulnerable overlay, два отдельных профиля браузера или чистые сессии, тестовый пользователь. Не используйте реальные пользовательские действия или финансовые операции. Убедитесь, что приложение доступно только на loopback.

## 3. Blackbox — разведка изменяющих операций из Kali

### 3.1 Обнаружение workflow

    curl -sS -i  "http://127.0.0.1:8001/"

Откройте приложение в обычном браузере Kali и просмотрите DevTools → Network; Burp Proxy — необязательная альтернатива. Пройдите регистрацию/вход и доступные пользовательские операции. Найдите реальные POST/PUT/PATCH/DELETE/fetch запросы, которые меняют состояние; не начинайте с заранее известного lab URL. Для CLI-инвентаризации начните с видимых ссылок/форм, API-документации и ограниченного content discovery по корню приложения:

```bash
export LAB_BASE='http://127.0.0.1:8001'
curl -sS -i "$LAB_BASE/"
curl -sS "$LAB_BASE/" | grep -Eo '(href|action)="[^"]+"' | sort -u
curl -sS -i "$LAB_BASE/api/docs/"
curl -sS -i "$LAB_BASE/api/v1/openapi.json"
test -r /usr/share/seclists/Discovery/Web-Content/common.txt
ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt -u "$LAB_BASE/FUZZ" -mc all -fc 404 -rate 5 -t 5
```

ffuf здесь только формирует список кандидатов на локальном стенде; каждый путь и HTTP-метод подтверждайте отдельным curl -i после наблюдения в интерфейсе. Не считайте GET-кандидат изменяющей операцией. Для каждого фактического запроса сохраните URL, метод, Content-Type и имена полей, не сохраняя cookie/token values.

### 3.2 Сбор baseline

1. Для каждой операции записать URL, метод, Content-Type, имена полей, наличие и атрибуты cookie (без значений), CSRF header/form field, статус и ожидаемое изменение.
2. Выбрать обратимую операцию над синтетическим значением в собственной тестовой сессии.
3. Зафиксировать исходный валидный запрос из DevTools Network и подтвердить, что с CSRF он меняет только тестовое значение.
4. Проверить, как сервер ведёт себя при отсутствии токена в штатном запросе. Удалять только CSRF header/form field, остальные параметры и сессию не менять.
5. Сравнить HTTP response и фактическое состояние до/после. Один same-origin fetch без токена сам по себе не доказывает CSRF, если браузер/endpoint имеет дополнительные механизмы защиты.

### 3.3 Подтверждение

Если уязвимый обработчик обнаружен в ходе HTTP discovery или ограниченного локального content discovery, повторить контрольный POST без CSRF и сохранить ответ. Положительное доказательство — сервер принимает изменяющий запрос без токена и состояние синтетического объекта действительно меняется. Затем отдельно проверить cross-site достижимость в локальной тестовой origin-среде и cookie SameSite/Secure.

## 4. Blackbox-гипотеза и ограничения

Гипотеза: сервер не требует CSRF-токен для state-changing POST. Положительный same-origin тест подтверждает отсутствие токенной проверки, но не доказывает, что браузер стороннего сайта отправит cookie. SameSite=Lax/Strict, Origin/Referer validation и другие браузерные ограничения могут влиять на эксплуатируемость.

## 5. Whitebox — первопричина

1. Проверьте фактический `MIDDLEWARE` и наличие `django.middleware.csrf.CsrfViewMiddleware`. Выполните в PowerShell из корня репозитория:

```powershell
rg -n "CsrfViewMiddleware|csrf_exempt|insecure_csrf_state_change|lab_csrf_value" config transfer
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('CSRF_MIDDLEWARE=', 'django.middleware.csrf.CsrfViewMiddleware' in settings.MIDDLEWARE); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"
```

rg -n показывает места подключения/отключения middleware, декораторы исключения, обработчик и session marker; Django shell печатает только безопасные эффективные настройки.
2. Проследите URL до `insecure_csrf_state_change`.
3. Убедитесь, что view действительно меняет сессионное состояние.
4. Проверьте декораторы `csrf_exempt`, ручную проверку Origin/Referer и CSRF cookie settings.
5. Сопоставьте Blackbox-запрос с конкретным view и настройками. Не считайте отсутствие middleware достаточным доказательством для всех маршрутов, если есть отдельные проверки.

## 6. Повторяемый тест

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabCsrfTests
```

Зафиксируйте фактический вывод. В тесте должны быть две ветки: vulnerable POST без токена проходит; контрольная конфигурация с middleware отклоняет запрос без токена и принимает с корректным токеном.

## 7. Оценка риска

- **CWE-352:** Cross-Site Request Forgery.
- Подтверждённое: endpoint изменяет тестовое состояние без CSRF-токена.
- Дополнительно необходимое для межсайтовой эксплуатации: браузер жертвы отправляет аутентификационную cookie и запрос проходит проверки origin.
- Влияние: изменение состояния с полномочиями пользователя в пределах доступных endpoint.
- Не заявляйте cross-site exploit, если проверен только same-origin запрос.

## 8. Рекомендации по устранению уязвимости и ретест

Включить CSRF middleware, убрать необоснованный `csrf_exempt`, использовать `{% csrf_token %}` и `X-CSRFToken` для AJAX, сохранять безопасные cookie attributes и origin validation. Повторить запрос без токена — ожидается 403; с корректным токеном — успешный результат. Повторить cross-site browser test и записать фактическое поведение cookie.

## 9. Материалы для отчётной документации

Сохранить карту state-changing endpoints, HTTP request/response до и после исправления, cookie attributes без значений, браузер/версию, вывод тестов и diff.

> На Blackbox-этапе исследованы [маршруты]. Запрос [метод/URL] без CSRF-токена вернул [фактический результат]. Отдельная браузерная проверка показала [передача/непередача cookie]. Whitebox-анализ выявил [настройку/view]. После исправления запрос без токена получил [статус], легитимный запрос с токеном — [статус].

## полный паспорт тест-кейса

| Поле | Заполняемые сведения |
|---|---|
| ID / название | LAB-03 — Отключение CSRF-защиты |
| Объект / версия | Playlist Bridge, broken, commit [SHA], локальный Compose |
| Методика | Blackbox-разведка → проверка гипотезы → Whitebox → исправление → retest |
| Точка входа | POST /_lab/csrf/change-state/; параметр value |
| CWE / CVE | CWE-352 / CVE отсутствует |
| OWASP WSTG | WSTG v4.2: WSTG-SESS-05 — Cross-Site Request Forgery. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | Не оценивалось для демонстрационного session marker: фактический бизнес-ущерб зависит от конкретного state-changing действия; для реального endpoint рассчитать CVSS 3.1/4.0 отдельно |
| Актив / CIA | [сессионное состояние; фактическое влияние на целостность] |
| Предусловия / роль | [аутентификация, наличие сессии, browser/cookie attributes, привилегии] |
| Инструменты и версии | [браузер DevTools, curl; Burp — необязательный инструмент, браузер и версии] |
| Разведка | [state-changing routes, baseline, токены, cookie attributes] |
| Гипотеза | [сервер принимает state-changing запрос без токена] |
| Шаги | [точные same-origin и cross-origin шаги отдельно] |
| Контрольный сценарий | [POST с корректным токеном и ожидаемое изменение] |
| Ожидаемый результат | [ответ vulnerable endpoint без токена; отдельно браузерная достижимость] |
| Фактический результат | [HTTP status, изменённое состояние, факт отправки cookie] |
| Доказательства | [request/response, browser trace, cookie attributes без значений, timestamp, SHA-256] |
| Статус | [token check bypass подтверждён? cross-site exploit подтверждён отдельно?] |
| Whitebox-причина | [MIDDLEWARE, csrf_exempt, view, ручные проверки] |
| Влияние CIA | C: не подтверждено; I: изменяется только тестовое значение сессии; A: не подтверждено. Для бизнес-операции оценить отдельно |
| Границы | [same-origin acceptance не равна подтверждённой CSRF-эксплуатации] |
| Риск | [вероятность, влияние, используемая шкала и обоснование] |
| Исправление | Включить CsrfViewMiddleware, убрать необоснованный csrf_exempt, корректно передавать токен |
| Retest | [без токена 403; с токеном успешный ответ; cross-site проверка] |
| Регрессия | [штатные формы/AJAX работают] |
| Итог | [фактический вывод в пределах доказанного] |

**Шаблон описания результата:** «В LAB-03 проверено изменение состояния POST-запросом без CSRF-токена. Blackbox-результат: [факты]. Отдельная браузерная проверка установила [отправку/неотправку cookie]. Whitebox выявил [первопричина]. CWE-352. После исправления запрос без токена вернул [статус], запрос с корректным токеном — [статус]».

**Приложения:** E-01 карта state-changing маршрутов; E-02 обезличенные HTTP exchanges; E-03 browser trace и cookie attributes; E-04 diff/commit; E-05 тесты и retest. Указать дату, SHA-256 и назначение каждого артефакта.

## Приложение A. Разбор команд CSRF-проверки

curl -sS -i выводит status, headers и body. Затем войдите тестовым пользователем через браузер, выполните штатное изменяющее действие и найдите POST в DevTools → Network (Burp HTTP history — необязательная альтернатива); не угадывайте маршрут до его обнаружения. Через curl из Приложения A сравните штатный запрос с запросом без CSRF token; Burp Repeater — необязательная альтернатива, меняя только один фактор. Ответ 200 доказывает принятие запроса сервером, но не автоматически доказывает cross-site отправку cookie браузером. Для этого отдельно оцени SameSite/Secure и поведение отдельного локального профиля. Ретест включает запрос без токена и штатный запрос с токеном.


### A.1 Команда воспроизведения HTTP-контракта

    curl -sS -i -b reader.cookies -X POST --data-urlencode 'value=LAB-CSRF-MANUAL-MARKER' http://127.0.0.1:8001/_lab/csrf/change-state/

-b передаёт cookie jar тестовой сессии; -X POST задаёт метод; --data-urlencode кодирует поле формы; -i выводит headers и body; -sS убирает progress, сохраняя ошибки. Этот запрос намеренно не содержит CSRF token. HTTP 200 и тот же marker в JSON доказывают принятие изменяющего POST. Это не доказывает автоматически, что браузер отправит cookie в cross-site контексте: отдельно проверьте SameSite/Secure и браузерный сценарий в отдельном локальном профиле. Ретест включает такой же запрос без токена и штатный запрос с токеном.


### A.2 Полная CLI-проверка после обнаружения изменяющей операции

Сначала получите cookie jar reader.cookies по инструкции KALI-QUICKSTART.md, раздел 4. Затем выполните запрос без CSRF token:

```bash
export LAB_BASE='http://127.0.0.1:8001'
curl -sS -i "$LAB_BASE/"
curl -sS -i -b reader.cookies -X POST --data-urlencode 'value=LAB-CSRF-CLI-PROOF' "$LAB_BASE/_lab/csrf/change-state/"
```

Первая команда проверяет доступность стенда. Во второй -b отправляет cookie jar тестовой учётной записи, -X POST задаёт изменяющий метод, --data-urlencode кодирует значение формы. CSRF token и заголовок X-CSRFToken намеренно отсутствуют. На уязвимом overlay ожидается HTTP 200 и JSON с changed: true и переданным маркером. Это доказывает принятие same-origin HTTP-запроса без CSRF-токена и изменение только session marker. Это не доказывает, что браузер отправит cookie в cross-site сценарии.

Для контрольной проверки после исправления запустите Django test suite из PowerShell на Windows-хосте:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabCsrfTests
```

Тестовый класс проверяет два состояния middleware: при уязвимой конфигурации POST без токена проходит и меняет session marker; при восстановленном CsrfViewMiddleware запрос без токена получает 403, а запрос с корректным токеном проходит. Для браузерной CSRF-проверки отдельно используйте два локальных origin и DevTools Network: зафиксируйте атрибуты SameSite, Secure и фактическую отправку cookie. Не выдавайте результат curl за доказательство cross-site эксплуатации.

Команда для Whitebox-инвентаризации выполняется на хосте в корне репозитория:

```powershell
rg -n "CsrfViewMiddleware|csrf_exempt|insecure_csrf_state_change|lab_csrf_value" config transfer
```

Для поведенческого retest на исправленном test-only маршруте повторите тот же state-changing запрос без токена и с корректным CSRF cookie/header. Введите только относительный путь, который был обнаружен в реальном workflow; не используйте лабораторный URL, если он удалён из protected URLconf:

```bash
read -r -p 'Patched state-changing path (relative, starts with /): ' PATCHED_PATH
case "$PATCHED_PATH" in /*) ;; *) printf 'Отказ: нужен относительный путь\\n' >&2; exit 1 ;; esac
case "$PATCHED_PATH" in //*|*://*) printf 'Отказ: только локальный origin\\n' >&2; exit 1 ;; esac
curl -sS -i -b reader.cookies -X POST --data-urlencode 'value=LAB-CSRF-RETEST-NO-TOKEN' "http://127.0.0.1:8001$PATCHED_PATH"
read -r -p 'Path of the form/page that issues the CSRF cookie (relative): ' FORM_PATH
case "$FORM_PATH" in /*) ;; *) printf 'Отказ: нужен относительный путь\\n' >&2; exit 1 ;; esac
case "$FORM_PATH" in //*|*://*) printf 'Отказ: только локальный origin\\n' >&2; exit 1 ;; esac
curl -sS -b reader.cookies -c reader.cookies "http://127.0.0.1:8001$FORM_PATH" >/dev/null
CSRF_TOKEN="$(awk '$6=="csrftoken" {print $7}' reader.cookies)"
test -n "$CSRF_TOKEN" || { printf 'CSRF cookie не получена; проверьте фактический GET формы\\n' >&2; exit 1; }
curl -sS -i -b reader.cookies -H "X-CSRFToken: $CSRF_TOKEN" -X POST --data-urlencode 'value=LAB-CSRF-RETEST-WITH-TOKEN' "http://127.0.0.1:8001$PATCHED_PATH"
```

На исправленном обработчике запрос без токена должен получить отказ (обычно HTTP 403), а запрос с корректным токеном — штатный успешный ответ. Если endpoint требует JSON или другие поля, используйте точное тело/Content-Type из исходного запроса DevTools, меняя только CSRF token.

Она показывает места подключения/отключения middleware, декораторы исключения, уязвимый обработчик и session marker. Сопоставьте код с эффективным settings.MIDDLEWARE, не публикуя значения cookies или CSRF tokens. Уязвимый маршрут зарегистрирован только в config/vulnerable_urls.py; в обычном URLconf его отсутствие ожидаемо, поэтому не используйте 404 на штатном deployment как единственное доказательство исправления.


## Приложение B. Полная CLI-последовательность обнаружения и проверки CSRF

```bash
export LAB_HOST='127.0.0.1'
export LAB_BASE="http://$LAB_HOST:8001"
nmap -n -Pn -sT -sV -p 8001 "$LAB_HOST"
whatweb -a 1 "$LAB_BASE/"
curl -sS "$LAB_BASE/" -o lab03-index.html
grep -Ein '<form|method=.post|csrfmiddlewaretoken|action=' lab03-index.html
curl -sS -i -b reader.cookies -c reader.cookies -X POST \
  --data-urlencode 'value=LAB-CSRF-CLI-MARKER' \
  "$LAB_BASE/_lab/csrf/change-state/"
```

Nmap/WhatWeb определяют доступность и технологии сервиса. `curl` сохраняет HTML; `grep` показывает найденные формы, методы, action и возможное CSRF-поле. Динамические формы дополнительно проверьте в DevTools → Network после штатного действия. Последний запрос повторяет изменяющий POST с cookie jar reader без CSRF-токена: `-b` отправляет сессию, `-c` сохраняет обновлённые cookies, `-X POST` задаёт метод, `--data-urlencode` кодирует значение.

Для уязвимого fixture ожидаются HTTP 200 и JSON с `"changed": true` и тем же marker. Это доказывает отсутствие серверной проверки токена на данном endpoint, но не автоматически доказывает межсайтовую отправку cookie браузером. Для вывода о CSRF отдельно оцените SameSite/Secure и воспроизведите cross-origin сценарий в двух локальных origin. Контроль: запрос без cookie должен перенаправляться на login; после исправления POST без токена должен отклоняться, штатная форма с токеном — работать.
