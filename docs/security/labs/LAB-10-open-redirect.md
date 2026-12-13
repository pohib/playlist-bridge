# LAB-10 — Open Redirect через параметр next (CWE-601)

Blackbox сначала обнаруживает навигационные переходы и redirect-параметры через UI, HTTP history и ограниченный content discovery. Точный адрес лабораторного обработчика приводится после discovery.  
**Тип:** намеренно добавленный дефект для изолированной ветки broken.  
**CVE:** отсутствует; это не уязвимость сторонней библиотеки.

## 1. Цель и гипотеза

Проверить, перенаправляет ли endpoint браузер на произвольный внешний адрес, заданный пользователем. Гипотеза: сервер без проверки назначения передаёт значение next в HTTP Location.

Open Redirect не является SSRF: сервер не запрашивает указанный адрес, а только возвращает браузеру ответ 302.

## 2. Область и безопасность

**Общая настройка vulnerable overlay:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md), разделы 1–2. Этот endpoint не требует аутентификации.

Работать только с локальным стендом http://127.0.0.1:8001. Использовать зарезервированный домен redirect-target.invalid или локальный адрес. Достаточно проверить заголовок Location; переходить на внешний ресурс не требуется. Не использовать реальные фишинговые домены и не отправлять ссылку третьим лицам.

## 3. Blackbox — разведка redirect-параметров из Kali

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

### 3.1 Обнаружение навигационных переходов

    curl -sS -i  "http://127.0.0.1:8001/"

Откройте сайт в браузере Kali с DevTools → Network; Burp Proxy — необязательная альтернатива. Пройдите вход/выход, переходы назад, callback, внешние интеграции и действия, возвращающие пользователя в приложение. В HTTP history ищите фактические query/body parameters с названиями next, return, redirect, continue, callback или аналогичными. Не считайте само имя параметра уязвимостью. CLI-команды для поиска опубликованных навигационных точек:

```bash
curl -sS -i "http://127.0.0.1:8001/"
curl -sS "http://127.0.0.1:8001/" | grep -Eo '(href|action)="[^"]+"' | sort -u
curl -sS "http://127.0.0.1:8001/api/v1/openapi.json" | jq -r '.paths | keys[] | select(test("redirect|callback|return|next"; "i"))'
test -r /usr/share/seclists/Discovery/Web-Content/common.txt
ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt -u "http://127.0.0.1:8001/FUZZ" -mc all -fc 404 -rate 5 -t 5
```

OpenAPI/HTML/ffuf формируют только кандидатов. Каждый путь подтвердите фактическим запросом браузера и curl -i; проверяйте redirect только после того, как установлены реальный method и параметр.

### 3.2 Baseline и контролируемая проверка

1. Для обнаруженного redirect workflow сохранить штатный запрос и ответ, включая Location. Для изолированного fixture baseline без параметра:

   ```bash
   curl -sS -D lab10-baseline.headers -o lab10-baseline.body http://127.0.0.1:8001/_lab/redirect/
   head -n 1 lab10-baseline.headers
   grep -i '^Location:' lab10-baseline.headers || true
   ```

   Используйте этот endpoint только после подтверждения его наличия через интерфейс/URL discovery; он является отдельным учебным маршрутом.

2. Повторить запрос без параметра и с относительным внутренним путём:

   ```bash
   curl -sS -D lab10-internal.headers -o lab10-internal.body --get --data-urlencode 'next=/accounts/login/' http://127.0.0.1:8001/_lab/redirect/
   head -n 1 lab10-internal.headers
   grep -i '^Location:' lab10-internal.headers || true
   ```

3. Изменить только значение обнаруженного параметра на безопасный адрес https://redirect-target.invalid/lab-proof и отправить запрос:

   ```bash
   curl -sS -D lab10-external.headers -o lab10-external.body --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8001/_lab/redirect/
   head -n 1 lab10-external.headers
   grep -i '^Location:' lab10-external.headers || true
   ```

   Не добавляйте -L: curl не должен переходить по Location.

4. Не открывать внешний адрес и не использовать реальные OAuth callback/домены. Для проверки убедитесь, что ответ не содержит автоматического перехода со стороны клиента; команда ниже выводит только Location и status:

   ```bash
   grep -iE '^(HTTP/|Location:)' lab10-external.headers
   ```

5. Сравнить status и Location с baseline. Если параметр не влияет на Location или внешний host нормализуется в allowlist, уязвимость не подтверждена:

   ```bash
   diff -u <(grep -iE '^(HTTP/|Location:)' lab10-baseline.headers) <(grep -iE '^(HTTP/|Location:)' lab10-external.headers) || true
   ```

