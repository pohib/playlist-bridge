# Матрица покрытия SAST / DAST и анализ пропусков

## 1. Назначение и текущая граница

Этот документ фиксирует, что именно сканируют CI-инструменты, какие поверхности они не покрывают автоматически и какие ручные проверки обязательны. Наличие правила в конфигурации сканера не означает, что оно было исполнено на каждом endpoint или что соответствующая уязвимость присутствует.

Ключевое различие текущего workflow:

- **SAST/SCA job** проверяет исходный код ветки, включая лабораторные handlers, зависимости и Git history.
- **Protected DAST job** поднимает обычный `compose.yaml` и запускает аутентифицированные OWASP ZAP full/API scans на защищённой конфигурации.
- **`broken-lab-dast` job** запускается только для `broken`, поднимает `compose.vulnerable.yaml` на loopback `127.0.0.1:8001`, создаёт синтетические аккаунты/объекты и выполняет отдельные HTTP-эксплуатационные проверки: межпользовательское чтение, SQLi с подтверждением чужих записей, state change без CSRF, безопасный command marker, NLTK pickle marker, upload signature mismatch, внешний Location и обход admin authorization. Для каждой находки сохраняются запрос, роль, HTTP status и фрагмент фактического ответа в JSON artifact. SARIF converter повторно проверяет статусы и proof fragments; PASS-строки и имена классов/функций не являются источником результатов.
- **LAB regression tests** дополнительно проверяют handlers тест-клиентом; они не заменяют ручную разведку и эксплуатационные проверки из Kali Linux. Для LAB-06 отдельный patched-version retest устанавливает NLTK 3.10.3 в изолированный target и проверяет, что тот же `TransitionParser.parse()` payload отклоняется через `UnpicklingError` до создания marker-файла.
- **OpenAPI DAST** сканирует `/api/v1/openapi.json`; лабораторные маршруты не являются частью штатной OpenAPI схемы.

Следовательно, отсутствие находки в ZAP на текущем production-like stack не доказывает отсутствие уязвимости в isolated vulnerable routes.

## 2. Состав CI и пределы обнаружения

| Инструмент | Scope | Что может обнаружить | Типичные слепые зоны |
|---|---|---|---|
| Ruff | Python source | ошибки качества/стиля | не security scanner |
| Bandit | `config`, `transfer` | известные опасные Python API и patterns | ограниченный data-flow; Django business authorization и межпроцедурный taint |
| Semgrep `p/security-audit`, `p/owasp-top-ten` | Python source | правила по source/sink и небезопасным шаблонам | custom framework flows, данные из БД/внешнего API, динамические маршруты |
| CodeQL `security-extended` | Python source | taint/data-flow queries и известные классы | неизвестные источники/санитайзеры, зависимости/динамическая конфигурация, runtime-only flaws |
| pip-audit | runtime/dev manifests | опубликованные advisories версий пакетов | логика приложения, неполные/транзитивные runtime inventory при неверном manifest |
| Trivy FS | репозиторий и manifests | известные CVE, misconfiguration/secrets по включённым scanners | runtime-only behavior и недоступные внешние сервисы |
| Gitleaks | Git history | похожие на секреты строки | фиктивные токены не обязательно являются секретами; semantic secrets могут не распознаться |
| LAB-09 cleanup safety tests | `cleanup_lab09_upload.py` и synthetic filesystem fixtures в CI | подтверждает удаление только ожидаемых UUID-prefixed upload artifacts, отказ при path traversal и symlinked upload directory/target; unrelated files remain untouched | не проверяет ручную очистку после Kali-прогона в реальном Docker volume; проверяйте фактические storage backend и permissions отдельно |
| LAB-02 semantic config scanner | AST assignments in `config/**/*.py` and `transfer/**/*.py`, only reported in `broken` CI | hard-coded `SECRET_KEY`, client secrets and internal API token literals; emits redacted SARIF with source location and literal length only; it deliberately emits no secret value or derived hash | does not resolve runtime environment/secret-manager values, entropy of generated secrets or whether a credential is accepted by an external provider |
| OWASP ZAP full scan | защищённый Compose URL scope | HTTP misconfig, XSS, SQLi, redirects, SSRF rules при достижимом параметре и наблюдаемом sink | не знает скрытые маршруты, не создаёт корректные бизнес-объекты, не моделирует произвольные taint paths |
| `broken-lab-dast` HTTP checks | vulnerable overlay на loopback, синтетические аккаунты, контрольные HTTP-маршруты после seed | проверяет реальные HTTP-ответы и подтверждает сценарии LAB-01, 03–06, 08–14: DEBUG 404, CSRF state change, IDOR, eval marker, NLTK pickle marker, upload signature mismatch, redirect Location, admin authorization, оба entry point Django XSS, LAB-13 range canary + отдельный `__in` driver-rejection diagnostic, LAB-14 GDAL TIFF file-write. LAB-07 offline/loopback component harness проверяет поведение Requests, но не доказывает app-level reachability; он не должен смешиваться с live HTTP finding | это targeted exploit-validation suite, а не универсальный spider/fuzzer; LAB-02 проверяется отдельным AST config scan; weak-password/throttle части LAB-11 покрываются Django regression tests, но не live HTTP DAST; полноценная разведка Kali остаётся отдельным этапом |
| OWASP ZAP API scan | OpenAPI | проверки описанных API endpoints | неописанные URL и HTML-only/admin/lab endpoints |

