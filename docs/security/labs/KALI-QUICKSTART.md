# Kali Quickstart для LAB-01…LAB-14

Общий этап подготовки. Он не заменяет профильный гайд: после настройки стенда вернитесь к конкретной LAB.

## 0. Инструменты Kali

Если нужные CLI-инструменты отсутствуют, установите их один раз:

```bash
sudo apt update
sudo apt install -y nmap whatweb curl ffuf nikto seclists sqlmap python3-requests jq
```

`apt update` обновляет индекс пакетов; `apt install` устанавливает перечисленные пакеты; `-y` автоматически подтверждает установку. `sqlmap` нужен для LAB-08, `python3-requests` — для повторяемых HTTP-сценариев и LAB-07, `jq` — для выборочного просмотра JSON. Burp Suite и OWASP ZAP — необязательные GUI-инструменты; базовые сценарии выполняются через CLI, браузерные DevTools и curl.

## 1. Границы и схема

- Цель — только собственный Playlist Bridge на ветке `broken`, запущенный через `compose.yaml` + `compose.vulnerable.yaml`.
- Порт vulnerable overlay — TCP 8001; базовый защищённый Compose использует 8000.
- По умолчанию порт 8001 привязан к `127.0.0.1`. Если Kali находится в отдельной VM, используйте только host-only интерфейс хоста. Не включайте Bridged и не публикуйте порт в WAN/Интернет.
- Не запускайте Quick Tunnel, Cloudflare Tunnel или другой публичный туннель.
- В командах ниже `127.0.0.1` — адрес, который видит Kali. Для отдельной VM замените его на заранее проверенный host-only IPv4 хоста.

## 2. Запуск Compose на хосте (PowerShell)

В корне checkout ветки `broken` проверьте, что есть локальный `.env`. Если файла ещё нет, создайте его из шаблона; задайте уникальные значения `DJANGO_SECRET_KEY` и `POSTGRES_PASSWORD`. Не перезаписывайте существующий .env.

```powershell
git branch --show-current
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

`git branch --show-current` выводит активную ветку: продолжайте только при значении `broken`. `Test-Path .env` проверяет наличие файла, `Copy-Item` копирует шаблон только при его отсутствии, а `notepad .env` открывает файл для редактирования. Сохраните изменения и закройте редактор.

Для запуска на том же компьютере оставьте `LAB_BIND_ADDRESS=127.0.0.1`. Если Kali находится в отдельной VM, укажите host-only IPv4 хоста в двух переменных `.env`: `LAB_BIND_ADDRESS=<HOST_ONLY_IP>` и `DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost,<HOST_ONLY_IP>`. Иначе Django может отклонить запрос из-за проверки Host. Разрешите входящий TCP 8001 только на host-only интерфейсе в локальном firewall; не добавляйте публичный/WAN IP.

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml config --quiet
docker compose -f compose.yaml -f compose.vulnerable.yaml up -d --build
docker compose -f compose.yaml -f compose.vulnerable.yaml ps
curl.exe -i http://127.0.0.1:8001/healthz/
```

`-f` объединяет файлы в указанном порядке; второй файл накладывает лабораторные настройки. `config --quiet` проверяет итоговую Compose-конфигурацию; `up -d --build` собирает образы и запускает сервисы в фоне; `ps` показывает их состояние. Health endpoint должен вернуть HTTP 200. Если порт не слушает или сервис unhealthy, остановитесь и проверьте `docker compose -f compose.yaml -f compose.vulnerable.yaml logs --tail=100 web proxy`.

## 3. Синтетические аккаунты и данные

Bootstrap создаёт/обновляет только фиксированные лабораторные аккаунты и два synthetic playlists. Он нужен для LAB-04 и LAB-08 и предоставляет тестовые роли для аутентифицированных LAB. При каждом запуске скрипт сбрасывает пароль этих специальных аккаунтов; не используйте их для других целей.

Сгенерируйте временный пароль в текущем окне PowerShell:

```powershell
$env:DAST_PASSWORD = python -c "import secrets; print(secrets.token_urlsafe(24))"
Write-Host "Временный пароль (скопируйте в Kali): $env:DAST_PASSWORD"
```

