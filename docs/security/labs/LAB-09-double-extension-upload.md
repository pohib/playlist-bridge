# LAB-09 — Обход проверки загрузки двойным расширением и MIME (CWE-434)

**Контрольный маршрут (ориентир для Whitebox после discovery):** `POST /_lab/upload/mime/`. В Blackbox сначала найти форму загрузки через UI/HTTP history; не подставлять этот путь до discovery.
**Важно:** эта LAB проверяет принятие и сохранение файла, а не его исполнение

## 1. Цель и точные границы

Проверить, принимает ли upload endpoint файл с двойным расширением и поддельным MIME, несмотря на то что содержимое не является аудиофайлом. Лабораторный артефакт использует только два байта сигнатуры `MZ` и безопасный остаток. Он не является рабочим EXE. Запуск произвольного загруженного файла и reverse shell в эту LAB не входят.

## 2. Подготовка

**Общая подготовка Kali, запуск уязвимого overlay, synthetic accounts и cookie sessions:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md). Выполните разделы 1–4 перед аутентифицированными проверками; для анонимных LAB cookie jar не требуется.


Локальный vulnerable Compose overlay, тестовая учётная запись, отдельное хранилище стенда. Проверить отсутствие tunnel/public ingress. Зафиксировать лимит размера, ветку и commit SHA.

## 3. Blackbox — разведка upload workflow из Kali

### 3.1 Обнаружение формы и запроса

Открыть интерфейс в браузере Kali в обычном браузере с DevTools → Network; Burp Proxy — необязательная альтернатива. Найти функцию добавления аудио обычным пользовательским путём, перехватить штатную загрузку и зафиксировать endpoint, method, multipart field name, Content-Type, filename, размер, response status и storage metadata. Не подставлять заранее путь из этого документа.

### 3.2 Baseline и гипотеза

1. В DevTools → Network найдите штатный POST загрузки и зафиксируйте фактические URL, multipart field name, наличие и атрибуты cookie без значений, а также ответ. Поле `audio_file` и маршрут `/_lab/upload/mime/` ниже соответствуют текущему LAB-стенду; используйте их только после подтверждения в HTTP history.
2. Выполните baseline-загрузку небольшого допустимого MP3 через `curl -F` из Приложения A. Сохраните статус и JSON-ответ; ожидается `accepted: true` для валидного файла.
3. Повторите тот же запрос с benign marker-файлом, меняя только передаваемое имя на `proof.exe.mp3` и MIME на `audio/mpeg`. Для replay используйте curl; Burp Repeater — только необязательная альтернатива.
4. Выполните negative control: отправьте тот же marker с запрещённым суффиксом `.exe` и MIME `application/octet-stream`; ожидается HTTP 415.
5. Не загружайте настоящий PE/EXE, не пытайтесь открыть/запустить загруженное содержимое и не проверяйте публичную выдачу файла.

### 3.3 Подтверждение

Положительное доказательство — сервер принимает и сохраняет безвредный marker-файл, полагаясь на заявленные filename/MIME, а ответ показывает фактический MZ header; поле execution_performed должно оставаться false. Одновременно подтвердите два контроля: валидный MP3 принимается, а запрос с запрещённым суффиксом/MIME отклоняется (HTTP 415). Сравнивайте ответы и storage metadata; один статус 200/400/415 без проверки JSON и факта сохранения недостаточен. Сохраните обезличенные request/response, SHA-256 файла и synthetic storage identifier.

## 4. Blackbox-гипотеза

Проверяется недостаточность проверки имени/MIME для определения фактического типа содержимого. Принятие `proof.exe.mp3` показывает обход конкретной проверки загрузки, но не доказывает, что файл исполняется сервером или клиентским плеером.

## 5. Whitebox — анализ

В PowerShell на хосте из корня checkout найдите upload handler, проверки метаданных и storage calls:

```powershell
rg -n "insecure_mime_upload|audio_file|content_type|stored_name|default_storage|execution_performed|MEDIA_ROOT" transfer config
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "from django.conf import settings; print('MEDIA_ROOT_CONFIGURED=', bool(settings.MEDIA_ROOT))"
```

rg -n показывает путь и номер строки совпадения; сопоставьте обработчик, multipart field, MIME/suffix проверки и storage. Django-команда выводит только факт конфигурации MEDIA_ROOT, не абсолютный путь и не содержимое каталога.