6. Если UI не показывает подходящего параметра, проверить опубликованные HTML/JS/OpenAPI и выполнить ограниченный ffuf discovery только на http://127.0.0.1:8001; каждый кандидат подтвердить вручную:

   ```bash
   curl -sS http://127.0.0.1:8001/ | grep -Ein 'href=|action=|next=|return=|redirect=|continue='
   curl -sS -i http://127.0.0.1:8001/api/v1/openapi.json
   ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt -u 'http://127.0.0.1:8001/FUZZ' -mc all -fc 404 -rate 5 -t 5
   ```

   ffuf выдаёт кандидатов, но не подтверждает redirect. Не используйте -L ни в одном тестовом запросе.

### 3.3 Подтверждение

Положительное доказательство — сервер отвечает redirect status и Location указывает на внешний host, полностью контролируемый тестовым значением. Зафиксировать исходный и изменённый request/response. Не открывать target и не объявлять open redirect по одному отражённому параметру без фактического redirect response.

### Командный сценарий: разведка redirect-параметров

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS http://127.0.0.1:8001/ | grep -Ein 'href=|action=|next=|return=|redirect=|continue='
curl -sS -i http://127.0.0.1:8001/api/v1/openapi.json
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS http://127.0.0.1:8001/ | grep -Ein 'href=|action=|next=|return=|redirect=|continue='` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках.
- `curl -sS -i http://127.0.0.1:8001/api/v1/openapi.json` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/api/v1/openapi.json`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.


Fixture принимает GET-параметр `next` на `/_lab/redirect/`. Это изолированный учебный обработчик; не утверждайте, что он является реальным пользовательским workflow приложения.



### Командный сценарий: контролируемая проверка внешнего и внутреннего redirect

```bash
curl -sS -D lab10-redirect.headers -o lab10-redirect.body --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8001/_lab/redirect/
curl -sS -D - -o /dev/null --get --data-urlencode 'next=/accounts/login/' http://127.0.0.1:8001/_lab/redirect/
```

**Пояснение каждой команды:**

- `curl -sS -D lab10-redirect.headers -o lab10-redirect.body --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8001/_lab/redirect/` — Отправляет HTTP-запрос на `https://redirect-target.invalid/lab-proof`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-D` сохраняет headers в файл; `-o` сохраняет response body; `--data-urlencode` кодирует параметр; `--get` помещает параметры в query string.
- `curl -sS -D - -o /dev/null --get --data-urlencode 'next=/accounts/login/' http://127.0.0.1:8001/_lab/redirect/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/redirect/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-D` сохраняет headers в файл; `-o` сохраняет response body; `--data-urlencode` кодирует параметр; `--get` помещает параметры в query string; `-o` отбрасывает body, оставляя нужные headers.


Для внешнего значения ожидается HTTP 302 и `Location: https://redirect-target.invalid/lab-proof`; внутренний контроль должен вернуть `Location: /accounts/login/`. Не добавляйте `-L`: curl не должен переходить по внешнему адресу. Домен `.invalid` зарезервирован.

### 3.4 Эксплуатация уязвимости в Blackbox

Передайте контролируемый внешний URL и проверьте только HTTP status и Location. Ключ `-L` намеренно отсутствует: внешний адрес не открывается.

```bash
curl -sS -D lab10-exploit.headers -o /dev/null --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8001/_lab/redirect/
head -n 1 lab10-exploit.headers
grep -i '^Location: https://redirect-target.invalid/lab-proof' lab10-exploit.headers
```

HTTP 302 с внешним Location подтверждает open redirect. Домен `.invalid` зарезервирован для тестирования и не должен разрешаться; не переходите по нему и не проверяйте перенаправление на реальные внешние сайты.


## 4. Whitebox — первопричина

В PowerShell на хосте из корня checkout выполните поиск URLconf, redirect sink и безопасной проверки URL:

```powershell
rg -n "insecure_open_redirect|HttpResponseRedirect|safe_provider_source_url|redirect[(]|next" config transfer
```

**Пояснение каждой команды:**

- `rg -n "insecure_open_redirect|HttpResponseRedirect|safe_provider_source_url|redirect[(]|next" config transfer` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.


rg -n выводит файл и номер строки совпадения. Сопоставьте источник параметра next с вызовом redirect/HttpResponseRedirect и отдельно проверьте безопасную allowlist-логику safe_provider_source_url.

1. Проследить маршрут /_lab/redirect/ в config/vulnerable_urls.py:

   ```bash
   rg -n -C 4 'lab/redirect|insecure_open_redirect' config/vulnerable_urls.py
   ```