`python -c` выполняет Python-код из аргумента командной строки; `secrets.token_urlsafe(24)` создаёт случайный URL-safe пароль; `$env:DAST_PASSWORD` хранит его в текущем процессе PowerShell; `Write-Host` выводит значение для переноса в Kali. Не сохраняйте этот пароль в файл проекта или Git.

Затем выполните bootstrap:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec -T -e "DAST_PASSWORD=$env:DAST_PASSWORD" web python scripts/security/broken_lab_dast_bootstrap.py
Remove-Item Env:DAST_PASSWORD
```

`exec` запускает команду внутри работающего контейнера `web`; `-T` отключает псевдотерминал, а `-e` передаёт переменную только процессу bootstrap. После копирования пароля в Kali `Remove-Item Env:DAST_PASSWORD` очищает временную переменную из текущего PowerShell.

| Username | Роль | Synthetic data |
|---|---|---|
| `lab_dast_owner` | Обычный пользователь | Плейлист `30000000-0000-4000-8000-000000000001` |
| `lab_dast_reader` | Обычный пользователь | Плейлист `40000000-0000-4000-8000-000000000002` |
| `lab_dast_staff` | Staff, не superuser | Субъект для сравнения привилегий |

У всех трёх аккаунтов общий временный пароль, значение которого хранится в переменной `DAST_PASSWORD` на хосте. Bootstrap создаёт профили и синтетические плейлисты/треки. Фиксированные UUID действительны только для этой тестовой базы; не используйте их в production или другой базе.

## 4. Отдельные cookie-сессии в Kali

Откройте терминал Kali. Для отдельной VM замените loopback на host-only IPv4 хоста. Введите временный пароль, созданный на хосте. Сессии разных ролей должны храниться в разных cookie jars.

```bash
read -rsp 'Временный DAST_PASSWORD: ' LAB_PASSWORD
printf '\n'
curl -sS -c owner.cookies http://127.0.0.1:8001/accounts/login/ >/dev/null
curl -sS -i -b owner.cookies -c owner.cookies \
  --data-urlencode 'username=lab_dast_owner' \
  --data-urlencode "password=$LAB_PASSWORD" \
  http://127.0.0.1:8001/accounts/login/
curl -sS -c reader.cookies http://127.0.0.1:8001/accounts/login/ >/dev/null
curl -sS -i -b reader.cookies -c reader.cookies \
  --data-urlencode 'username=lab_dast_reader' \
  --data-urlencode "password=$LAB_PASSWORD" \
  http://127.0.0.1:8001/accounts/login/
curl -sS -c staff.cookies http://127.0.0.1:8001/accounts/login/ >/dev/null
curl -sS -i -b staff.cookies -c staff.cookies \
  --data-urlencode 'username=lab_dast_staff' \
  --data-urlencode "password=$LAB_PASSWORD" \
  http://127.0.0.1:8001/accounts/login/
