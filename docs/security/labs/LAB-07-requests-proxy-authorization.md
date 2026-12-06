# LAB-07 — Requests CVE-2023-32681: обработка Proxy-Authorization (CWE-200)

**Контрольный маршрут (ориентир для Whitebox после discovery):** `POST /_lab/cve/requests-redirect/`. В Blackbox сначала выявить исходящие HTTP-интеграции и redirect workflow; путь не является начальной точкой разведки.
**Ограничение:** offline probe; сетевой запрос не отправляется

## 1. Цель

Проверить поведение конкретной версии Requests при rebuild proxy headers для HTTPS redirect и определить, применим ли сценарий к реальному HTTP flow приложения. Наличие старой зависимости само по себе не доказывает эксплуатационную уязвимость Playlist Bridge.

## 2. Подготовка

Использовать только локальный vulnerable overlay и фиктивные proxy credentials. Не настраивать внешний proxy, не отправлять запрос к реальному redirect destination. Зафиксировать commit SHA и образ.

## 3. Blackbox — разведка исходящих HTTP-интеграций из Kali

### 3.1 Карта интеграций

    export BASE=http://127.0.0.1:8001
    mkdir -p evidence/lab07
    bash scripts/security/kali_recon.sh "$BASE" evidence/lab07/recon
    whatweb -a 1 "$BASE/" | tee evidence/lab07/whatweb.txt

Через браузер Kali и Burp Proxy изучить доступные интеграции, импорт/поиск по внешним каталогам, авторизацию провайдеров и операции, которые могут инициировать исходящий HTTP-запрос. Зафиксировать обнаруженные параметры URL/host, redirect workflow, HTTP status и сообщения об ошибках. Не отправлять реальные credentials.

### 3.2 Поиск тестового сценария

1. В HTTP history найти функции, принимающие URL или инициирующие запрос к внешнему ресурсу.
2. Проверить HTML/JS/OpenAPI и ZAP Spider в пределах BASE.
3. После пассивного обхода выполнить ограниченный ffuf discovery на loopback; каждый кандидат подтвердить вручную.
4. Сохранить штатный запрос и response. Отдельно записать, является ли сетевой запрос реальным или лабораторный сценарий моделирует только подготовку redirect request.
5. Не направлять тесты на внешние адреса, реальные прокси или пользовательские credentials.

### 3.3 Безопасное подтверждение

Для LAB-07 использовать только изолированный offline probe с фиктивными proxy credentials и redirect destination в домене .invalid. Положительный результат — marker Proxy-Authorization появляется в подготовленном redirect request внутри локального процесса. DAST сохраняет отдельную запись `component_probes` (`verification=offline-component`), включая версию Requests, фиксированный `.invalid` destination и явные признаки отсутствия сетевого запроса/получения заголовка destination. Это подтверждает поведение библиотеки в заданной модели, но не доказывает фактическую передачу заголовка по сети. Конвертер SARIF валидирует запись, однако никогда не преобразует её в live-HTTP finding. Зафиксировать версию Requests и sanitized response.