1. Проследить URL `/_lab/upload/mime/` до `insecure_mime_upload`.
2. Проверить, какие именно атрибуты используются: suffix, MIME, magic bytes, размер.
3. Установить, куда сохраняется файл и какие имена/пути доступны пользователю.
4. Сопоставить с защищённой реализацией `transfer/services/library_upload_management.py`: allowlist суффиксов, лимит размера и проверка аудиосигнатуры.
5. Проследить playback route `transfer/library_local_playback_views.py`: он открывает файл как bytes и возвращает `StreamingHttpResponse`; он не вызывает shell/subprocess и не запускает загруженный файл.
6. Зафиксировать, что штатный playback в текущей реализации является передачей байтов клиенту, а не серверным исполнением.

## 6. Оценка риска

- **CWE-434:** Unrestricted Upload of File with Dangerous Type.
- Подтверждено: endpoint принял/сохранил неподходящий по сигнатуре файл с маскирующим именем/MIME.
- Не подтверждено: выполнение PE, RCE, reverse shell, запуск файла плеером или компрометация хоста.
- Влияние зависит от доступности файла, downstream обработчиков, прав хранения и других потребителей содержимого.
- Не называйте это RCE без отдельного доказанного execution sink.

## 7. Рекомендации по устранению уязвимости и ретест

Проверять allowlist расширений, фактическую сигнатуру и структуру формата; не доверять Content-Type клиента; генерировать серверное имя; хранить uploads вне web root; ограничивать размер; не передавать неподтверждённый файл внешним обработчикам. Повторить тот же тестовый файл — ожидается 415/400 и отсутствие сохранённого объекта. Валидный MP3 должен по-прежнему загружаться и воспроизводиться.

## 8. Материалы для отчётной документации

Сохранить multipart request, ответ, SHA-256 безопасного тестового файла, MIME и имя, доказательство хранения, результат контрольной загрузки, исходный код валидатора и playback view, diff исправления и ретест.

> Blackbox-проверка показала, что файл [имя] с MIME [тип] был [принят/отклонён]. Whitebox-анализ установил [фактическую проверку]. Тест подтвердил [обход проверки загрузки], однако исполнение файла не проверялось и не заявляется. После исправления файл [результат], валидный аудиофайл [результат].

## полный паспорт тест-кейса

| Поле | Заполняемые сведения |
|---|---|
| ID / название | LAB-09 — Обход проверки типа загружаемого файла |
| Объект / версия | Playlist Bridge, broken, commit [SHA], локальное storage |
| Методика | Blackbox → Whitebox → remediation → retest |
| Точка входа / метод | POST /_lab/upload/mime/; multipart audio_file |
| CWE / CVE | CWE-434 / CVE отсутствует |
| OWASP WSTG | WSTG v4.2: WSTG-BUSL-08 — Test Upload of Unexpected File Types. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | NOT_SCORED — подтверждён только приём и сохранение файла с подменёнными метаданными; доступность файла извне, исполнение и влияние на пользователей не доказаны. Не оценивать как RCE. |
| Актив / CIA | Файловое хранилище и downstream consumers; фактическое влияние |
| Предусловия / роль | [аутентификация, права загрузки, лимит размера, storage path] |
| Инструменты и версии | [curl/браузер DevTools; Burp — необязательный инструмент/Python/Docker, версии] |
| Разведка | [доступная форма, multipart field, разрешённые форматы, baseline] |
| Гипотеза | [сервер доверяет имени/MIME и не проверяет фактическое содержимое] |
| Шаги | [валидный тестовый аудиофайл; затем benign MZ marker с двойным расширением и audio/mpeg] |
| Контрольный сценарий | [валидный MP3 принимается; .exe/неверная сигнатура отклоняется защищённой реализацией] |
| Ожидаемый результат | [vulnerable endpoint принимает и сохраняет marker file] |
| Фактический результат | [status, accepted, declared MIME, file signature, storage confirmation] |
| Доказательства | [multipart request/response, benign artifact SHA-256, storage metadata] |
| Статус | [upload validation bypass confirmed / not confirmed] |
| Whitebox-причина | [какие проверки пропущены: suffix, MIME, magic bytes, format parser] |
| Влияние CIA | [доказанный риск хранения/передачи неподходящего файла] |
| Границы | [не заявлять PE execution, RCE, reverse shell или запуск плеером; playback streams bytes] |
| Риск | [вероятность, downstream path, влияние, методика] |
| Исправление | Allowlist расширений, signature/format validation, server-generated name, storage вне web root, size limit |
| Retest | [тот же marker отклонён и не сохранён; валидный MP3 работает] |
| Регрессия | [загрузка, хранение и воспроизведение поддерживаемых форматов] |
| Итог | [фактический вывод строго в рамках upload acceptance] |