unset LAB_PASSWORD
```

`read -r` считывает ввод без обработки backslash escapes, `-s` отключает отображение вводимого пароля, `-p` задаёт приглашение; `printf '\n'` переводит курсор на новую строку. `unset` удаляет пароль из переменных текущей shell. `-c FILE` сохраняет cookies в jar, `-b FILE` отправляет cookies, `--data-urlencode` кодирует поля формы. Первый GET получает начальную cookie; POST отправляет форму входа. В vulnerable overlay CSRF middleware отключён, поэтому login POST в этом изолированном сценарии не требует CSRF-токена. Каждый POST должен вернуть redirect (HTTP 302). Если статус другой — не продолжайте тест с этой сессией: проверьте пароль и ответ login. Не добавляйте `-L`, пока не проверили Location.

Cookie jars содержат действующие session IDs. Не добавляйте cookie jars в коммиты, не прикладывайте их к отчёту и удалите после завершения:

```bash
rm -f owner.cookies reader.cookies staff.cookies
```

`rm -f` удаляет перечисленные файлы без дополнительного подтверждения; выполняйте команду только в каталоге, где созданы эти три cookie jar.

## 5. Общая первичная разведка для всех LAB

Выполняется один раз после запуска vulnerable overlay и до профильных LAB. Команды проверяют только loopback/host-only адрес и порт 8001. Если Nmap/WhatWeb уже запускались в рамках текущего прогона, не повторяйте их без изменения стенда.

```bash
nmap -n -Pn -sT -sV -p 8001 127.0.0.1
whatweb -a 1 http://127.0.0.1:8001/
curl -sS -i http://127.0.0.1:8001/robots.txt
curl -sS -i http://127.0.0.1:8001/sitemap.xml
```

- `nmap -n` отключает DNS resolution; `-Pn` пропускает host discovery, так как цель — локальный контейнерный порт; `-sT` выполняет TCP connect scan; `-sV` определяет HTTP service; `-p 8001` ограничивает проверку одним портом.
- `whatweb -a 1` выполняет низкоинтенсивную идентификацию HTTP-технологий.
- `curl -sS -i` запрашивает robots.txt и sitemap.xml, показывает HTTP status и headers. Ответ 404 допустим и сам по себе не является уязвимостью; анализируйте найденные ссылки только как подсказки для дальнейшего ручного обхода.

Сохраните короткий baseline в рабочем протоколе: дата, адрес стенда, HTTP status, обнаруженные технологии. Не сохраняйте cookies, токены или секреты. Профильные LAB должны содержать только запросы, специфичные для соответствующей уязвимости.
## 6. Выбор инструмента: CLI-first, GUI по необходимости

Burp Suite не является обязательной зависимостью ни одного LAB. Сначала используйте команды из профильного гайда и браузерные DevTools → Network. Burp Repeater подходит как альтернативный интерфейс для повторения HTTP-запроса, а ZAP — для дополнительного spider/passive scan. Отсутствие этих GUI-продуктов не должно блокировать ручное воспроизведение.

| LAB | Основной способ из Kali | Дополнительный инструмент |
|---|---|---|
| LAB-01 | `nmap`, `whatweb`, `curl` для fingerprint и диагностического ответа | DevTools; Burp/ZAP по желанию |
| LAB-02 | `curl`, ограниченный `ffuf`; `git grep` на whitebox checkout с маскированием значений | DevTools; Burp/ZAP по желанию |
| LAB-03 | `curl` с отдельной cookie-сессией; DevTools для проверки браузерной отправки cookie | Burp Repeater — необязательная альтернатива replay |
| LAB-04 | `curl -b` с owner/reader cookie jars; при необходимости Python `requests` | Burp Repeater — необязательная альтернатива |
| LAB-05 | `curl --data-urlencode` с фиксированным benign marker | Python `requests` для повторяемого запроса |
| LAB-06 | Python для генерации benign payload, `curl -F` для multipart upload | Burp Repeater — необязательная альтернатива multipart replay |
| LAB-07 | Python `requests` и отдельный loopback harness | Burp — необязательная альтернатива для изучения HTTP workflow |
| LAB-08 | `curl` baseline/negative control и ограниченный `sqlmap` | Burp Repeater — необязательная альтернатива ручной проверки параметра |
| LAB-09 | `curl -F` для multipart и проверки metadata-only acceptance | DevTools; Burp Repeater — необязательная альтернатива |
| LAB-10 | `curl -D -` для `Location`, без `-L` | DevTools; Burp Repeater — необязательная альтернатива |
| LAB-11 | `ffuf`, `nikto`, `curl` с отдельными сессиями ролей | ZAP Spider/Passive Scan и Burp по желанию |
| LAB-12 | `curl`, `grep`, браузер DevTools для точного HTML attribute-breakout marker и проверки Django version | `pip`/Django shell для patched-version retest |
| LAB-13 | `curl` с тремя RHS значениями и percent-bearing ORM alias; анализ JSON результата | Django ORM shell для сравнения уязвимой и исправленной версии |
| LAB-14 | `curl` POST с именем TIFF в выделенный `/tmp` каталог; проверка размера и SHA-256 | GDAL/GDALRaster и `RasterField` assignment для patched-version retest |

Обнаружение реального маршрута выполняйте через навигацию приложения и DevTools Network. Если маршрут и поля уже подтверждены в текущем LAB, повторяйте запрос точной командой `curl`, приведённой непосредственно в шаге этого LAB. Не подставляйте выдуманные endpoint/параметры и не считайте ответ HTTP 200 доказательством без анализа тела и состояния.

### Burp Suite — дополнительный вариант

1. Запустите Burp Suite и откройте Proxy → Proxy settings. Убедитесь, что локальный listener работает на `127.0.0.1:8080`.
2. В браузере Kali задайте HTTP и HTTPS proxy `127.0.0.1`, порт `8080`. Для текущих LAB используется HTTP loopback; не направляйте через этот listener посторонний трафик.
3. В Proxy → Intercept установите `Intercept is off`, чтобы браузер не останавливался на каждом запросе. Запросы продолжат отображаться в Proxy → HTTP history.
4. В HTTP history отфильтруйте host `127.0.0.1:8001`. Найдите запрос, возникший после конкретного действия в интерфейсе; не угадывайте endpoint.
5. Нажмите правой кнопкой по запросу → Send to Repeater. В Repeater измените только проверяемое поле/ID/параметр, сохраните метод и остальные заголовки, затем нажмите Send.
6. Сравните исходный и изменённый response: status, Location, Content-Type, JSON fields и синтетические маркеры. Для каждой роли используйте отдельный browser profile/session: важна реальная session cookie, а не только username в теле запроса.
7. Перед сохранением доказательства замаскируйте Cookie, Set-Cookie, Authorization, CSRF tokens и пароли.

Для HTTP loopback-сценариев сертификат Burp не нужен. Если браузер неожиданно обращается к внешнему адресу, остановите проверку и проверьте proxy settings/scope.

### OWASP ZAP — дополнительный вариант

1. Создайте Context с единственным включением `http://127.0.0.1:8001/.*`; для host-only VM укажите её host-only адрес и порт 8001.
2. Выполните Spider только в этом Context. Просмотрите Sites tree и найденные URL.
3. Запустите Passive Scan и изучите Alerts. Сканерные alerts — гипотезы, а не подтверждение уязвимости.
4. Не запускайте Active Scan по всему сайту. Если активная проверка нужна, ограничьте её точным маршрутом и тестовым аккаунтом из соответствующей LAB; не сканируйте OAuth callbacks и реальные внешние интеграции.
5. Повторите значимый запрос вручную через `curl`; если Burp установлен, Repeater можно использовать как альтернативу. Проверьте фактическое тело/изменение состояния.