## 3. Почему SSRF не появился в отчётах

В `.zap/rules.tsv` включено правило 40046 (Server-side request forgery) со статусом FAIL. Это означает только, что найденная SSRF alert будет считаться блокирующей. Это не заставляет ZAP автоматически создать подходящий source→sink path.

Для подтверждения SSRF должны одновременно существовать:

1. доступный атакующему источник URL/host/path;
2. серверный компонент, который выполняет запрос к этому значению;
3. достижимый endpoint и подходящая роль;
4. наблюдаемое обращение к адресу, который должен быть недоступен из внешнего контекста;
5. исключение легитимных provider allowlists и внешних redirect-only операций.

### 3.1 Обнаруженные исходящие HTTP-поверхности

| Компонент | Источник адреса | Контроль в коде | Текущий вывод |
|---|---|---|---|
| `library_artwork_proxy.fetch_provider_artwork` | `LibraryTrack.cover_url` из принадлежащего пользователю трека | HTTPS, allowlist доменов, порт 443, нет userinfo, redirect проверяется вручную, лимит размера | server-side fetch существует, но произвольный host не принимается. DNS/IP destination enforcement отдельно не подтверждён |
| `YandexMusicClient._request_yandex_url` | download URL от Yandex API | HTTPS и suffix allowlist `yandex.net/yandex.ru`, redirects проверяются вручную | fetch ограничен доменами провайдера; DNS/IP enforcement отдельно не подтверждён |
| `open_vk_track_audio` | URL из ответа VK API | timeout, redirects выключены, но в этой функции нет отдельной host allowlist | требует отдельного runtime/whitebox доказательства доверенности источника и проверки допустимых адресов; пока не классифицировать как подтверждённый SSRF |
| `free_music_catalog_search` | URL константы iTunes/Deezer API | фиксированные HTTPS origins | пользователь управляет query, но не host назначения |
| `safe_provider_source_url` | URL из модели | provider host allowlist | только внешний redirect пользователя; не server-side fetch и сам по себе не SSRF |

### 3.2 Почему автоматический сканер мог пропустить эти пути

- ZAP сканирует защищённую конфигурацию, а не vulnerable overlay.
- Cover proxy требует аутентификации, валидный UUID трека и принадлежность трека текущему профилю. Без созданного объекта с валидным provider URL сканер не доходит до upstream fetch.
- URL для VK/Yandex playback формируются ответом API провайдера, а не произвольным query-параметром. ZAP не знает, как получить валидный provider track и авторизованный токен.
- CodeQL/Semgrep могут не считать ответ стороннего SDK/БД tainted source, если соответствующий flow не моделируется.
- Правило SSRF не подтверждает DNS rebinding, IP-literal или redirect policy без фактического сетевого теста.
- Отсутствие alert означает «не обнаружено в данном scope», а не «SSRF отсутствует».

### 3.3 Обязательные ручные проверки SSRF boundary

1. Для cover proxy проверить владельца объекта, provider host allowlist, IP literals, userinfo, нестандартные порты, trailing dot, смешанный регистр, IPv6 и redirect chain.
2. Проверить DNS A/AAAA resolution allowlisted host и запрет private, loopback, link-local, multicast, unspecified и reserved ranges; оценить DNS rebinding/TOCTOU. Не направлять запросы на реальные metadata endpoints.
3. Для Yandex/VK playback сохранить только безопасный hostname из ответа провайдера, проверить redirect и конечный hostname на каждом переходе.
4. В тестах использовать локальный HTTP mock server и зарезервированные адреса RFC 5737; не делать запросы к реальным cloud metadata endpoints.
5. Если будет доказан user-controlled URL → arbitrary server-side request или обход allowlist, создать отдельный SSRF LAB с воспроизводимым PoC и регрессией. До этого не маркировать SSRF как confirmed finding.

## 4. Почему не обнаружились остальные LAB

