# LAB-07 — Requests CVE-2023-32681: обработка Proxy-Authorization (CWE-200)

В Blackbox сначала выявить исходящие HTTP-интеграции и redirect workflow. Адрес изолированного лабораторного обработчика раскрывается только после этапа discovery/Whitebox.
**Модель подтверждения:** два независимых уровня: `offline-component` проверяет подготовку `PreparedRequest` без сети; `loopback-network` проверяет фактическую передачу синтетического заголовка между локальными proxy и HTTPS origin. Ни один из этих компонентных тестов сам по себе не доказывает достижимость атакуемого redirect из бизнес-функции Playlist Bridge.


Offline endpoint не выполняет сетевой запрос и не открывает socket: он проверяет только объект `PreparedRequest` в памяти. Отдельный `lab07_proxy_auth_harness.py` поднимает локальные HTTP proxy и HTTPS sink и выполняет loopback-обмен только между `127.0.0.1` и `localhost`. В JSON-отчёте `origin_received_proxy_authorization` отражает получение синтетического заголовка локальным origin, а `external_network_used: false` и `real_credentials_used: false` фиксируют границы теста. Это доказывает сетевое поведение конкретной версии Requests в изолированном harness, но не достижимость цепочки из пользовательского workflow приложения.

## 1. Цель

Проверить поведение конкретной версии Requests при rebuild proxy headers для HTTPS redirect и определить, применим ли сценарий к реальному HTTP flow приложения. Наличие старой зависимости само по себе не доказывает эксплуатационную уязвимость Playlist Bridge.

## 2. Подготовка

**Общая настройка vulnerable overlay и reader session:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md), разделы 1–4.

Использовать только локальный vulnerable overlay и фиктивные proxy credentials. Не настраивать внешний proxy, не отправлять запрос к реальному redirect destination. Зафиксировать commit SHA и образ.

## 3. Blackbox — разведка исходящих HTTP-интеграций из Kali

### 3.0 Самостоятельное обнаружение HTTP-маршрута до проверки уязвимости

На этом этапе endpoint ещё неизвестен. Не копируйте путь из разделов эксплуатации и не отправляйте запросы на предполагаемый маршрут. Сначала соберите фактическую поверхность приложения: HTML-ссылки, form actions, подключённые ресурсы и результаты ограниченного content discovery. Весь поиск ниже ограничен локальным vulnerable overlay на TCP 8001.

```bash
curl -sS -D lab-recon-root.headers -o lab-recon-root.html http://127.0.0.1:8001/
head -n 1 lab-recon-root.headers
grep -Eo '(href|src|action)="[^"]+"' lab-recon-root.html | sort -u
curl -sS -D lab-recon-robots.headers -o lab-recon-robots.txt http://127.0.0.1:8001/robots.txt
curl -sS -D lab-recon-sitemap.headers -o lab-recon-sitemap.xml http://127.0.0.1:8001/sitemap.xml
printf '%s\n' '_lab' 'api' 'control' 'library' 'accounts' > lab-route-prefixes.txt
printf '%s\n' 'admin' 'redirect' 'csrf' 'idor' 'rce' 'cve' 'sqli' 'upload' > lab-route-groups.txt
printf '%s\n' 'change-state' 'playlists' 'evaluate' 'nltk-model' 'requests-redirect' 'mime' 'django-truncatechars-html' > lab-route-actions.txt
ffuf -w lab-route-prefixes.txt:P -w lab-route-groups.txt:G -u 'http://127.0.0.1:8001/P/G/' -mode clusterbomb -mc all -fc 404 -rate 5 -t 5 -of json -o lab-recon-two-level.json
ffuf -w lab-route-prefixes.txt:P -w lab-route-groups.txt:G -w lab-route-actions.txt:A -u 'http://127.0.0.1:8001/P/G/A/' -mode clusterbomb -mc all -fc 404 -rate 5 -t 5 -of json -o lab-recon-three-level.json
jq -r '.results[] | [.status, .url, .length] | @tsv' lab-recon-two-level.json lab-recon-three-level.json | sort -u
```

