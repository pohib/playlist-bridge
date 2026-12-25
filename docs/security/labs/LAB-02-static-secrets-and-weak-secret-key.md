# LAB-02 — Статические секреты и слабый SECRET_KEY

**Класс:** жёстко заданный криптографический ключ / CWE-321; CWE-798 применяется только к реально используемым hardcoded credentials  
**Порядок:** Blackbox → Whitebox → remediation → retest

## 1. Цель и критерии

Проверить, раскрывает ли приложение секреты через публично доступные ответы, клиентские ресурсы или ошибочную конфигурацию, а затем установить в Whitebox-этапе источник и область применения найденных значений. Наличие демонстрационного значения в лабораторном файле не равно доказанной утечке через внешний интерфейс.

## 2. Подготовка

**Общая подготовка Kali, запуск уязвимого overlay, synthetic accounts и cookie sessions:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md). Выполните разделы 1–4 перед аутентифицированными проверками; для анонимных LAB cookie jar не требуется.


Используйте только локальный vulnerable overlay, синтетические учётные записи и фиктивные токены. Запишите commit SHA, время, URL и конфигурацию запуска. Не используйте найденные значения для доступа к сторонним сервисам.

## 3. Blackbox — разведка публично доступных ресурсов из Kali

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

### 3.1 Инвентаризация клиентской поверхности

Начните с ссылок и подключённых ресурсов HTML, затем переходите к реально обнаруженным JS, JSON, source maps и API responses. Не считайте сам факт доступности главной страницы доказательством утечки секрета.

```bash
curl -sS "http://127.0.0.1:8001/" | grep -Eo '(href|src)="[^"]+"'
```

В отдельной Kali VM используйте только подтверждённый host-only адрес. Просмотрите DevTools → Network после обычного обхода сайта, входа тестовым пользователем и открытия доступных разделов; Burp HTTP history — необязательная альтернатива.

### 3.2 Инвентаризация доступных клиенту данных

1. Из HTML, ссылок, JS assets, source maps (если опубликованы), API responses и cookies собрать только те ресурсы, которые реально доступны клиенту.

   ```bash
   curl -sS -D /tmp/lab02-index.headers -o /tmp/lab02-index.html http://127.0.0.1:8001/
   grep -Eo '(href|src)="[^"]+"' /tmp/lab02-index.html | sort -u
   ```

   Первая команда сохраняет ответ и заголовки корневой страницы; вторая выводит только найденные ссылки и пути ресурсов. Сравните их с фактическим списком Network в DevTools.

2. Для каждого ресурса записать URL, источник обнаружения, Content-Type, статус, размер и роль, необходимую для доступа.

   ```bash
   curl -sS -D /tmp/lab02-app.headers -o /tmp/lab02-app.js 'http://127.0.0.1:8001/static/transfer/js/app.js?v=20261129-02'
   grep -iE '^(HTTP/|content-type:|content-length:|cache-control:)' /tmp/lab02-app.headers
   wc -c /tmp/lab02-app.js
   ```

   Используйте только URL, найденный на предыдущем шаге или в DevTools. Команды сохраняют response headers/body и показывают тип, размер и длину.

3. Использовать результаты проверки robots.txt и sitemap.xml из общего этапа Quickstart; повторно запрашивать их только при обнаружении новых связанных ресурсов. Проверить опубликованную документацию API. После пассивного обхода допускается низкоскоростной ffuf discovery на локальном стенде с common.txt, rate 5 и t 5; не запускать массовый recursive crawl.

   ```bash
   curl -sS -i http://127.0.0.1:8001/api/docs/
   curl -sS -i http://127.0.0.1:8001/api/v1/openapi.json
   ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt -u 'http://127.0.0.1:8001/FUZZ' -mc all -fc 404 -rate 5 -t 5
   ```

   Каждый найденный путь вручную подтвердите отдельным GET; ffuf не является подтверждением уязвимости.