**Шаблон описания результата:** «В LAB-09 проверена серверная валидация загружаемых аудиофайлов. Файл [имя] с заявленным MIME [тип] и фактической сигнатурой [сигнатура] был [принят/отклонён]. Whitebox-анализ показал [первопричина]. Результат классифицирован как CWE-434. Проверка не подтверждает исполнение файла или RCE. После исправления [результат для marker file], валидный аудиофайл [результат]».

**Приложения:** E-01 baseline upload; E-02 multipart request/response; E-03 SHA-256 benign marker; E-04 upload validator и playback view; E-05 diff и retest. Указать дату, SHA-256 и назначение каждого артефакта.

## Приложение A. Разбор multipart-команд

curl -sS -i показывает заголовки и тело. Найдите реальную форму загрузки через интерфейс и DevTools → Network; зафиксируйте фактический multipart field name. Повторите запрос через curl из этого приложения. Burp Repeater — необязательная альтернатива. В curl -b передаётся сессия; -F формирует multipart; @ прикладывает локальный файл; filename задаёт передаваемое имя; type — заявленный MIME. Используйте только короткий текстовый marker с MZ-префиксом, который не является исполняемым PE. Успех ограничен accepted=true и execution_performed=false. Это доказывает приём содержимого по метаданным, но не выполнение файла и не RCE. Ретест должен отклонить marker и сохранить загрузку допустимого MP3.


### A.1 Baseline, positive probe и negative control через curl

Сначала подготовьте небольшой валидный MP3. Если в Kali уже есть тестовый аудиофайл, укажите его путь; иначе установите FFmpeg и создайте односекундный silent MP3:

```bash
sudo apt update
sudo apt install -y ffmpeg
ffmpeg -hide_banner -loglevel error -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -q:a 9 -acodec libmp3lame sample.mp3
file sample.mp3
ffprobe -v error -show_entries format=format_name,duration -of default=noprint_wrappers=1 sample.mp3
```

Затем отправьте созданный файл как baseline:

```bash
curl -sS -i -b reader.cookies \
  -F 'audio_file=@sample.mp3;type=audio/mpeg' \
  http://127.0.0.1:8001/_lab/upload/mime/
```

Замените `sample.mp3` на путь к вашему небольшому тестовому MP3. Ожидается HTTP 200 и `"accepted": true`. Затем выполните положительную проверку обхода метаданных:

```bash
printf 'MZLAB-MANUAL-NOT-EXECUTABLE' > proof.bin
curl -sS -i -b reader.cookies \
  -F 'audio_file=@proof.bin;filename=proof.exe.mp3;type=audio/mpeg' \
  http://127.0.0.1:8001/_lab/upload/mime/
```

И negative control с запрещёнными метаданными:

```bash
curl -sS -i -b reader.cookies \
  -F 'audio_file=@proof.bin;filename=proof.exe;type=application/octet-stream' \
  http://127.0.0.1:8001/_lab/upload/mime/
```

`printf` создаёт короткий текстовый marker с MZ-префиксом, не являющийся исполняемым PE. В curl `-b` передаёт сессию; `-F` формирует multipart; `audio_file` — имя поля, которое необходимо сверить с фактическим запросом в DevTools; `@` прикладывает локальный файл; `filename` задаёт передаваемое имя; `type` задаёт заявленный MIME. Ожидаемые результаты: валидный MP3 принимается; marker с двойным расширением и audio/mpeg принимается уязвимым handler и возвращает `"content_starts_with_mz": true`, `"execution_performed": false`; negative control отклоняется с HTTP 415. Это подтверждает только обход проверки метаданных, но не выполнение файла и не RCE. Не запускайте загруженный файл. После сохранения обезличенного ответа удалите только локально созданный baseline командой:

```bash
rm -f sample.mp3 proof.bin
```

Не удаляйте файлы с другими именами и не очищайте каталог целиком.