Сопоставьте найденные пути с назначением этой LAB по названию ресурса, форме, параметрам и HTTP-методу. Для каждой кандидатной страницы/формы выполните обычный пользовательский workflow в браузере Kali и подтвердите запрос в DevTools → Network; CLI-альтернатива — повторить только уже обнаруженный безопасный GET через `curl -i`. Если маршрут не появился в HTML, robots/sitemap, опубликованной API-схеме или результатах ffuf, это означает, что Blackbox discovery пока не установил его адрес: не подменяйте этот результат заранее известным URL. Зафиксируйте источник каждого обнаружения и только после подтверждения переходите к профильной проверке. Для закрытых/непубликуемых лабораторных маршрутов отдельно отметьте ограничение Blackbox и подтвердите фактическую регистрацию маршрута на Whitebox-этапе через Django URL resolver.

### 3.1 Карта интеграций

CLI-разведка исходящих HTTP-вызовов выполняется командами из Приложения A.1: запросите главную страницу и search endpoint, затем выполните `grep -RniE 'requests\.(get|post|request)|Session\(|allow_redirects|proxies=' transfer config` на checkout. Для UI-потоков откройте в браузере только локальную страницу `http://127.0.0.1:8001/`, нажмите штатные элементы импорта/поиска и сохраните HTTP history; Burp Proxy — необязательная альтернатива. Сопоставьте фактический запрос с исходящим вызовом Requests. Не отправляйте реальные credentials.

### 3.2 Поиск тестового сценария

1. В DevTools Network найдите функции, инициирующие запрос к внешнему ресурсу; не считать наличие любого URL-параметра доказательством управляемого redirect. Для фиксации доступной поверхности сохраните только локальную страницу:

   ```bash
   curl -sS -D lab07-home.headers -o lab07-home.html http://127.0.0.1:8001/
   grep -Eo '(href|src|action)="[^"]+"' lab07-home.html | sort -u
   ```

   DevTools нужен для подтверждения реального UI action; curl сохраняет HTTP baseline и найденные ссылки.

2. Проверить HTML/JS/OpenAPI; при наличии ZAP дополнительно выполнить Spider в пределах http://127.0.0.1:8001, иначе продолжить ручной обход:

   ```bash
   curl -sS -i http://127.0.0.1:8001/api/docs/
   curl -sS -i http://127.0.0.1:8001/api/v1/openapi.json
   grep -Ein 'search|provider|itunes|deezer|redirect' lab07-home.html
   ```

   HTTP 404 на документации фиксируется как недоступность документации, а не как отсутствие API. Проверяйте только ресурсы, обнаруженные на предыдущем шаге.

3. После пассивного обхода выполнить ограниченный ffuf discovery на loopback; каждый кандидат подтвердить вручную:

   ```bash
   ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt -u 'http://127.0.0.1:8001/FUZZ' -mc all -fc 404 -rate 5 -t 5
   ```

   Сканирование ограничено loopback, rate=5 и concurrency=5. Не используйте recursive mode и не отправляйте POST на найденные пути без подтверждения назначения.

4. Сохранить штатный запрос и response. Отдельно записать, является ли сетевой запрос реальным или лабораторный сценарий моделирует только подготовку redirect request:

   ```bash
   curl -sS -D lab07-search.headers -o lab07-search.json -b reader.cookies -H 'Content-Type: application/json' --data '{"title":"LAB07 test","artist":"Synthetic artist","providers":["itunes"]}' http://127.0.0.1:8001/api/v1/library/tracks/search/
   head -n 1 lab07-search.headers
   sha256sum lab07-search.headers lab07-search.json
   ```

   Сохраните фактический ответ и отдельно укажите, наблюдался ли исходящий HTTP-запрос. Не трактуйте ответ search endpoint как доказательство redirect.