2. Проверить insecure_open_redirect в transfer/vulnerable_views.py:

   ```bash
   rg -n -A 35 'def insecure_open_redirect' transfer/vulnerable_views.py
   ```

3. Установить источник next и способ передачи в HttpResponseRedirect:

   ```bash
   rg -n -C 5 'request\.GET|get\("next"|HttpResponseRedirect|insecure_open_redirect' transfer/vulnerable_views.py
   ```

4. Зафиксировать отсутствие проверки схемы, hostname и allowlist. Команда находит проверки и их отсутствие оценивается по контексту функции:

   ```bash
   rg -n -C 4 'urlsplit|urlparse|allowed_hosts|allowlist|safe_provider_source_url|HttpResponseRedirect' transfer/vulnerable_views.py transfer
   ```

5. Сравнить с безопасными местами приложения, где URL источника проверяется через safe_provider_source_url. Не утверждать, что реальная бизнес-функция уязвима: LAB-10 — специально добавленный изолированный тестовый endpoint:

   ```bash
   rg -n -A 45 'def safe_provider_source_url|safe_provider_source_url\(' transfer
   ```

6. Подтвердить, что приложение не выполняет сетевой запрос к next; это redirect браузера, не SSRF. Команда ищет сетевые вызовы рядом с handler:

   ```bash
   rg -n -C 5 'insecure_open_redirect|requests\.|urllib|httpx|urlopen|HttpResponseRedirect' transfer/vulnerable_views.py
   ```

   Наличие HttpResponseRedirect означает ответ браузеру с Location; само по себе оно не означает, что сервер обращается к указанному адресу.

## 5. Предусловия

- Доступен локальный vulnerable Compose overlay.
- Аутентификация для endpoint не требуется.
- Атакующий может заставить пользователя открыть ссылку с параметром next.
- Тестовый клиент не переходит на внешний ресурс.

## 6. Оценка и классификация

- **CWE-601:** URL Redirection to Untrusted Site (Open Redirect).
- **CVE:** отсутствует.
- **Предполагаемое влияние:** использование доверенного домена приложения в ссылке, ведущей на неподтверждённый ресурс; возможное содействие фишингу.
- **CIA:** прямое воздействие обычно ограничено; влияние зависит от применения redirect в OAuth, сбросе пароля и других чувствительных потоках.
- **Ограничение:** не заявлять кражу учётных данных, обход OAuth или компрометацию сессии без отдельного подтверждения.
- **CVSS:** рассчитывать по фактической модели угроз и выбранной версии CVSS; не назначать score только по CWE.

## 7. Рекомендации по устранению уязвимости и retest

Предпочитать именованные Django URL и относительные пути. Если внешние адреса нужны, разбирать URL и проверять схему и host по строгому allowlist; запрещать protocol-relative URL, неожиданные схемы и неоднозначную нормализацию. Не полагаться только на проверку строкового префикса.

Повторить исходный запрос с внешним next. Ожидается отказ 400/403 либо безопасный redirect на разрешённый адрес. Проверить относительный разрешённый путь и варианты //host, https://host, javascript: и URL с userinfo; не переходить по ним. Убедиться, что штатные внутренние переходы продолжают работать.

### Командный сценарий: retest защищённого профиля

```powershell
curl.exe -sS -D - -o NUL --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8000/_lab/redirect/
```

**Пояснение каждой команды:**