4. Просмотреть обнаруженные JS/JSON/text ресурсы локальным grep по маркерам api_key, secret, token, client_secret, password. Не сканировать произвольные файлы за пределами опубликованной поверхности.

   ```bash
   grep -Eio 'api[_-]?key|secret|token|client[_-]?secret|password' /tmp/lab02-app.js | sort -u
   ```

   Команда выполняется только по сохранённому публичному ресурсу. Не публикуйте найденные значения; вывод используйте локально для перехода к проверке контекста.

5. Для каждого совпадения проверить контекст: публичный client ID/идентификатор не равен секретному credential. Значение не копировать в отчёт и не хешировать отдельно; сохранить только имя маркера, источник и длину.

   ```bash
   python3 - <<'PY'
   import re
   from pathlib import Path

   data = Path("/tmp/lab02-app.js").read_text(errors="replace")
   pattern = re.compile(
       r"(?i)(api[_-]?key|client[_-]?secret|secret[_-]?key|access[_-]?token|password)"
       r"\s*[:=]\s*['\"]([^'\"]+)['\"]"
   )
   for match in pattern.finditer(data):
       print(f"marker={match.group(1)} length={len(match.group(2))} value=REDACTED")
   PY
   ```

   Этот локальный фильтр показывает только имя маркера и длину. Не вычисляйте fingerprint/хеш от значения секрета и не сохраняйте само значение в evidence. Для целостности артефакта используйте SHA-256 всего файла.


### 3.3 Подтверждение утечки

Положительное Blackbox-доказательство — секретное значение фактически присутствует в HTTP-ответе, публичном статическом ресурсе или диагностической странице. Не пытаться применять найденные токены к внешним провайдерам. Если ничего не найдено, результат — «утечка через проверенные внешние поверхности не подтверждена»; конфигурационный риск SECRET_KEY проверяется отдельно на Whitebox-этапе.

### Командный сценарий: разведка публичной поверхности

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS http://127.0.0.1:8001/ | grep -Eo '(href|src)="[^"]+"'
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет GET запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl -sS -i http://127.0.0.1:8001/robots.txt` — Отправляет GET запрос на `http://127.0.0.1:8001/robots.txt`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl -sS -i http://127.0.0.1:8001/sitemap.xml` — Отправляет GET запрос на `http://127.0.0.1:8001/sitemap.xml`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl -sS http://127.0.0.1:8001/ | grep -Eo '(href|src)="[^"]+"'` — Отправляет GET запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter, но показывает сетевые ошибки.


В базовом шаблоне подключён конкретный JS: `/static/transfer/js/app.js?v=20261129-02`. Получите его без угадывания пути:

```bash
curl -sS -D lab02-app-js.headers -o lab02-app.js 'http://127.0.0.1:8001/static/transfer/js/app.js?v=20261129-02'
grep -Eio 'api[_-]?key|client[_-]?secret|secret[_-]?key|access[_-]?token|password' lab02-app.js | sort -u
sha256sum lab02-app.js
```

**Пояснение каждой команды:**