5. Не направлять тесты на внешние адреса, реальные прокси или пользовательские credentials. Для локального ограничения проверьте, что PoC harness использует только loopback и фиктивные данные:

   ```bash
   rg -n -C 3 '127\.0\.0\.1|localhost|\.invalid|external_network_used|Proxy-Authorization' scripts/security/lab07_proxy_auth_harness.py
   ```

   Не заменяйте адреса на внешние hostnames и не подставляйте рабочие proxy credentials.

### 3.3 Подтверждение реального call path приложения

В Playlist Bridge обнаружен отдельный пользовательский путь поиска по публичным каталогам:

`POST /api/v1/library/tracks/search/` → `transfer.library_search_views.search_library_sources` → `library_source_search_service.search_library_sources` → `free_music_catalog_search.search_free_music_catalogs` → `_itunes_search()` / `_deezer_search()` → `requests.get()`.

В Kali сначала войдите тестовой учётной записью, откройте поиск источников в интерфейсе библиотеки и зафиксируйте штатный POST в DevTools Network. В теле запроса находятся `title`, `artist` и список допустимых `providers`; произвольный URL назначения не принимается. Для отдельного воспроизведения API используйте cookie-сессию reader из KALI-QUICKSTART. В vulnerable overlay CSRF middleware отключён, а этот view не имеет отдельного csrf_protect decorator; поэтому для данного лабораторного POST достаточно аутентификационной cookie. Не добавляйте несуществующий CSRF token:

```bash
curl -sS -i -b reader.cookies \
  -H "Content-Type: application/json" \
  --data '{"title":"LAB07 test","artist":"Synthetic artist","providers":["itunes"]}' \
  "http://127.0.0.1:8001/api/v1/library/tracks/search/"
```

Ответ и исходящий запрос к фиксированному HTTPS API провайдера сохраняйте отдельно. В `_itunes_search()` и `_deezer_search()` используется `requests.get()` без параметра `allow_redirects=False`, то есть применяется штатное следование redirect. Обычная Requests Session также использует proxy-переменные окружения при `trust_env=True`. В Compose сервис `web` получает переменные из `.env`; следовательно, заданный там `HTTPS_PROXY`/`ALL_PROXY` может влиять на исходящий запрос. Репозиторий не задаёт эти переменные в Compose явно, поэтому их фактическое наличие надо подтвердить в целевом окружении, не раскрывая credentials.

Важная граница: пользователь управляет поисковыми словами и выбором разрешённого провайдера, но не `Location` ответа iTunes/Deezer. Поэтому реальный кодовый путь до HTTP-клиента подтверждён, а управляемый атакующим redirect на HTTPS origin и наличие proxy credentials в deployment environment — пока нет. Для app-level подтверждения нужны все условия одновременно: уязвимая версия Requests, proxy URL с credentials в userinfo, автоматический redirect на HTTPS origin и доказанная достижимость подходящего redirect response. Не подменяйте этот набор условий одной лишь доступностью search endpoint.

### 3.4 Безопасное подтверждение

На первом уровне LAB-07 использует изолированный offline probe с фиктивными proxy credentials и redirect destination в домене .invalid. Положительный результат — marker Proxy-Authorization появляется в подготовленном redirect request внутри локального процесса. DAST сохраняет отдельную запись `component_probes` (`verification=offline-component`), включая версию Requests, фиксированный `.invalid` destination и явные признаки отсутствия сетевого запроса/получения заголовка destination. Это подтверждает поведение библиотеки в заданной модели, но не доказывает фактическую передачу заголовка по сети. Конвертер SARIF валидирует запись, однако никогда не преобразует её в live-HTTP finding. Зафиксировать версию Requests и sanitized response.

### 3.5 Сетевой PoC только на loopback

В репозитории добавлен `scripts/security/lab07_proxy_auth_harness.py`. Он поднимает локальный HTTPS origin и HTTP CONNECT proxy, создаёт временный TLS-сертификат через OpenSSL и использует только синтетические proxy credentials. Proxy жёстко разрешает CONNECT исключительно к `127.0.0.1`/`localhost` и к динамическому порту собственного тестового origin; внешние адреса и произвольные порты отклоняются. Redirect идёт с `https://127.0.0.1` на `https://localhost`, а принимающий origin фиксирует наличие/отсутствие `Proxy-Authorization` в HTTP-запросе к `/sink`.