## 7. Справочник общих команд и флагов

| Флаг | Значение |
|---|---|
| `nmap -n` | Не выполнять DNS resolution |
| `-Pn` | Пропустить host discovery и проверять указанный порт |
| `-sT` | TCP connect scan |
| `-sV` | Определить сервис/версию по ответам |
| `-p 8001` | Проверять только порт vulnerable overlay |
| `whatweb -a 1` | Низкоинтенсивный fingerprint HTTP-технологий |
| `curl -sS` | Скрыть progress meter, но показывать ошибки |
| `curl -i` | Вывести status line и response headers вместе с телом |
| `curl -b FILE` | Отправить cookies из cookie jar |
| `curl -c FILE` | Сохранить полученные cookies |
| `curl --get` | Поместить `--data-urlencode` поля в query string |
| `curl --data-urlencode` | URL-кодировать значение параметра/поля |
| `curl -F` | Отправить multipart/form-data |
| `curl -D -` | Напечатать response headers в stdout |
| `curl -o /dev/null` | Отбросить response body |
| `curl -L` | Следовать redirect; в LAB-10 намеренно не использовать |
| `docker compose -f FILE` | Объединить Compose-файлы; порядок важен, последующие переопределяют предыдущие |
| `config --quiet` | Проверить итоговую конфигурацию без печати полного config |
| `up -d --build` | Пересобрать образы (`--build`) и запустить сервисы в фоне (`-d`) |
| `ps` | Показать состояние сервисов текущего Compose project |
| `exec -T` | Выполнить команду в контейнере без псевдотерминала; удобно для скриптов/CI |
| `exec -e NAME=value` | Передать переменную окружения только запускаемой команде в контейнере |
| `down` | Остановить контейнеры/сеть Compose project, сохранив named volumes |
| `down -v` | Дополнительно удалить named volumes и данные БД/Redis; использовать только для полного сброса |
| `logs --tail=100` | Показать последние 100 строк логов указанных сервисов |
| `exec web COMMAND` | Запустить COMMAND внутри работающего сервиса web |
| `python manage.py shell -c CODE` | Выполнить Python CODE в контексте Django settings/app и завершить shell |
| `python manage.py test LABEL` | Запустить указанный Django test module/class |
| `python3 SCRIPT.py` | Запустить локальный Python-скрипт; относительные пути считаются от текущего каталога |
| `grep -Eo PATTERN` | Использовать extended regular expressions и вывести только совпавшие фрагменты |
| `sort -u` | Отсортировать строки и удалить дубликаты |
| `jq -r EXPR` | Вывести выбранные JSON-значения как обычный текст без JSON-кавычек; `.paths \| keys[]` перечисляет OpenAPI paths |
| `test -r FILE` | Проверить, что файл существует и доступен для чтения |
| `ffuf -w FILE -u URL/FUZZ` | Перебирать только слова из FILE; FUZZ заменяется очередным словом |
| `ffuf -mc all` | Включить все HTTP-коды в список результатов-кандидатов |
| `ffuf -fc 404` | Отфильтровать обычные HTTP 404 |
| `ffuf -rate 5 -t 5` | Ограничить скорость пятью запросами в секунду и максимум пятью потоками |
| `rg -n PATTERN PATH` | Искать по исходникам и выводить имя файла/номер строки; не использовать для печати секретных значений |
| `awk '$6=="csrftoken" {print $7}' FILE` | Извлечь значение CSRF cookie из Netscape cookie jar; не выводить его отдельно и не сохранять в отчёт |
| `ffmpeg -hide_banner -loglevel error` | Скрыть баннер и показывать только ошибки |
| `ffmpeg -f lavfi -i anullsrc=...` | Создать синтетический источник тишины через audio filter graph |
| `ffmpeg -t 1 -q:a 9 -acodec libmp3lame` | Ограничить длительность одной секундой и закодировать тестовый MP3 |
| `ffprobe -show_entries format=...` | Вывести только запрошенные метаданные контейнера/длительности |
| `file PATH` | Определить тип файла по содержимому/сигнатуре, не запуская его |