- `curl -sS -D lab02-app-js.headers -o lab02-app.js 'http://127.0.0.1:8001/static/transfer/js/app.js?v=20261129-02'` — Отправляет GET запрос на `http://127.0.0.1:8001/static/transfer/js/app.js?v=20261129-02`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-D` сохраняет response headers в указанный файл; `-o` сохраняет response body в указанный файл.
- `grep -Eio 'api[_-]?key|client[_-]?secret|secret[_-]?key|access[_-]?token|password' lab02-app.js | sort -u` — `grep` выводит только совпавшие имена маркеров без строк с возможными значениями; `-E` включает расширенное регулярное выражение, `-i` игнорирует регистр, `-o` выводит только совпавшую подстроку; `sort -u` удаляет повторы.
- `sha256sum lab02-app.js` — `sha256sum` вычисляет SHA-256 перечисленных файлов, чтобы связать доказательства с паспортом тест-кейса.


Совпадение имени поля — только повод проверить контекст. Не выводите и не копируйте секрет в отчёт; публичный client ID не равен client secret.


### 3.4 Эксплуатация уязвимости в Blackbox

Проверьте фактически опубликованный JavaScript на наличие синтетического маркера секрета. Само совпадение слова `secret` не является доказательством; значение не используйте для входа в сторонние сервисы.

```bash
curl -sS -D lab02-exploit.headers -o lab02-public.js 'http://127.0.0.1:8001/static/transfer/js/app.js?v=20261129-02'
grep -Eio 'LAB[_-]?SECRET|secret[_-]?key|client[_-]?secret|access[_-]?token|api[_-]?key' lab02-public.js | sort -u || true
python3 - <<'PY'
import re
from pathlib import Path
body = Path("lab02-public.js").read_text(errors="replace")
for match in re.finditer(r'(?i)(secret|token|api[_-]?key)\s*[:=]\s*["\x27]([^"\x27]+)', body):
    print("marker=", match.group(1), "length=", len(match.group(2)), "value=REDACTED")
PY
```

Если публичный ресурс не содержит действующего синтетического credential, эксплуатация утечки через Blackbox не подтверждена. Слабый Django SECRET_KEY, который не раскрывается HTTP-ответом, фиксируется как Whitebox-конфигурационный дефект; не выдавайте его за удалённо эксплуатируемую утечку. Не пытайтесь подделывать сессии реальных пользователей.

## 4. Whitebox — проверка источника

1. Изучите config/settings_vulnerable.py, базовые settings, Docker Compose и список переменных окружения:

   ```bash
   rg -l 'SECRET_KEY|DEBUG|ALLOWED_HOSTS|env_file|environment:' config/settings.py config/settings_vulnerable.py compose.yaml compose.vulnerable.yaml
   ```

2. Определите, какие значения статически заданы, какие импортируются из окружения и какие реально используются. Команда показывает только имена файлов и переменных:

   ```bash
   rg -l 'SECRET_KEY|CLIENT_SECRET|API_KEY|ACCESS_TOKEN|PASSWORD|os\.environ|env\(' config transfer
   ```

3. Проверьте эффективный SECRET_KEY, DEBUG, OAuth/client secrets и демонстрационные внутренние токены, не печатая значения:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"
   ```

4. Выполните поиск по репозиторию и истории изменений; отличайте тестовые placeholders от рабочих credentials. Не выводите diff с секретными значениями:

   ```bash
   git grep -l -I -E 'SECRET_KEY|CLIENT_SECRET|API_KEY|ACCESS_TOKEN|PASSWORD' -- ':!*.lock'
   git log --all --oneline -S 'SECRET_KEY' -- config transfer compose.yaml
   ```

5. Проследите использование каждого значения: Django signing/session, API-клиент, внутренний сервис или неиспользуемый demo constant. Поиск по идентификаторам использования ограничьте именами файлов и безопасными call sites:

   ```bash
   rg -l 'settings\.SECRET_KEY|SECRET_KEY\s*=|CLIENT_SECRET|API_KEY|ACCESS_TOKEN' config transfer --glob '*.py' --glob '*.yaml' --glob '*.toml'
   ```

6. Запустите специализированный AST-сканер для hard-coded Python settings. Он проверяет только строковые литералы в назначенных Python-файлах, выводит имя настройки, путь, строку и длину; само значение и его хеш не выводятся. Он не подтверждает runtime provenance, generated weak keys или наличие секрета в публичном HTTP-ответе:

   ```bash
   python3 scripts/security/lab02_secret_config_check.py --root . --sarif /tmp/lab02-config.sarif --summary /tmp/lab02-config.json --require-lab02
   ```

   Для LAB-02 в vulnerable checkout ожидаются находки SECRET_KEY и DEMO_INTERNAL_API_TOKEN. Просмотрите JSON/SARIF только как метаданные; не добавляйте содержимое конфигурационных файлов в отчёт.
   