Запуск на Kali или Linux-хосте:

```bash
python3 -m venv .venv-lab07-vulnerable
. .venv-lab07-vulnerable/bin/activate
python -m pip install 'requests==2.30.0'
python scripts/security/lab07_proxy_auth_harness.py --expect leak
deactivate

python3 -m venv .venv-lab07-fixed
. .venv-lab07-fixed/bin/activate
python -m pip install 'requests==2.31.0'
python scripts/security/lab07_proxy_auth_harness.py --expect blocked
deactivate
```

Ожидаемая матрица: Requests 2.30.0 — proxy получает синтетический Basic auth, а локальный HTTPS origin после redirect получает Proxy-Authorization; Requests 2.31.0 — proxy по-прежнему получает синтетическую авторизацию, но origin не получает этот заголовок. Это проверка сетевого поведения библиотеки на loopback, а не доказательство того, что бизнес-функция Playlist Bridge позволяет атакующему управлять upstream redirect или что рабочее окружение использует proxy URL с userinfo.

CI запускает обе версии раздельно: уязвимую из `requirements-vulnerable.txt` и исправленную в изолированном target-каталоге. Успешный прогон обеих версий подтверждает компонентную регрессию в пределах loopback harness; он не подтверждает наличие уязвимой конфигурации или контролируемого redirect в рабочем приложении. Не добавлять LAB-07 в live-HTTP SARIF: сетевой harness — отдельная компонентная проверка, не запрос к приложению и не подтверждение app-level exploitability.