Профильный LAB объясняет точные поля формы, роль, baseline, ожидаемый ответ, контрольный сценарий и retest. Не считайте HTTP 200 доказательством без проверки тела ответа и фактического изменения/раскрытия синтетических данных.

## 8. Общие флаги CLI

| Флаг | Значение |
|---|---|
| `sqlmap -u URL` | Проверять только явно указанный URL |
| `-p title` | Ограничить тест одним GET-параметром `title` |
| `--load-cookies=FILE` | Использовать cookie jar тестовой сессии в Netscape-формате |
| `--dbms=PostgreSQL` | Ограничить payload-генерацию известной СУБД стенда |
| `--technique=BE` | Только Boolean-based и Error-based проверки; без UNION/time-based |
| `--risk=1 --level=1` | Минимальные риск и глубина тестов |
| `--batch` | Не задавать интерактивные вопросы |
| `--threads=1` | Один поток запросов |
| `--delay=0.2` | Пауза 0,2 секунды между запросами |
| `--timeout=5 --retries=0` | Таймаут 5 секунд и без повторов при ошибке |
| `--string=TEXT` | Маркер успешного ответа, используемый при сравнении Boolean-based результатов |

Для LAB-08 не добавляйте `--dbs`, `--tables`, `--dump`, `--sql-shell`, `--os-shell`, `--file-read` или другие команды перечисления/извлечения: задача — проверить только параметр на синтетических данных. `sqlmap` хранит собственную сессию в стандартном каталоге пользователя; не добавляйте эти данные в Git и не публикуйте cookie jar.

## 9. Остановка и очистка

На хосте остановите этот Compose project:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml down
```

Не добавляйте `-v`, если хотите сохранить volumes. Для полного удаления лабораторной БД и Redis data можно отдельно выполнить `down -v`, предварительно убедившись, что в volumes нет нужных данных. Удалите cookie jars в Kali. Не оставляйте vulnerable overlay запущенным.
