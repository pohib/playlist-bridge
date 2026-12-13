# LAB-07 — Requests CVE-2023-32681: обработка Proxy-Authorization (CWE-200)

**Контрольный маршрут (ориентир для Whitebox после discovery):** `POST /_lab/cve/requests-redirect/`. В Blackbox сначала выявить исходящие HTTP-интеграции и redirect workflow; путь не является начальной точкой разведки.
**Модель подтверждения:** два независимых уровня: `offline-component` проверяет подготовку `PreparedRequest` без сети; `loopback-network` проверяет фактическую передачу синтетического заголовка между локальными proxy и HTTPS origin. Ни один из этих компонентных тестов сам по себе не доказывает достижимость атакуемого redirect из бизнес-функции Playlist Bridge.


Offline endpoint не выполняет сетевой запрос и не открывает socket: он проверяет только объект `PreparedRequest` в памяти. Отдельный `lab07_proxy_auth_harness.py` поднимает локальные HTTP proxy и HTTPS sink и выполняет loopback-обмен только между `127.0.0.1` и `localhost`. В JSON-отчёте `origin_received_proxy_authorization` отражает получение синтетического заголовка локальным origin, а `external_network_used: false` и `real_credentials_used: false` фиксируют границы теста. Это доказывает сетевое поведение конкретной версии Requests в изолированном harness, но не достижимость цепочки из пользовательского workflow приложения.

## 1. Цель

Проверить поведение конкретной версии Requests при rebuild proxy headers для HTTPS redirect и определить, применим ли сценарий к реальному HTTP flow приложения. Наличие старой зависимости само по себе не доказывает эксплуатационную уязвимость Playlist Bridge.

## 2. Подготовка

**Общая настройка vulnerable overlay и reader session:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md), разделы 1–4.

Использовать только локальный vulnerable overlay и фиктивные proxy credentials. Не настраивать внешний proxy, не отправлять запрос к реальному redirect destination. Зафиксировать commit SHA и образ.

## 3. Blackbox — разведка исходящих HTTP-интеграций из Kali

### 3.1 Карта интеграций

Через браузер Kali и DevTools → Network изучите доступные интеграции, импорт/поиск по внешним каталогам, авторизацию провайдеров и операции, которые могут инициировать исходящий HTTP-запрос. Burp Proxy — необязательная альтернатива. Зафиксируйте обнаруженные параметры URL/host, redirect workflow, HTTP status и сообщения об ошибках. Не отправляйте реальные credentials.

### 3.2 Поиск тестового сценария

1. В DevTools Network найдите функции, инициирующие запрос к внешнему ресурсу; не считать наличие любого URL-параметра доказательством управляемого redirect.
2. Проверить HTML/JS/OpenAPI; при наличии ZAP дополнительно выполнить Spider в пределах `http://127.0.0.1:8001`, иначе продолжить ручной обход.
3. После пассивного обхода выполнить ограниченный ffuf discovery на loopback; каждый кандидат подтвердить вручную.
4. Сохранить штатный запрос и response. Отдельно записать, является ли сетевой запрос реальным или лабораторный сценарий моделирует только подготовку redirect request.
5. Не направлять тесты на внешние адреса, реальные прокси или пользовательские credentials.

### 3.3 Подтверждение реального call path приложения

В Playlist Bridge обнаружен отдельный пользовательский путь поиска по публичным каталогам:

`POST /api/v1/library/tracks/search/` → `transfer.library_search_views.search_library_sources` → `library_source_search_service.search_library_sources` → `free_music_catalog_search.search_free_music_catalogs` → `_itunes_search()` / `_deezer_search()` → `requests.get()`.

В Kali сначала войдите тестовой учётной записью, откройте поиск источников в интерфейсе библиотеки и зафиксируйте штатный POST в DevTools Network. В теле запроса находятся `title`, `artist` и список допустимых `providers`; произвольный URL назначения не принимается. Для отдельного воспроизведения API используйте cookie-сессию reader из KALI-QUICKSTART. В vulnerable overlay CSRF middleware отключён, а этот view не имеет отдельного csrf_protect decorator; поэтому для данного лабораторного POST достаточно аутентификационной cookie. Не добавляйте несуществующий CSRF token:

```bash
export LAB_BASE='http://127.0.0.1:8001'
curl -sS -i -b reader.cookies \
  -H "Content-Type: application/json" \
  --data '{"title":"LAB07 test","artist":"Synthetic artist","providers":["itunes"]}' \
  "$LAB_BASE/api/v1/library/tracks/search/"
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

## 4. Whitebox — анализ достижимости

1. Проверить фактическую версию Requests и обычные production constraints. Выполните в PowerShell из корня checkout:

```powershell
rg -n "requests|_itunes_search|_deezer_search|search_library_sources|requests\\.get|resolve_redirects|rebuild_proxies" requirements*.txt transfer config scripts
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('REQUESTS_VERSION=', requests.__version__)"
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import os,urllib.parse; [(lambda v: print(name+'_SET=', bool(v), name+'_HAS_USERINFO=', bool(urllib.parse.urlsplit(v).username or urllib.parse.urlsplit(v).password) if v else False))(os.environ.get(name,'')) for name in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy')]"
```

Команда rg показывает call sites и dependency constraints. Python-команды выводят только версию Requests и булевы признаки наличия proxy-переменных/userinfo; сами URL, логины и пароли не печатаются. Запускайте только в локальном тестовом контейнере.
2. Проследить `insecure_requests_redirect_probe` и helper `_requests_https_redirect_probe`.
3. Установить, что helper вызывает `Session.resolve_redirects()` в режиме `yield_requests=True`; внутри redirect pipeline вызывается `Session.rebuild_proxies()`, но `Session.send()` не вызывается.
4. Проследить реальный путь `POST /api/v1/library/tracks/search/` через `library_search_views`, `library_source_search_service` и `free_music_catalog_search` до iTunes/Deezer `requests.get()`; зафиксировать, что пользователь контролирует query, но не URL назначения.
5. Проверить фактическую конфигурацию окружения web container на наличие `HTTPS_PROXY`/`ALL_PROXY` с URL userinfo. Не выводить значения credentials в лог или отчёт; достаточно зафиксировать наличие, схему и факт userinfo.
6. Отдельно установить, возвращает ли реальный upstream redirect на HTTPS origin, которым может управлять нарушитель. Без этого условия не заявлять эксплуатацию.
7. Сверить affected/fixed versions с официальным Requests GHSA-j8r2-6x86-q33q / CVE-2023-32681.

## 5. Оценка риска

- **CWE-200:** Exposure of Sensitive Information to an Unauthorized Actor.
- **CVE-2023-32681:** affected Requests `>=2.3.0,<2.31.0`; patched начиная с `2.31.0`. Официальный advisory: [GHSA-j8r2-6x86-q33q](https://github.com/psf/requests/security/advisories/GHSA-j8r2-6x86-q33q).
- Подтверждено offline: формирование заголовка с фиктивными credentials в подготовленном HTTPS redirect request. Подтверждено отдельно на loopback: получение синтетического заголовка локальным HTTPS sink на Requests 2.30.0 и отсутствие заголовка на 2.31.0.
- Не подтверждено: сетевой эксфильтрационный запрос, утечка настоящих credentials, достижимость сценария из бизнес-функции.
- Для полноценного вывода об уязвимости приложения требуется доказать реальный контролируемый redirect path.

## 6. Рекомендации по устранению уязвимости и ретест

Обновить Requests как минимум до `2.31.0` (версия, исправляющая CVE-2023-32681), предпочтительно — до актуального поддерживаемого релиза, закреплённого в lock-файле и регулярно проверяемого SCA. Не помещать proxy credentials в URL userinfo, если доступна безопасная конфигурация; не передавать `Proxy-Authorization` origin-серверу, ограничить redirect destinations и схемы, а также не пересылать credentials при смене доверенной зоны. Повторить offline probe на исправленной версии и проверить штатные HTTP-интеграции. Не выполнять внешнюю передачу заголовков.

## 7. Материалы для отчётной документации

Сохранить фактическую версию, offline request/response, dummy header, JSON-результаты loopback harness для обеих версий, результаты поиска call paths, advisory, diff dependency constraints и вывод ретеста.

> В Blackbox был исследован [реальный HTTP flow/лабораторный endpoint]. Whitebox-анализ установил [фактический call path]. Offline probe показал [результат] без сетевого запроса; отдельный loopback harness показал [результат получения заголовка локальным sink]. Применимость CVE к бизнес-функции оценена как [подтверждена/не подтверждена].

## полный паспорт тест-кейса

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

## Приложение A. Разбор команд и пределы подтверждения

curl -sS -i показывает headers/body. Далее проследите исходящий HTTP call path, версию Requests, настройки proxy и контролируемость redirect. Наличие Requests в requirements не доказывает достижимость уязвимого сценария. Текущий HTTP endpoint подготавливает redirected request локально: он не открывает socket. Поэтому proxy_authorization_prepared подтверждает только состояние объекта в памяти. Не называйте offline endpoint сетевой утечкой: он не открывает socket. Отдельный `lab07_proxy_auth_harness.py` доказывает передачу фиктивного заголовка локальному HTTPS sink на loopback, но не достижимость цепочки из пользовательского workflow Playlist Bridge.


### A.1 Команда запуска offline probe

    curl -sS -i -b reader.cookies -X POST http://127.0.0.1:8001/_lab/cve/requests-redirect/

-b прикрепляет cookie jar тестового пользователя; -X POST задаёт метод; -i показывает заголовки и тело; -sS скрывает progress meter и сохраняет ошибки. Текущий endpoint подготавливает redirected request в памяти и не открывает сетевое соединение. Поэтому `proxy_authorization_prepared` подтверждает только наличие заголовка в объекте запроса; этот endpoint остаётся `offline-component`. Отдельный `lab07_proxy_auth_harness.py` проверяет, получает ли локальный HTTPS sink синтетический заголовок через loopback-соединение. Результат harness подтверждает сетевое поведение Requests в контролируемом тесте, но не доказывает достижимость этой цепочки из бизнес-функции приложения.


### A.2 Точный offline probe и граница доказательства

```bash
curl -sS -i -b reader.cookies -X POST http://127.0.0.1:8001/_lab/cve/requests-redirect/
```

`-X POST` обязателен: обработчик ограничен `require_POST`; `-b reader.cookies` выполняет login prerequisite; `-i` показывает заголовки и JSON; `-sS` убирает progress, сохраняя ошибки. Ожидается HTTP 200, версия Requests 2.30.0, destination `https://lab-destination.invalid/collect` и `proxy_authorization_prepared: true`. `captured_header` содержит только синтетические dummy credentials из исходника. Endpoint вызывает `Session.resolve_redirects(..., yield_requests=True)` и не открывает socket: это доказательство заголовка в PreparedRequest, а не получения заголовка удалённым сервером и не эксплуатация через пользовательский workflow Playlist Bridge.


### A.3 Подготовка loopback harness в Kali, запуск двух версий и очистка

Harness находится в репозитории. Если рабочая копия проекта доступна Kali через общую папку, перейдите в неё и пропустите clone. Иначе получите отдельную копию только ветки broken:

```bash
sudo apt update
sudo apt install -y git python3-venv openssl
git clone --depth 1 --branch broken https://github.com/pohib/playlist-bridge.git playlist-bridge-lab
cd playlist-bridge-lab
```

Установите зависимости в отдельные виртуальные окружения, чтобы не менять системный Python и не смешивать уязвимую и исправленную версии:

```bash
python3 -m venv .venv-lab07-vulnerable
. .venv-lab07-vulnerable/bin/activate
python -m pip install --upgrade pip
python -m pip install 'requests==2.30.0'
python -c "import requests; print('Requests:', requests.__version__)"
python scripts/security/lab07_proxy_auth_harness.py --expect leak
deactivate

python3 -m venv .venv-lab07-fixed
. .venv-lab07-fixed/bin/activate
python -m pip install --upgrade pip
python -m pip install 'requests==2.31.0'
python -c "import requests; print('Requests:', requests.__version__)"
python scripts/security/lab07_proxy_auth_harness.py --expect blocked
deactivate
```

Ожидается, что первая версия вернёт JSON с requests_version 2.30.0, origin_received_proxy_authorization=true и external_network_used=false; вторая — requests_version 2.31.0, origin_received_proxy_authorization=false и external_network_used=false. Harness сам создаёт временный сертификат и локальные HTTP CONNECT proxy/HTTPS origin, ограничивает CONNECT только loopback и использует фиктивные proxy credentials. Он не обращается к внешней сети. Не меняйте hostname/порт назначения и не используйте реальные proxy credentials.

После сохранения результатов удалите только созданные виртуальные окружения и checkout:

```bash
cd ..
rm -rf playlist-bridge-lab/.venv-lab07-vulnerable playlist-bridge-lab/.venv-lab07-fixed
# Выполняйте следующую строку только если clone был создан именно для этой LAB:
rm -rf playlist-bridge-lab
```

Если команды выполнялись внутри каталога playlist-bridge-lab, сначала перейдите в его родительский каталог; не удаляйте каталог, пока не убедитесь, что в нём нет собственных файлов. Эта проверка подтверждает поведение Requests на loopback, но не доказывает, что пользовательский workflow Playlist Bridge достигает атакуемой redirect-цепочки.


## Приложение B. CLI-разведка исходящих HTTP-вызовов и проверка Requests

```bash
export LAB_HOST='127.0.0.1'
export LAB_BASE="http://$LAB_HOST:8001"
nmap -n -Pn -sT -sV -p 8001 "$LAB_HOST"
whatweb -a 1 "$LAB_BASE/"
curl -sS "$LAB_BASE/" -o lab07-index.html
grep -Ein 'webhook|callback|proxy|http://|https://' lab07-index.html
python3 - <<'PY'
import requests
print("Kali Requests:", requests.__version__)
PY
Run the version check in PowerShell on the Docker host, from the repository root (not in the separate Kali VM):

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import requests; print('Container Requests:', requests.__version__)"
```

This reports the dependency version used by the target container, not the Kali host.
curl -sS -i -b reader.cookies -X POST "$LAB_BASE/_lab/cve/requests-redirect/"
```

Первые команды собирают HTTP fingerprint и ссылки/формы, связанные с внешними интеграциями. На Whitebox-этапе проследите конкретный исходящий call path: использование Requests в зависимостях само по себе не доказывает достижимость CVE. Сравнивайте версии Kali и контейнера: первая команда Python показывает версию Kali, команда Docker — версию приложения. POST вызывает offline probe. Поле `proxy_authorization_prepared=true` подтверждает только наличие синтетического заголовка в PreparedRequest; сетевой запрос этот endpoint не отправляет.

Для сетевого доказательства используйте отдельный loopback harness из основного руководства: receiver должен слушать только localhost, credentials — фиктивные. В отчёте разделяйте upstream behavior, локальный harness и достижимость из бизнес-workflow. Не утверждайте утечку реальных proxy credentials. Retest — patched Requests и отсутствие заголовка в redirect request при сохранении штатного проксирования.