Условия применимости CVE должны проверяться отдельно: Requests от 2.3.0 включительно до 2.31.0 (2.31.0 исправляет дефект); запрос действительно использует proxy; proxy credentials заданы в userinfo прокси-URL (`scheme://user:password@proxy:port`); redirect ведёт на HTTPS origin. По advisory, HTTP→HTTPS и HTTPS→HTTPS — затронутые переходы; HTTP→HTTP и HTTPS→HTTP — нет. Без proxy или без credentials в userinfo этот конкретный сценарий не подтверждён. Источники: [GitHub Security Advisory GHSA-j8r2-6x86-q33q](https://github.com/advisories/GHSA-j8r2-6x86-q33q), [NVD CVE-2023-32681](https://nvd.nist.gov/vuln/detail/CVE-2023-32681).

**Результат по Playlist Bridge:** подтверждён реальный пользовательский call path от авторизованного поиска каталога до `requests.get()` для iTunes/Deezer; эти вызовы не отключают автоматические redirects. В то же время пользователь не задаёт URL назначения, а наличие proxy credentials в URL userinfo и контролируемого HTTPS redirect в рабочем окружении не доказано. Поэтому reachability до HTTP-клиента подтверждена, но эксплуатационная цепочка CVE и фактическая утечка Proxy-Authorization на стороне приложения остаются неподтверждёнными. Уязвимая Requests 2.30.0 устанавливается только vulnerable overlay; обычная `requirements.txt` требует Requests `>=2.34.2,<3`.

### Командный сценарий: разведка исходящих HTTP-интеграций

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS -i http://127.0.0.1:8001/api/v1/library/tracks/search/
grep -RniE 'requests\.(get|post|request)|Session\(|allow_redirects|proxies=' transfer config
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и показывает ошибки; `-i` включает status и headers.
- `curl -sS -i http://127.0.0.1:8001/api/v1/library/tracks/search/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/api/v1/library/tracks/search/`. `-sS` скрывает progress meter и показывает ошибки; `-i` включает status и headers.
- `grep -RniE 'requests\.(get|post|request)|Session\(|allow_redirects|proxies=' transfer config` — `grep` ищет маркер/шаблон в HTTP-ответе или исходнике; `-F` ищет буквальную строку, `-E` включает regex, `-i` игнорирует регистр, `-n` выводит номера строк.


Последняя команда выполняется на checkout и показывает места вызова Requests. Наличие зависимости без достижимого call path не доказывает уязвимость приложения.



### Командный сценарий: offline probe и анализ PreparedRequest

```bash
curl -sS -D lab07-requests.headers -o lab07-requests.json -b reader.cookies -X POST http://127.0.0.1:8001/_lab/cve/requests-redirect/
```

**Пояснение каждой команды:**

- `curl -sS -D lab07-requests.headers -o lab07-requests.json -b reader.cookies -X POST http://127.0.0.1:8001/_lab/cve/requests-redirect/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/cve/requests-redirect/`. `-sS` скрывает progress meter и показывает ошибки; `-D` сохраняет headers; `-o` сохраняет body; `-b` отправляет cookies из jar; `-X POST` задаёт POST.


Ответ показывает версию Requests и `proxy_authorization_prepared`. Endpoint не открывает socket: он доказывает только наличие заголовка в PreparedRequest при моделировании redirect, но не получение заголовка origin-сервером.



### Командный сценарий: loopback PoC без внешней сети

В корне checkout на тестовой машине:

```bash
python3 -m venv .venv-lab07
. .venv-lab07/bin/activate
python -m pip install --upgrade pip
python -m pip install 'requests==2.30.0' 'urllib3<2'
python scripts/security/lab07_proxy_auth_harness.py --expect leak
python -m pip install --upgrade 'requests==2.31.0'
python scripts/security/lab07_proxy_auth_harness.py --expect blocked
deactivate
```

**Пояснение каждой команды:**

- `python3 -m venv .venv-lab07` — `python3 -m venv` создаёт изолированное окружение, не меняя системный Python.
- `. .venv-lab07/bin/activate` — Выполняет указанную проверку в рамках текущего шага; область действия ограничена локальным тестовым стендом.
- `python -m pip install --upgrade pip` — `python -m pip` устанавливает/обновляет пакет в активном virtual environment.
- `python -m pip install 'requests==2.30.0' 'urllib3<2'` — `python -m pip` устанавливает/обновляет пакет в активном virtual environment.
- `python scripts/security/lab07_proxy_auth_harness.py --expect leak` — Запускает лабораторный helper; переданный флаг выбирает ожидаемое поведение для PoC.
- `python -m pip install --upgrade 'requests==2.31.0'` — `python -m pip` устанавливает/обновляет пакет в активном virtual environment.
- `python scripts/security/lab07_proxy_auth_harness.py --expect blocked` — Запускает лабораторный helper; переданный флаг выбирает ожидаемое поведение для PoC.
- `deactivate` — `deactivate` выходит из virtual environment.


На Requests 2.30.0 ожидается `origin_received_proxy_authorization: true`; на 2.31.0 — `false`. Harness использует только loopback origin/proxy, фиктивные credentials и временный сертификат; `external_network_used` должно быть false. Не используйте реальные proxy credentials и не запускайте harness на публичном интерфейсе.

### 3.6 Эксплуатация уязвимости в Blackbox

Выполните реальный redirect PoC только в loopback harness. Он поднимает локальные proxy/origin listeners, использует фиктивные credentials и не обращается к внешней сети. Сравните уязвимую и исправленную версии Requests:

```bash
python3 -m venv .venv-lab07
. .venv-lab07/bin/activate
python -m pip install --upgrade pip
python -m pip install 'requests==2.30.0' 'urllib3<2'
python scripts/security/lab07_proxy_auth_harness.py --expect leak
python -m pip install --upgrade 'requests==2.31.0'
python scripts/security/lab07_proxy_auth_harness.py --expect blocked
deactivate
```

**Пояснение команд:**

- `python3 -m venv .venv-lab07` создаёт отдельное окружение, не меняя системный Python.
- `. .venv-lab07/bin/activate` активирует его в текущем shell.
- `python -m pip install --upgrade pip` обновляет pip только внутри окружения.
- `python -m pip install 'requests==2.30.0' 'urllib3<2'` устанавливает версию из затронутого диапазона.
- `python scripts/security/lab07_proxy_auth_harness.py --expect leak` запускает локальный PoC и ожидает, что loopback origin получит Proxy-Authorization.
- `python -m pip install --upgrade 'requests==2.31.0'` устанавливает исправленную версию.
- `python scripts/security/lab07_proxy_auth_harness.py --expect blocked` повторяет тот же сценарий и ожидает, что заголовок не попадёт origin.
- `deactivate` завершает работу в virtual environment.

Ожидаемый результат: Requests 2.30.0 — `origin_received_proxy_authorization: true`; Requests 2.31.0 — `false`; в обоих случаях `external_network_used: false`. Это подтверждает компонентную эксплуатацию CVE-2023-32681 в изолированном loopback harness. Не используйте реальные proxy credentials и не запускайте PoC на публичном интерфейсе.

## 4. Whitebox — анализ достижимости

1. Проверить фактическую версию Requests и обычные production constraints. Выполните в PowerShell из корня checkout:

```powershell
rg -n "requests|_itunes_search|_deezer_search|search_library_sources|requests\.get|resolve_redirects|rebuild_proxies" requirements*.txt transfer config scripts
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('REQUESTS_VERSION=', requests.__version__)"
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import os,urllib.parse; [(lambda v: print(name+'_SET=', bool(v), name+'_HAS_USERINFO=', bool(urllib.parse.urlsplit(v).username or urllib.parse.urlsplit(v).password) if v else False))(os.environ.get(name,'')) for name in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')]"
```

**Пояснение каждой команды:**

- `rg -n "requests|_itunes_search|_deezer_search|search_library_sources|requests\.get|resolve_redirects|rebuild_proxies" requirements*.txt transfer config scripts` — `rg` ищет вызов/функцию в исходниках и показывает файл/строку.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('REQUESTS_VERSION=', requests.__version__)"` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import os,urllib.parse; [(lambda v: print(name+'_SET=', bool(v), name+'_HAS_USERINFO=', bool(urllib.parse.urlsplit(v).username or urllib.parse.urlsplit(v).password) if v else False))(os.environ.get(name,'')) for name in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')]"` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.


Команда rg показывает call sites и dependency constraints. Python-команды выводят только версию Requests и булевы признаки наличия proxy-переменных/userinfo; сами URL, логины и пароли не печатаются. Запускайте только в локальном тестовом контейнере.
2. Проследить insecure_requests_redirect_probe и helper _requests_https_redirect_probe:

   ```bash
   rg -n -C 5 'insecure_requests_redirect_probe|_requests_https_redirect_probe' transfer scripts
   ```

3. Установить, что helper вызывает Session.resolve_redirects() в режиме yield_requests=True; внутри redirect pipeline вызывается Session.rebuild_proxies(), но Session.send() не вызывается:

   ```bash
   rg -n -C 5 'resolve_redirects|yield_requests|rebuild_proxies|Session\.send|\.send\(' transfer scripts
   ```

4. Проследить реальный путь POST /api/v1/library/tracks/search/ через library_search_views, library_source_search_service и free_music_catalog_search до iTunes/Deezer requests.get(); зафиксировать, что пользователь контролирует query, но не URL назначения:

   ```bash
   rg -n -C 4 'search_library_sources|search_free_music_catalogs|_itunes_search|_deezer_search|requests\.get' transfer
   ```

5. Проверить фактическую конфигурацию окружения web container на наличие HTTPS_PROXY/ALL_PROXY с URL userinfo. Не выводить значения credentials в лог или отчёт:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import os,urllib.parse; [(lambda v: print(name+'_SET=', bool(v), name+'_SCHEME=', urllib.parse.urlsplit(v).scheme if v else '<unset>', name+'_HAS_USERINFO=', bool(urllib.parse.urlsplit(v).username or urllib.parse.urlsplit(v).password) if v else False))(os.environ.get(name,'')) for name in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')]"
   ```

   Команда не печатает URL, username или password, а только наличие переменной, схему и булев признак userinfo.

6. Отдельно установить, возвращает ли реальный upstream redirect на HTTPS origin, которым может управлять нарушитель. Не отправляйте запросы на внешние адреса; для проверки самой библиотеки используйте только loopback harness:

   ```bash
   python scripts/security/lab07_proxy_auth_harness.py --expect leak
   python scripts/security/lab07_proxy_auth_harness.py --expect blocked
   ```

   Первый прогон выполняется в отдельном окружении Requests 2.30.0, второй — в окружении Requests 2.31.0, подготовленных в разделе 3.5. Harness доказывает только поведение библиотеки на loopback, не реальный redirect от внешнего upstream.

7. Сверить affected/fixed versions с официальным Requests GHSA-j8r2-6x86-q33q / CVE-2023-32681. Команда фиксирует фактическую версию пакета:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -m pip show requests
   ```

   Сопоставьте Version из вывода с affected range advisory; не объявляйте уязвимость приложения подтверждённой без всех условий эксплуатации.

## 5. Оценка риска

- **CWE-200:** Exposure of Sensitive Information to an Unauthorized Actor.
- **CVE-2023-32681:** affected Requests `>=2.3.0,<2.31.0`; patched начиная с `2.31.0`. Официальный advisory: [GHSA-j8r2-6x86-q33q](https://github.com/psf/requests/security/advisories/GHSA-j8r2-6x86-q33q).
- Подтверждено offline: формирование заголовка с фиктивными credentials в подготовленном HTTPS redirect request. Подтверждено отдельно на loopback: получение синтетического заголовка локальным HTTPS sink на Requests 2.30.0 и отсутствие заголовка на 2.31.0.
- Не подтверждено: сетевой эксфильтрационный запрос, утечка настоящих credentials, достижимость сценария из бизнес-функции.
- Для полноценного вывода об уязвимости приложения требуется доказать реальный контролируемый redirect path.

## 6. Рекомендации по устранению уязвимости и ретест

Обновить Requests как минимум до `2.31.0` (версия, исправляющая CVE-2023-32681), предпочтительно — до актуального поддерживаемого релиза, закреплённого в lock-файле и регулярно проверяемого SCA. Не помещать proxy credentials в URL userinfo, если доступна безопасная конфигурация; не передавать `Proxy-Authorization` origin-серверу, ограничить redirect destinations и схемы, а также не пересылать credentials при смене доверенной зоны. Повторить offline probe на исправленной версии и проверить штатные HTTP-интеграции. Не выполнять внешнюю передачу заголовков.

### Командный сценарий: проверка версии Requests и retest

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('Requests:', requests.__version__)"
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -m pip show requests
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('Requests:', requests.__version__)"` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -m pip show requests` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.


Исправление подтверждается исправленной поддерживаемой версией Requests и отсутствием Proxy-Authorization в redirected origin request в loopback harness. Offline probe не является сетевым доказательством.


## 7. Материалы для отчётной документации

Сохранить фактическую версию, offline request/response, dummy header, JSON-результаты loopback harness для обеих версий, результаты поиска call paths, advisory, diff dependency constraints и вывод ретеста.

> В Blackbox был исследован [реальный HTTP flow/лабораторный endpoint]. Whitebox-анализ установил [фактический call path]. Offline probe показал [результат] без сетевого запроса; отдельный loopback harness показал [результат получения заголовка локальным sink]. Применимость CVE к бизнес-функции оценена как [подтверждена/не подтверждена].

## полный паспорт тест-кейса

### Сбор данных и заполнение паспорта по фактическому прогону

На Docker-хосте из корня checkout выполните:

```powershell
git branch --show-current
git rev-parse HEAD
Get-Date -Format o
docker compose -f compose.yaml -f compose.vulnerable.yaml ps
```

В Kali из каталога с доказательствами выполните:

```bash
sha256sum lab07-requests.headers lab07-requests.json
```

Команды фиксируют ветку, commit SHA, время, состояние сервисов и SHA-256 артефактов. В паспорт перенесите точные URL/методы, фактические ответы и хэши; cookie jars и credentials не прикладывайте. CVSS не выводите автоматически из CWE/CVE.



| Поле | Заполняемые сведения |
|---|---|
| ID / название | LAB-07 — Утечка Proxy-Authorization при redirect в Requests |
| Объект / версия | Playlist Bridge, broken; Requests [версия]; commit [SHA] |
| Методика | Blackbox → Whitebox → dependency fix → retest |
| Точка входа / метод | Реальный call path: authenticated POST /api/v1/library/tracks/search/ → iTunes/Deezer requests.get(); компонентный offline probe: POST /_lab/cve/requests-redirect/ |
| CWE / CVE | CWE-200 / CVE-2023-32681 |
| OWASP WSTG | Прямой отдельный WSTG test ID не назначен: это проверка поведения dependency при proxy redirect; описывать через CVE/GHSA и фактическую достижимость HTTP flow. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | Upstream CVSS 3.1: 6.1, `CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:C/C:H/I:N/A:N`; app-level оценка зависит от доказанной достижимости redirect path |
| Актив / CIA | Proxy credentials и HTTP-запросы; фактическое влияние на конфиденциальность |
| Предусловия / роль | Авторизованный поиск; Requests <2.31.0; HTTPS_PROXY/ALL_PROXY с credentials в URL userinfo; HTTPS redirect на контролируемый origin. Последние два условия для приложения пока не подтверждены. |
| Инструменты и версии | [Python Requests, curl, Docker; Burp — необязательный инструмент и версии] |
| Разведка | [исходящие HTTP flows, redirect behavior, пользовательские URL] |
| Гипотеза | [redirect rebuild сохраняет proxy auth в условиях CVE] |
| Шаги | [подготовить HTTP request, синтетический 302 → HTTPS, получить redirect PreparedRequest через yield_requests=True; сетевые запросы не выполнять] |
| Контрольный сценарий | [проверка без proxy credentials / фиксированная версия] |
| Ожидаемый результат | [на Requests 2.30.0 dummy Proxy-Authorization находится в HTTPS PreparedRequest после redirect; на patched версии 2.31.0+ заголовок отсутствует] |
| Фактический результат | Component PoC: dummy Proxy-Authorization сформирован в PreparedRequest без сети. App call path до iTunes/Deezer requests.get() подтверждён; наличие proxy userinfo и атакуемого HTTPS redirect не подтверждено. |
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

**Шаблон описания результата:** «В LAB-07 исследовано поведение Requests [версия] при обработке redirect и proxy credentials. Offline-проверка сформировала [результат] с фиктивными учётными данными без сетевого запроса. Отдельный loopback harness [подтвердил/не подтвердил] получение фиктивного заголовка локальным HTTPS sink. Whitebox-анализ [подтвердил/не подтвердил] достижимость соответствующего механизма из бизнес-функции приложения. Результат сопоставлен с CVE-2023-32681. После обновления [версия] результат retest [факт]».

**Приложения:** E-01 offline request/response; E-02 версия Requests; E-03 call-path analysis; E-04 официальный GHSA advisory; E-05 diff и retest. Не включать реальные proxy credentials.

## Очистка локальных evidence-файлов

Удалите локальные ответы, заголовки и discovery wordlists. Временные virtual environments из PoC удаляются отдельно командой `rm -rf .venv-lab07-vulnerable .venv-lab07-fixed .venv-lab07` только из корня checkout после завершения обоих запусков. Общий `reader.cookies` не удаляйте:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt lab07-home.headers lab07-home.html lab07-search.headers lab07-search.json lab07-requests.headers lab07-requests.json
rm -rf .venv-lab07-vulnerable .venv-lab07-fixed .venv-lab07
```