Условия применимости CVE должны проверяться отдельно: Requests от 2.3.0 включительно до 2.31.0 (2.31.0 исправляет дефект); запрос действительно использует proxy; proxy credentials заданы в userinfo прокси-URL (`scheme://user:password@proxy:port`); redirect ведёт на HTTPS origin. По advisory, HTTP→HTTPS и HTTPS→HTTPS — затронутые переходы; HTTP→HTTP и HTTPS→HTTP — нет. Без proxy или без credentials в userinfo этот конкретный сценарий не подтверждён. Источники: [GitHub Security Advisory GHSA-j8r2-6x86-q33q](https://github.com/advisories/GHSA-j8r2-6x86-q33q), [NVD CVE-2023-32681](https://nvd.nist.gov/vuln/detail/CVE-2023-32681).

**Результат по Playlist Bridge:** уязвимая версия Requests присутствует только в vulnerable overlay. Offline probe подтверждает компонентное поведение Requests, но сам по себе не доказывает, что обычный пользовательский workflow приложения использует proxy с credentials из URL userinfo и следует по контролируемому HTTPS redirect. Пока такой call path не подтверждён, вывод об эксплуатации бизнес-функции приложения остаётся неподтверждённым.

## 4. Whitebox — анализ достижимости

1. Проверить фактическую версию Requests и обычные production constraints.
2. Проследить `insecure_requests_redirect_probe` и helper `_requests_https_redirect_probe`.
3. Установить, что helper вызывает `Session.resolve_redirects()` в режиме `yield_requests=True`; внутри redirect pipeline вызывается `Session.rebuild_proxies()`, но `Session.send()` не вызывается.
4. Провести поиск по приложению на `requests.Session`, `allow_redirects`, `proxies`, `rebuild_proxies` и пользовательски контролируемые URL.
5. Установить, существует ли реальный call path от внешнего ввода до уязвимого redirect handling. Если нет, классифицировать результат только как dependency-level demonstration.
6. Сверить affected/fixed versions с официальным Requests GHSA-j8r2-6x86-q33q / CVE-2023-32681.

## 5. Оценка риска

- **CWE-200:** Exposure of Sensitive Information to an Unauthorized Actor.
- **CVE-2023-32681:** affected Requests `>=2.3.0,<2.31.0`; patched начиная с `2.31.0`. Официальный advisory: [GHSA-j8r2-6x86-q33q](https://github.com/psf/requests/security/advisories/GHSA-j8r2-6x86-q33q).
- Подтверждено offline: формирование заголовка с фиктивными credentials в подготовленном HTTPS redirect request.
- Не подтверждено: сетевой эксфильтрационный запрос, утечка настоящих credentials, достижимость сценария из бизнес-функции.
- Для полноценного вывода об уязвимости приложения требуется доказать реальный контролируемый redirect path.

## 6. Рекомендации по устранению уязвимости и ретест

Обновить Requests как минимум до `2.31.0` (версия, исправляющая CVE-2023-32681), предпочтительно — до актуального поддерживаемого релиза, закреплённого в lock-файле и регулярно проверяемого SCA. Не помещать proxy credentials в URL userinfo, если доступна безопасная конфигурация; не передавать `Proxy-Authorization` origin-серверу, ограничить redirect destinations и схемы, а также не пересылать credentials при смене доверенной зоны. Повторить offline probe на исправленной версии и проверить штатные HTTP-интеграции. Не выполнять внешнюю передачу заголовков.

## 7. Материалы для отчётной документации

Сохранить фактическую версию, offline request/response, dummy header, результаты поиска call paths, advisory, diff dependency constraints и вывод ретеста.

> В Blackbox был исследован [реальный HTTP flow/лабораторный endpoint]. Whitebox-анализ установил [фактический call path]. Offline probe показал [результат], при этом сетевой запрос не выполнялся. Применимость CVE к бизнес-функции оценена как [подтверждена/не подтверждена].


## полный паспорт тест-кейса

| Поле | Заполняемые сведения |
|---|---|
| ID / название | LAB-07 — Утечка Proxy-Authorization при redirect в Requests |
| Объект / версия | Playlist Bridge, broken; Requests [версия]; commit [SHA] |
| Методика | Blackbox → Whitebox → dependency fix → retest |
| Точка входа / метод | POST /_lab/cve/requests-redirect/; offline probe |
| CWE / CVE | CWE-200 / CVE-2023-32681 |
| OWASP WSTG | Прямой отдельный WSTG test ID не назначен: это проверка поведения dependency при proxy redirect; описывать через CVE/GHSA и фактическую достижимость HTTP flow. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | Upstream CVSS 3.1: 6.1, `CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:C/C:H/I:N/A:N`; app-level оценка зависит от доказанной достижимости redirect path |
| Актив / CIA | Proxy credentials и HTTP-запросы; фактическое влияние на конфиденциальность |
| Предусловия / роль | [доступ к функции, конфигурация proxy, контролируемый redirect path] |
| Инструменты и версии | [Python, Requests, Burp, Docker и версии] |
| Разведка | [исходящие HTTP flows, redirect behavior, пользовательские URL] |
| Гипотеза | [redirect rebuild сохраняет proxy auth в условиях CVE] |
| Шаги | [подготовить HTTP request, синтетический 302 → HTTPS, получить redirect PreparedRequest через yield_requests=True; сетевые запросы не выполнять] |
| Контрольный сценарий | [проверка без proxy credentials / фиксированная версия] |
| Ожидаемый результат | [на Requests 2.30.0 dummy Proxy-Authorization находится в HTTPS PreparedRequest после redirect; на patched версии 2.31.0+ заголовок отсутствует] |
| Фактический результат | [Requests version, сформированный header, фактический call path] |
| Доказательства | [JSON response, dependency lock, search results call path, timestamp] |
| Статус | [offline behavior confirmed / real app reachability confirmed / not confirmed] |
| Whitebox-причина | [Requests redirect rebuild и передача proxy credentials] |
| Влияние CIA | [утечка только при соответствующей достижимости и конфигурации] |
| Границы | [сеть не использовалась; dummy credentials; не заявлять реальную эксфильтрацию без отдельного доказательства] |
| Риск | [affected version + реальная достижимость + advisory conditions] |
| Исправление | Requests patched version; безопасная настройка proxy credentials и redirect policy |
| Retest | [offline probe на исправленной версии и проверка штатных HTTP flows] |
| Регрессия | [исходящие запросы к доверенным провайдерам продолжают работать] |
| Итог | [dependency-level / app-level подтверждение] |

**Шаблон описания результата:** «В LAB-07 исследовано поведение Requests [версия] при обработке redirect и proxy credentials. Offline-проверка сформировала [результат] с фиктивными учётными данными. Whitebox-анализ [подтвердил/не подтвердил] достижимость соответствующего механизма из бизнес-функции приложения. Результат сопоставлен с CVE-2023-32681. Сетевой запрос не выполнялся. После обновления [версия] результат retest [факт]».

**Приложения:** E-01 offline request/response; E-02 версия Requests; E-03 call-path analysis; E-04 официальный GHSA advisory; E-05 diff и retest. Не включать реальные proxy credentials.