7. Не копируйте значение секрета в отчёт и не включайте его в вывод команды. Для проверки отсутствия случайного вывода используйте маскированный список совпадений, а не cat/print полного файла:

   ```bash
   git grep -n -I -E 'SECRET_KEY|CLIENT_SECRET|API_KEY|ACCESS_TOKEN|PASSWORD' -- ':!*.lock' | sed -E 's/(:[0-9]+:).*/\1<REDACTED>/'
   ```

Команда для безопасной проверки наличия/длины ключа:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY))"
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY))"` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `exec` запускает команду в работающем контейнере.


### Командный сценарий: Whitebox-поиск и эффективная конфигурация

```powershell
git branch --show-current
git grep -n -I -E 'SECRET_KEY|API_KEY|CLIENT_SECRET|ACCESS_TOKEN|PASSWORD' -- ':!*.lock' | ForEach-Object { $_ -replace '(:[0-9]+):.*', '$1:<REDACTED>' }
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"
```

**Пояснение каждой команды:**

- `git branch --show-current` — `git branch --show-current` выводит текущую ветку; для лабораторного прогона ожидается `broken`.
- `git grep -n -I -E 'SECRET_KEY|API_KEY|CLIENT_SECRET|ACCESS_TOKEN|PASSWORD' -- ':!*.lock' | ForEach-Object { $_ -replace '(:[0-9]+):.*', '$1:<REDACTED>' }` — `git grep` ищет шаблон только в отслеживаемых Git файлах; исключения после `--` ограничивают типы файлов.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `exec` запускает команду в работающем контейнере.


Первая команда должна показать `broken`. Git grep ищет tracked-файлы, PowerShell маскирует совпавшее содержимое, Django shell показывает наличие/длину ключа без раскрытия значения.


## 5. Эксплуатационный сценарий и влияние

Для слабого/известного SECRET_KEY фиксируйте факт слабости и подтверждённые места использования. Не генерируйте поддельные сессии, не подделывайте подписи и не выдавайте потенциальную возможность за состоявшийся захват учётной записи.

Для hardcoded credential подтвердите, что значение является секретом и что оно достижимо атакующему в проверенных условиях. Используйте фиктивные credentials стенда; не обращайтесь к внешнему API.

## 6. Оценка риска

- **CWE-321:** Use of Hard-coded Cryptographic Key — применимо к статически заданному Django SECRET_KEY.
- **CWE-798:** Use of Hard-coded Credentials — только если обнаруженное значение является credential, реально используется приложением и его hardcoding подтверждён.
- Неиспользуемые demo constants и фиктивные OAuth placeholders не считать самостоятельной эксплуатационной находкой.
- Укажите экспозицию: публичный ответ, клиентский bundle, репозиторий, образ или только внутренняя конфигурация.
- Укажите последствия только для реально используемых значений.

## 7. Рекомендации по устранению уязвимости и ретест

1. Перенести секреты из исходного кода в переменные окружения/secret manager. После настройки проверьте, что приложение читает только имена переменных и не содержит статического значения:

   ```bash
   rg -l 'SECRET_KEY|CLIENT_SECRET|API_KEY|ACCESS_TOKEN' config/settings.py config/settings_vulnerable.py compose.yaml compose.vulnerable.yaml
   ```

2. Сгенерировать криптографически стойкий новый SECRET_KEY. Команда сохраняет его в локальный файл с правами владельца и не выводит значение в терминал; перенесите содержимое в утверждённый secret store вручную:

   ```bash
   umask 077
   python3 -c 'import secrets; print(secrets.token_urlsafe(64))' > /tmp/lab02-new-secret-key.txt
   test -s /tmp/lab02-new-secret-key.txt
   wc -c /tmp/lab02-new-secret-key.txt
   ```

3. Ротировать все реально раскрытые credentials у соответствующих поставщиков; удаление из текущего файла не отменяет утечку из Git history. Это действие выполняется в панели управления соответствующего поставщика: отозвать старый credential и создать новый; не проверяйте его вызовами к внешнему API.