- `curl.exe -sS -D - -o NUL --get --data-urlencode 'next=https://redirect-target.invalid/lab-proof' http://127.0.0.1:8000/_lab/redirect/` — Отправляет HTTP-запрос на `https://redirect-target.invalid/lab-proof`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-D` сохраняет headers в файл; `-o` сохраняет response body; `--data-urlencode` кодирует параметр; `--get` помещает параметры в query string; `-o` отбрасывает body, оставляя нужные headers.


HTTP 404 означает, что учебный handler не опубликован в защищённом URLconf. Это не доказывает отсутствие open redirect в других бизнес-маршрутах; каждый такой маршрут должен проверяться отдельным тестом. Не вводите путь вручную и не подставляйте неизвестный endpoint.


## 8. Автоматизированная проверка

~~~powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabOpenRedirectTests
~~~

В текущем vulnerable-варианте тест подтверждает отражение внешнего адреса в Location и HTTP 400 при отсутствии next. После исправления assertions должны проверять отказ или безопасный fallback.

## 9. Материалы для отчётной документации

Сохранить baseline request/response, запрос с контролируемым внешним URL, заголовок Location, результат проверки относительного пути, фрагмент view и URLconf, diff исправления, тестовый вывод и retest. Внешний ресурс не открывать.

> На этапе Blackbox в LAB-10 был отправлен GET-запрос с контролируемым параметром next. Сервер вернул [статус] и заголовок Location со значением [фактический URL]. Whitebox-анализ установил, что значение параметра без проверки передавалось в HttpResponseRedirect. Результат классифицирован как CWE-601. Сетевой запрос со стороны сервера не выполнялся; SSRF не заявляется. После исправления внешний адрес [фактический результат], а разрешённый внутренний переход [фактический результат].

## Полный паспорт тест-кейса

### Сбор данных и заполнение паспорта по фактическому прогону

На Docker-хосте из корня checkout выполните:

```powershell
git branch --show-current
git rev-parse HEAD
Get-Date -Format o
docker compose -f compose.yaml -f compose.vulnerable.yaml ps
```

`git branch --show-current` фиксирует ветку (ожидается `broken`); `git rev-parse HEAD` даёт commit SHA для поля «Объект / версия»; `Get-Date -Format o` фиксирует дату/часовой пояс; `docker compose ... ps` подтверждает состояние сервисов. В Kali из каталога с доказательствами выполните:

```bash
sha256sum lab10-redirect.headers lab10-redirect.body
```

`sha256sum` вычисляет хэш каждого сохранённого HTTP-артефакта. В паспорт перенесите точные URL/методы из команд, ожидаемый результат — из критерия этого LAB, фактический — только из полученных ответов, а статус «подтверждено» ставьте лишь после положительного и отрицательного контроля. В «Доказательства» укажите имена файлов, SHA-256 и timestamp; cookie jars, пароли и секреты не прикладывайте. CVSS не выводите автоматически из CWE/CVE: до оценки фактического воздействия используйте NOT_SCORED.



| Поле | Что фиксировать |
|---|---|
| ID / название | LAB-10 — Open Redirect через параметр next |
| Объект / версия | Playlist Bridge, broken, commit [SHA], локальный Compose |
| Методика | Blackbox → Whitebox → remediation → retest |
| CWE / CVE | CWE-601 / CVE отсутствует |
| OWASP WSTG | Прямое соответствие тесту WSTG v4.2 не назначено: сценарий проверяет server-side HTTP Location через HttpResponseRedirect. Не подменять его тестом client-side URL redirect и не использовать неподтверждённый ID. При обновлении методики сверить актуальный каталог WSTG и зафиксировать редакцию. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | NOT_SCORED — оценка зависит от контекста применения redirect (например, чувствительный callback или только навигационная ссылка); в текущем изолированном LAB подтверждён только внешний Location. |
| Точка входа | GET /_lab/redirect/, параметр next |
| Актив / пользователь | [доверенный домен приложения, пользователь браузера] |
| Предусловия / привилегии | Локальный стенд; аутентификация не требуется; пользователь открывает ссылку |
| Инструменты и версии | [curl/Burp/DevTools и версии] |
| Разведка | [redirect-поверхности, baseline, наблюдения] |
| Гипотеза | [пользовательский URL без проверки становится Location] |
| Шаги | [точные запросы и параметры] |
| Контрольный тест | [отсутствующий параметр и разрешённый относительный путь] |
| Ожидаемый результат | [HTTP 302 и отражение контролируемого host в Location] |
| Фактический результат | [статус, Location, timestamp] |
| Доказательство | [E-01, request/response, SHA-256] |
| Статус | [подтверждено / не подтверждено] |
| Whitebox-причина | [файл, функция, отсутствие allowlist] |
| Влияние CIA | [обоснованное влияние; не преувеличивать] |
| Границы | Redirect браузера, не SSRF; не заявлять фишинг/OAuth compromise без проверки |
| Исправление | Относительные URL или строгий allowlist схемы/host |
| Retest | [внешний URL отклонён/перенаправлен безопасно; внутренний путь работает] |
| Регрессия | [штатные внутренние переходы] |
| Итог | [фактическое заключение] |

**Шаблон описания результата:** «В рамках LAB-10 проверена обработка параметра перенаправления next. Blackbox-запрос [значение] привёл к ответу [результат]. Whitebox-анализ показал [первопричина]. Уязвимость классифицирована как CWE-601. После изменения [исправление] повторная проверка показала [результат]. Доказательства: [E-01…E-n]».

**Реестр доказательств:** E-01 baseline; E-02 redirect request/response; E-03 Whitebox call chain; E-04 diff/commit; E-05 retest. Для каждого указать дату, SHA-256 и назначение.

## Очистка локальных evidence-файлов

Удалите сохранённые заголовки и discovery wordlists. Redirect PoC не создаёт серверных объектов; общий cookie jar не требуется удалять:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt lab10-baseline.headers lab10-internal.headers lab10-external.headers lab10-redirect.headers lab10-exploit.headers
```