В автоматическом `broken-lab-dast` прогоне выполняются metadata-positive baseline (`baseline.mp3` с `audio/mpeg`), negative control (`proof.exe` с `application/octet-stream`, ожидается HTTP 415) и MZ-prefixed double-extension probe (`proof.exe.mp3` с `audio/mpeg`). Baseline использует синтетическое содержимое и подтверждает только принятие заявленных метаданных, а не воспроизводимость аудио. При завершении скрипт удаляет только точные объекты, имена которых получены из ответов DAST и соответствуют UUID-префиксам `lab_uploads/*_baseline.mp3` и `lab_uploads/*_proof.exe.mp3`; каталог целиком не очищается. Очистка выполняется и при ошибке сценария через `trap` (best-effort). При ручном воспроизведении очистите оба загруженных объекта по отдельности. В PowerShell на хосте вставьте точное stored_name из JSON в интерактивный prompt; команда разрешает только имя внутри lab_uploads и передаёт его в контейнер без включения значения в исходный текст команды:

```powershell
$env:LAB_STORED_NAME = Read-Host 'Точное stored_name из JSON (включая lab_uploads/)'
if ($env:LAB_STORED_NAME -notmatch '^lab_uploads/[0-9a-f]{32}_[A-Za-z0-9._-]+

### A.2 Автоматизированная проверка vulnerable handler

На Windows-хосте из корня checkout `broken` выполните:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabMimeUploadTests
```

Класс проверяет два сценария: `proof.exe.mp3` с заявленным `audio/mpeg` принимается и сохраняется, при этом `content_starts_with_mz=true` и `execution_performed=false`; файл с запрещёнными метаданными отклоняется с HTTP 415. Тест удаляет созданный им stored object через Django storage. Это **vulnerable regression test**: успешное прохождение подтверждает намеренно небезопасное поведение ветки `broken`, а не исправление. На patched checkout не используйте его как pass-критерий; добавьте отдельный тест, который проверяет отказ для marker-файла, отсутствие storage object и успешную загрузку валидного MP3.

Для ручного retest на исправленном реальном upload endpoint повторите baseline и marker с теми же полями, которые были обнаружены в DevTools. Команды выполняются в Kali; укажите только относительный путь локального приложения и фактическое имя multipart field:

```bash
read -r -p 'Patched upload path (relative, starts with /): ' PATCHED_UPLOAD_PATH
read -r -p 'Multipart field name from the captured request: ' UPLOAD_FIELD
case "$PATCHED_UPLOAD_PATH" in /*) ;; *) printf 'Отказ: нужен относительный путь\\n' >&2; exit 1 ;; esac
case "$PATCHED_UPLOAD_PATH" in //*|*://*) printf 'Отказ: только локальный origin\\n' >&2; exit 1 ;; esac
case "$UPLOAD_FIELD" in ''|*[!a-zA-Z0-9_]* ) printf 'Отказ: недопустимое имя поля\\n' >&2; exit 1 ;; esac
curl -sS -i -b reader.cookies -F "$UPLOAD_FIELD=@sample.mp3;type=audio/mpeg" "http://127.0.0.1:8001$PATCHED_UPLOAD_PATH"
curl -sS -i -b reader.cookies -F "$UPLOAD_FIELD=@proof.bin;filename=proof.exe.mp3;type=audio/mpeg" "http://127.0.0.1:8001$PATCHED_UPLOAD_PATH"
```

Ожидается, что допустимый MP3 остаётся доступен, а MZ marker с двойным расширением отклоняется и не создаёт storage object. Если исправленная конфигурация намеренно не публикует LAB endpoint, HTTP 404 подтверждает только route isolation; для проверки upload validation используйте реальный upload route, обнаруженный в первом прогоне.) { throw 'Отказ: путь не соответствует формату созданного LAB upload' }
docker compose -f compose.yaml -f compose.vulnerable.yaml exec -T -e "LAB_STORED_NAME=$env:LAB_STORED_NAME" web python manage.py shell -c "import os; from django.core.files.storage import default_storage; name=os.environ['LAB_STORED_NAME']; print('Deleted:', default_storage.delete(name))"
Remove-Item Env:LAB_STORED_NAME
```

Повторите команду отдельно для каждого сохранённого объекта. Не удаляйте весь каталог и не подставляйте имя, которое не было получено из ответа собственного тестового upload.

### A.2 Автоматизированная проверка vulnerable handler

На Windows-хосте из корня checkout `broken` выполните:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabMimeUploadTests
```