4. Проверить, что секреты отсутствуют в клиентских ресурсах и HTTP-ответах. Повторно скачайте только найденный публичный asset и проверьте маркеры без печати значений:

   ```bash
   curl -sS -o /tmp/lab02-fixed-app.js 'http://127.0.0.1:8000/static/transfer/js/app.js?v=20261129-02'
   python3 - <<'PY'
   import re
   from pathlib import Path
   data = Path("/tmp/lab02-fixed-app.js").read_text(errors="replace")
   markers = re.findall(r"(?i)(api[_-]?key|client[_-]?secret|secret[_-]?key|access[_-]?token|password)", data)
   print("SENSITIVE_MARKER_COUNT=", len(markers))
   PY
   ```

5. Проверить эффективную конфигурацию внутри контейнера, не печатая значения:

   ```bash
   docker compose -f compose.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"
   ```

6. Повторить Blackbox-поиск и Whitebox-аудит; подтвердить, что старые значения отозваны. Повторите поиск только по тем публичным ресурсам, которые были обнаружены на этапе 3:

   ```bash
   curl -sS -i http://127.0.0.1:8000/
   curl -sS -o /tmp/lab02-fixed-app.js 'http://127.0.0.1:8000/static/transfer/js/app.js?v=20261129-02'
   rg -l 'SECRET_KEY|CLIENT_SECRET|API_KEY|ACCESS_TOKEN' config/settings.py compose.yaml
   ```

### Командный сценарий: retest после ротации секретов

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml down
docker compose -f compose.yaml up -d --build
curl.exe -sS -i http://127.0.0.1:8000/
curl.exe -sS -D lab02-app-js.headers -o lab02-app.js 'http://127.0.0.1:8000/static/transfer/js/app.js?v=20261129-02'
docker compose -f compose.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml down` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `down` останавливает и удаляет контейнеры этого Compose-проекта.
- `docker compose -f compose.yaml up -d --build` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `up` запускает сервисы; `--build` пересобирает образы; `-d` запускает в фоне.
- `curl.exe -sS -i http://127.0.0.1:8000/` — Отправляет GET запрос на `http://127.0.0.1:8000/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl.exe -sS -D lab02-app-js.headers -o lab02-app.js 'http://127.0.0.1:8000/static/transfer/js/app.js?v=20261129-02'` — Отправляет GET запрос на `http://127.0.0.1:8000/static/transfer/js/app.js?v=20261129-02`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-D` сохраняет response headers в указанный файл; `-o` сохраняет response body в указанный файл.
- `docker compose -f compose.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY)); print('DEBUG=', settings.DEBUG)"` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `exec` запускает команду в работающем контейнере.


Ожидается DEBUG=False, ключ поступает из environment/secret store, клиентский bundle не содержит серверных credentials. Все запросы ниже используют фиксированные пути, без интерактивного ввода и shell-переменных.


## 8. Материалы для отчётной документации

Таблица: тип значения; точка обнаружения; доступность; является ли секретом; место использования; потенциальное влияние; ротация; ретест.

> На Blackbox-этапе проверялись [поверхности]. Было обнаружено [фактическое наблюдение / ничего не обнаружено]. Whitebox-анализ конфигурации показал [источник и назначение значения]. После переноса/ротации [фактические изменения] повторная проверка подтвердила [результат].

## 9. Доказательства

Обезличенные HTTP-ответы, список проверенных ресурсов, только имя маркера и длина без значения и fingerprint, безопасный вывод эффективной конфигурации, diff исправления, подтверждение отзыва тестового credential.