| LAB / класс | SAST/DAST причина возможного пропуска | Обязательное подтверждение |
|---|---|---|
| DEBUG information disclosure | нужен exception/404 path с DEBUG settings; DAST использует DEBUG=false | отдельный запрос к несуществующему URL в vulnerable overlay |
| Weak SECRET_KEY/static secrets | Gitleaks/Bandit/ZAP не оценивают смысл literal assignments и effective runtime provenance | LAB-02 semantic AST scanner фиксирует hard-coded literals в Python settings; дополнительно нужны runtime config provenance, поиск использования и тест подписи/сессии только на фиктивных данных |
| CSRF disabled | ZAP может не знать state-changing route и валидный бизнес-flow; API scan проверяет только OpenAPI | browser-based CSRF flow, token/cookie/origin matrix |
| IDOR | требует двух пользователей и синтетического объекта, правильного UUID и сравнения ответов | два независимых cookie jars и owner/foreign request |
| Python eval RCE | статический sink может быть найден, но HTTP reachability/authz требует runtime | локальный marker-only POST; CodeQL/Semgrep findings + test |
| NLTK/Requests CVE | dependency scanners видят версии, но не подтверждают вызов уязвимого sink | lock/version evidence + безопасный marker PoC |
| SQLi | параметр должен достигнуть SQL query; ORM/DB backend влияет на поведение | PostgreSQL integration test, ручной Repeater, reference ORM comparison |
| Upload validation | нужен multipart с точными extension/MIME/magic bytes и последующим использованием файла | тест upload pipeline; отдельно доказать/не заявлять RCE |
| Open Redirect | нужен контролируемый `next` parameter и redirect response | Location header tests и allowlist behavior |
| Django `truncatechars_html` XSS (LAB-12) | точный граничный размер фрагмента и HTML-атрибутный контекст не гарантированы generic ZAP payloads | два отдельные HTTP PoC: template filter и `Truncator.chars(html=True)`, плюс обычный текстовый control |
| Django ORM range/in SQLi (LAB-13) | специфическая комбинация percent-bearing alias/key transform, RHS cardinality, bilateral transform и PostgreSQL parameter binding | range canary PoC; `__in` фиксируется как driver-rejection diagnostic, не как успешное чтение |
| GeoDjango RasterField file write (LAB-14) | нужен достижимый RasterField assignment/conversion path и GDAL runtime; generic web scanner не создаёт такой объект | безопасный GDAL TIFF write в выделенный temp directory и patched-version HTTP retest || Admin authorization | скрытые admin routes и role matrix не выводятся из стартовой страницы; нужен staff/superuser context | LAB-11, U1/S1/SU role matrix, прямые запросы |

## 5. Исправление покрытия в CI

Основные pytest tests запускаются на PostgreSQL 17 и Redis 8. Это делает SQLi tests диалектно-репрезентативными для production Compose. SQLite не является базовым backend CI для security tests.

Для DAST необходимо разделять два профиля:

- **Protected DAST:** обычный Compose deployment, ожидаемая безопасная конфигурация, blocking policy и аутентифицированные ZAP full/API scans.
- **Broken LAB HTTP checks:** `broken-lab-dast` запускает loopback overlay, seed script создаёт синтетические роли и приватные объекты; HTTP runner выполняет контрольные запросы и атаки, сравнивает базовое и атакующее поведение (в частности IDOR/SQLi), а JSON evidence содержит endpoint, method, role, status и фактический ответ. SARIF converter повторно проверяет ожидаемый status и обязательные proof fragments. Наличие PASS-строки или имя класса/функции само по себе не может создать alert.

Оставшиеся ограничения: targeted HTTP runner не является универсальным spider/fuzzer и не заменяет Kali reconnaissance; LAB-02 теперь имеет targeted AST config scan для hard-coded Python literals, но runtime secret provenance, generated weak keys и password-signing impact требуют отдельной проверки; LAB-11 password policy и throttle проверяются отдельными Django regression tests (включая common/short password rejection, pair/IP limits, username normalization и игнорирование X-Forwarded-For), но не live HTTP DAST; LAB-07 доказывается отдельным loopback harness и реальный app-level exploitability не подтверждён. LAB-13 `__in` диагностирует отказ PostgreSQL, а положительное чтение synthetic canary подтверждено только для `range`. LAB-02 dedicated AST config check уже включён в `sast-sca-secrets` и документирован в LAB-02 guide; следующая задача — route-seeded ZAP spider/active scan с отдельным auth context, seed routes и негативными контрольными запросами. Не публиковать vulnerable стенд.

## 6. Формат вывода сканера

Для каждого запуска сохранять:

- commit SHA, workflow run ID, Docker image digest и настройки;
- scope URL и role/session;
- версии scanner/ruleset;
- количество проверенных URL/parameters и spider coverage;
- alerts с rule ID, risk, confidence и evidence;
- исключённые URL и причины;
- false positive/false negative disposition с владельцем и датой;
- ручные подтверждения, request/response и SHA-256 артефактов.

Не сравнивать число Critical alerts разных scanners как показатель полноты. Severity зависит от rule mapping, confidence, scope, данных и доступности endpoint.