Класс проверяет два сценария: `proof.exe.mp3` с заявленным `audio/mpeg` принимается и сохраняется, при этом `content_starts_with_mz=true` и `execution_performed=false`; файл с запрещёнными метаданными отклоняется с HTTP 415. Тест удаляет созданный им stored object через Django storage. Это **vulnerable regression test**: успешное прохождение подтверждает намеренно небезопасное поведение ветки `broken`, а не исправление. На patched checkout не используйте его как pass-критерий; добавьте отдельный тест, который проверяет отказ для marker-файла, отсутствие storage object и успешную загрузку валидного MP3.

Для ручного retest на исправленном реальном upload endpoint повторите baseline и marker с теми же полями, которые были обнаружены в DevTools. Команды выполняются в Kali; укажите только относительный путь локального приложения и фактическое имя multipart field:

```bash
read -r -p 'Patched upload path (relative, starts with /): ' PATCHED_UPLOAD_PATH
read -r -p 'Multipart field name from the captured request: ' UPLOAD_FIELD
case "$PATCHED_UPLOAD_PATH" in /*) ;; *) printf 'Отказ: нужен относительный путь\\n' >&2; exit 1 ;; esac
case "$PATCHED_UPLOAD_PATH" in //*|*://*) printf 'Отказ: только локальный origin\\n' >&2; exit 1 ;; esac
case "$UPLOAD_FIELD" in ''|*[!a-zA-Z0-9_]* ) printf 'Отказ: недопустимое имя поля\\n' >&2; exit 1 ;; esac
curl -sS -i -b reader.cookies -F "$UPLOAD_FIELD=@sample.mp3;type=audio/mpeg" "http://127.0.0.1:8001$PATCHED_UPLOAD_PATH"
curl -sS -i -b reader.cookies -F "$UPLOAD_FIELD=@proof.bin;filename=proof.exe.mp3;type=audio/mpeg" "http://127.0.0.1:8001$PATCHED_UPLOAD_PATH"
```

Ожидается, что допустимый MP3 остаётся доступен, а MZ marker с двойным расширением отклоняется и не создаёт storage object. Если исправленная конфигурация намеренно не публикует LAB endpoint, HTTP 404 подтверждает только route isolation; для проверки upload validation используйте реальный upload route, обнаруженный в первом прогоне.


## Приложение B. CLI-разведка upload endpoint и проверка MIME/расширения

```bash
export LAB_HOST='127.0.0.1'
export LAB_BASE="http://$LAB_HOST:8001"
nmap -n -Pn -sT -sV -p 8001 "$LAB_HOST"
whatweb -a 1 "$LAB_BASE/"
curl -sS "$LAB_BASE/" -o lab09-index.html
grep -Ein '<form|type=.file|enctype=.multipart/form-data|audio|upload' lab09-index.html
printf 'MZLAB-MANUAL-NOT-EXECUTABLE' > lab09-proof.bin
curl -sS -i -b reader.cookies \
  -F 'audio_file=@lab09-proof.bin;filename=proof.exe.mp3;type=audio/mpeg' \
  "$LAB_BASE/_lab/upload/mime/"
curl -sS -i -b reader.cookies \
  -F 'audio_file=@lab09-proof.bin;filename=proof.exe;type=application/octet-stream' \
  "$LAB_BASE/_lab/upload/mime/"
rm -f lab09-proof.bin
```

Nmap/WhatWeb определяют сервис; `grep` ищет форму загрузки и multipart field. Фактическое имя поля подтвердите через DevTools; в fixture оно называется `audio_file`. Первый POST заявляет двойное расширение и MIME `audio/mpeg`, хотя содержимое начинается с MZ. Уязвимый fixture ожидает HTTP 200 и `accepted=true`, `content_starts_with_mz=true`, `execution_performed=false`. Второй запрос — negative control с неподдерживаемыми metadata; ожидается HTTP 415. MZ marker — короткий текст, он не является исполняемым PE. Не запускайте настоящий исполняемый файл.

Retest: после проверки сигнатуры/контента маскировка отклоняется, валидный MP3 остаётся доступен. Удалите созданные fixture storage objects штатным cleanup helper из основного руководства.