## полный паспорт тест-кейса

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
sha256sum lab02-app-js.headers lab02-app.js
```

`sha256sum` вычисляет хэш каждого сохранённого HTTP-артефакта. В паспорт перенесите точные URL/методы из команд, ожидаемый результат — из критерия этого LAB, фактический — только из полученных ответов, а статус «подтверждено» ставьте лишь после положительного и отрицательного контроля. В «Доказательства» укажите имена файлов, SHA-256 и timestamp; cookie jars, пароли и секреты не прикладывайте. CVSS не выводите автоматически из CWE/CVE: до оценки фактического воздействия используйте NOT_SCORED.



Заполнить после фактического прогона; ожидаемые результаты не выдавать за полученные.

| Поле | Что фиксировать |
|---|---|
| ID / название | LAB-02 — Статические секреты и предсказуемый SECRET_KEY |
| Объект / версия | Playlist Bridge, broken, commit [SHA], конфигурация стенда [описание] |
| Этапы | Blackbox-разведка → гипотеза → Whitebox → исправление → retest |
| Точка входа / источник | [HTTP-ресурс, репозиторий, образ, конфигурация, контейнер] |
| CWE / CVE | CWE-321 для статического Django SECRET_KEY; CWE-798 — только для подтверждённых используемых credentials; CVE отсутствует |
| OWASP WSTG | WSTG v4.2: WSTG-INFO-05 (публичные HTML/JS ресурсы), WSTG-CONF-04 (доступные backup/unreferenced files); hardcoded settings проверяются отдельно на Whitebox, без искусственного WSTG ID. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | NOT_SCORED — статический анализ сам по себе не доказывает, что значение является действующим секретом или доступно атакующему; сначала подтвердить тип секрета, активность и возможность использования в стенде. |
| Тип секрета | [SECRET_KEY / интеграционный токен; значение не публиковать] |
| Предусловия / привилегии | [какой доступ необходим для чтения и подтверждения effective settings] |
| Разведка | [публичные ресурсы, доступные файлы, конфигурационные источники, baseline] |
| Гипотеза | [статическое значение реально используется приложением и доступно субъекту с указанными правами] |
| Инструменты и версии | [Git, Docker, shell, scanner и версии] |
| Шаги | [точные команды и проверка источника/effective settings] |
| Ожидаемый результат | [секретные значения не раскрываются публичными ответами; эффективные секреты задаются вне исходного кода; проверка не выводит сами значения] |
| Фактический результат | [тип секрета, источник, факт использования; без раскрытия значения] |
| Доказательства | [обезличенный вывод, имя маркера, длина, путь, timestamp, SHA-256 артефакта] |
| Статус | [подтверждено / частично / не подтверждено] |
| Whitebox-причина | [файл, настройка, механизм переопределения переменными окружения] |
| Влияние CIA | [последствия компрометации именно этого секрета] |
| Границы | [не считать доступным анониму без доказанного пути; не проверять реальные внешние credentials] |
| Риск | [вероятность, влияние, методика и обоснование] |
| Исправление | [secret store/env, ротация, удаление из history/image layers] |
| Retest / регрессия | [старое значение отсутствует, новое загружается, приложение и подпись работают] |
| Итог | [фактический вывод] |

**Шаблон описания результата:** «В LAB-02 проверено хранение [типа секрета]. Разведка выявила [фактический источник]. Whitebox подтвердил [использование/переопределение]. Доступность значения для нарушителя оценена отдельно: [права и путь]. Находка классифицирована как CWE-321 для статического SECRET_KEY; CWE-798 указывается только для подтверждённого hardcoded credential. После переноса и/или ротации [фактический retest]».

**Приложения:** E-01 карта источников; E-02 обезличенная метаинформация о совпадении; E-03 effective-settings без значения секрета; E-04 diff/commit; E-05 подтверждение ротации и retest. Указать дату, SHA-256 каждого артефакта и что он доказывает.

## Очистка локальных evidence-файлов

Удалите временные ответы и файл с новым тестовым SECRET_KEY после фиксации результата. Не удаляйте исходники или общие cookie jars:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt /tmp/lab02-index.headers /tmp/lab02-index.html /tmp/lab02-app.headers lab02-app-js.headers lab02-exploit.headers /tmp/lab02-new-secret-key.txt /tmp/lab02-app.js /tmp/lab02-fixed-app.js
```
