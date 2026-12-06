# LAB-07 — Requests CVE-2023-32681: обработка Proxy-Authorization (CWE-200)

**Точка входа:** `POST /_lab/cve/requests-redirect/`  
**Ограничение:** offline probe; сетевой запрос не отправляется

## 1. Цель

Проверить поведение конкретной версии Requests при rebuild proxy headers для HTTPS redirect и определить, применим ли сценарий к реальному HTTP flow приложения. Наличие старой зависимости само по себе не доказывает эксплуатационную уязвимость Playlist Bridge.

## 2. Подготовка

Использовать только локальный vulnerable overlay и фиктивные proxy credentials. Не настраивать внешний proxy, не отправлять запрос к реальному redirect destination. Зафиксировать commit SHA и образ.

## 3. Blackbox — разведка

1. Изучить доступные HTTP-интеграции приложения через интерфейс и Network.
2. Определить, существуют ли функции, инициирующие исходящие HTTP-запросы, обрабатывающие redirect или принимающие URL от пользователя.
3. Зафиксировать входные параметры, доменные ограничения и поведение redirect в пределах тестового стенда.
4. Открыть лабораторный endpoint `/_lab/cve/requests-redirect/` и отправить POST без пользовательских credentials.
5. Сохранить JSON response. Проверить фактические поля версии, dummy redirect destination, `proxy_authorization_forwarded` и `captured_header`.
6. Положительный offline результат — фиктивный заголовок сформирован при подготовке redirect request. Это не доказательство передачи заголовка по сети.

## 4. Whitebox — анализ достижимости

1. Проверить фактическую версию Requests и обычные production constraints.
2. Проследить `insecure_requests_redirect_probe` и helper `_requests_https_redirect_probe`.
3. Установить, что helper вызывает `Session.rebuild_proxies()`, но не выполняет сетевой запрос.
4. Провести поиск по приложению на `requests.Session`, `allow_redirects`, `proxies`, `rebuild_proxies` и пользовательски контролируемые URL.
5. Установить, существует ли реальный call path от внешнего ввода до уязвимого redirect handling. Если нет, классифицировать результат только как dependency-level demonstration.
6. Сверить affected/fixed versions с официальным Requests GHSA-j8r2-6x86-q33q / CVE-2023-32681.

## 5. Оценка риска

- **CWE-200:** Exposure of Sensitive Information to an Unauthorized Actor.
- **CVE-2023-32681:** указывать только при подтверждённой версии и соответствии сценарию advisory.
- Подтверждено offline: формирование заголовка с фиктивными credentials.
- Не подтверждено: сетевой эксфильтрационный запрос, утечка настоящих credentials, достижимость сценария из бизнес-функции.
- Для полноценного вывода об уязвимости приложения требуется доказать реальный контролируемый redirect path.

## 6. Исправление и ретест

Обновить Requests до исправленной поддерживаемой версии согласно advisory; не помещать credentials в proxy URL userinfo, если доступна безопасная конфигурация; ограничить redirect destinations и схемы. Повторить offline probe на исправленной версии и протестировать штатные HTTP-интеграции. Не выполнять внешнюю передачу заголовков.

## 7. Материалы для ВКР

Сохранить фактическую версию, offline request/response, dummy header, результаты поиска call paths, advisory, diff dependency constraints и вывод ретеста.

> В Blackbox был исследован [реальный HTTP flow/лабораторный endpoint]. Whitebox-анализ установил [фактический call path]. Offline probe показал [результат], при этом сетевой запрос не выполнялся. Применимость CVE к бизнес-функции оценена как [подтверждена/не подтверждена].
