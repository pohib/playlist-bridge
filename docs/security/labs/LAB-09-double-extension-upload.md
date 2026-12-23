# LAB-09 — Обход проверки загрузки двойным расширением и MIME (CWE-434)

В Blackbox сначала найти форму загрузки через UI/HTTP history и ограниченный content discovery. Адрес изолированного лабораторного обработчика не используется до завершения discovery.
**Важно:** эта LAB проверяет принятие и сохранение файла, а не его исполнение

## 1. Цель и точные границы

Проверить, принимает ли upload endpoint файл с двойным расширением и поддельным MIME, несмотря на то что содержимое не является аудиофайлом. Лабораторный артефакт использует только два байта сигнатуры `MZ` и безопасный остаток. Он не является рабочим EXE. Запуск произвольного загруженного файла и reverse shell в эту LAB не входят.

## 2. Подготовка

**Общая подготовка Kali, запуск уязвимого overlay, synthetic accounts и cookie sessions:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md). Выполните разделы 1–4 перед аутентифицированными проверками; для анонимных LAB cookie jar не требуется.


Локальный vulnerable Compose overlay, тестовая учётная запись, отдельное хранилище стенда. Проверить отсутствие tunnel/public ingress. Зафиксировать лимит размера, ветку и commit SHA.

## 3. Blackbox — разведка upload workflow из Kali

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

### 3.1 Обнаружение формы и запроса

Открыть интерфейс в браузере Kali в обычном браузере с DevTools → Network; Burp Proxy — необязательная альтернатива. Найти функцию добавления аудио обычным пользовательским путём, перехватить штатную загрузку и зафиксировать endpoint, method, multipart field name, Content-Type, filename, размер, response status и storage metadata. Не подставлять заранее путь из этого документа.

### 3.2 Baseline и гипотеза

1. В DevTools → Network найдите штатный POST загрузки и зафиксируйте фактические URL, multipart field name, наличие и атрибуты cookie без значений, а также ответ. После подтверждения фактического маршрута проверьте доступность локальной страницы:

   ```bash
   curl -sS -D lab09-home.headers -o lab09-home.html http://127.0.0.1:8001/
   grep -Ein '<form|type=.file|enctype=.multipart/form-data|audio|upload' lab09-home.html
   ```

   Поле audio_file и маршрут /_lab/upload/mime/ используйте только после подтверждения в HTTP history.

2. Выполните baseline-загрузку небольшого допустимого MP3. Команды создают односекундный синтетический MP3 без пользовательского аудио и проверяют его формат:

   ```bash
   ffmpeg -hide_banner -loglevel error -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -q:a 9 -acodec libmp3lame lab09-baseline.mp3
   file lab09-baseline.mp3
   ffprobe -v error -show_entries format=format_name,duration -of default=noprint_wrappers=1 lab09-baseline.mp3
   curl -sS -D lab09-baseline.headers -o lab09-baseline.json -b reader.cookies -F 'audio_file=@lab09-baseline.mp3;filename=baseline.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/
   head -n 1 lab09-baseline.headers
   cat lab09-baseline.json
   ```

   Ожидается accepted=true для валидного файла. Запишите фактический HTTP status и storage metadata из JSON.

3. Повторите тот же запрос с benign marker-файлом, меняя только передаваемое имя на proof.exe.mp3 и MIME на audio/mpeg:

   ```bash
   printf 'MZLAB-MANUAL-NOT-EXECUTABLE' > lab09-proof.bin
   file lab09-proof.bin
   curl -sS -D lab09-marker.headers -o lab09-marker.json -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/
   head -n 1 lab09-marker.headers
   cat lab09-marker.json
   sha256sum lab09-proof.bin
   ```

   Файл содержит только текстовый marker, не PE executable. Положительное доказательство — endpoint сохраняет marker, несмотря на неподходящую сигнатуру, и возвращает storage metadata.

4. Выполните negative control: отправьте тот же marker с запрещённым суффиксом .exe и MIME application/octet-stream; ожидается HTTP 415:

   ```bash
   curl -sS -D lab09-negative.headers -o lab09-negative.json -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe;type=application/octet-stream' http://127.0.0.1:8001/_lab/upload/mime/
   head -n 1 lab09-negative.headers
   cat lab09-negative.json
   ```

   Сравните результат с двойным расширением. Если оба запроса отклонены, обход проверки не подтверждён.

5. Не загружайте настоящий PE/EXE, не пытайтесь открыть/запустить загруженное содержимое и не проверяйте публичную выдачу файла. Для этой проверки не требуется запускать загруженный объект или обращаться к нему через публичный URL.

### 3.3 Подтверждение

Положительное доказательство — сервер принимает и сохраняет безвредный marker-файл, полагаясь на заявленные filename/MIME, а ответ показывает фактический MZ header; поле execution_performed должно оставаться false. Одновременно подтвердите два контроля: валидный MP3 принимается, а запрос с запрещённым суффиксом/MIME отклоняется (HTTP 415). Сравнивайте ответы и storage metadata; один статус 200/400/415 без проверки JSON и факта сохранения недостаточен. Сохраните обезличенные request/response, SHA-256 файла и synthetic storage identifier.

### Командный сценарий: разведка upload-поверхности

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS http://127.0.0.1:8001/ | grep -Ein '<form|type=.file|enctype=.multipart/form-data|audio|upload'
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS http://127.0.0.1:8001/ | grep -Ein '<form|type=.file|enctype=.multipart/form-data|audio|upload'` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках.


Fixture принимает multipart field `audio_file`. Он изолирован в vulnerable URLconf; не утверждайте, что штатная пользовательская загрузка использует этот handler.



### Командный сценарий: baseline MP3, marker и negative control

```bash
sudo apt update
sudo apt install -y ffmpeg
ffmpeg -hide_banner -loglevel error -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -q:a 9 -acodec libmp3lame lab09-baseline.mp3
file lab09-baseline.mp3
ffprobe -v error -show_entries format=format_name,duration -of default=noprint_wrappers=1 lab09-baseline.mp3
curl -sS -D lab09-baseline.headers -o lab09-baseline.json -b reader.cookies -F 'audio_file=@lab09-baseline.mp3;filename=baseline.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/
printf 'MZLAB-MANUAL-NOT-EXECUTABLE' > lab09-proof.bin
curl -sS -D lab09-marker.headers -o lab09-marker.json -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/
curl -sS -i -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe;type=application/octet-stream' http://127.0.0.1:8001/_lab/upload/mime/
cat lab09-baseline.json
cat lab09-marker.json
rm -f lab09-baseline.mp3 lab09-proof.bin
```

**Пояснение каждой команды:**

- `sudo apt update` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `sudo apt install -y ffmpeg` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `ffmpeg -hide_banner -loglevel error -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -q:a 9 -acodec libmp3lame lab09-baseline.mp3` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `file lab09-baseline.mp3` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `ffprobe -v error -show_entries format=format_name,duration -of default=noprint_wrappers=1 lab09-baseline.mp3` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `curl -sS -D lab09-baseline.headers -o lab09-baseline.json -b reader.cookies -F 'audio_file=@lab09-baseline.mp3;filename=baseline.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/upload/mime/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-D` сохраняет headers в файл; `-o` сохраняет response body; `-b` отправляет cookies из соответствующего jar; `-F` отправляет multipart/form-data.
- `printf 'MZLAB-MANUAL-NOT-EXECUTABLE' > lab09-proof.bin` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `curl -sS -D lab09-marker.headers -o lab09-marker.json -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/upload/mime/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-D` сохраняет headers в файл; `-o` сохраняет response body; `-b` отправляет cookies из соответствующего jar; `-F` отправляет multipart/form-data.
- `curl -sS -i -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe;type=application/octet-stream' http://127.0.0.1:8001/_lab/upload/mime/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/upload/mime/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar; `-F` отправляет multipart/form-data.
- `cat lab09-baseline.json` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `cat lab09-marker.json` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `rm -f lab09-baseline.mp3 lab09-proof.bin` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.


Baseline должен вернуть accepted=true. Positive marker также принимается и возвращает `content_starts_with_mz=true`, `execution_performed=false`. Negative control должен вернуть HTTP 415. Marker — обычный текст, не исполняемый PE. Не запускайте файл.


### 3.4 Blackbox-гипотеза

Проверяется недостаточность проверки имени/MIME для определения фактического типа содержимого. Принятие `proof.exe.mp3` показывает обход конкретной проверки загрузки, но не доказывает, что файл исполняется сервером или клиентским плеером.
### 3.5 Эксплуатация уязвимости в Blackbox

Создайте безопасный файл с сигнатурой MZ и двойным расширением. Это не исполняемый PE-файл; endpoint должен принять его из-за доверия к расширению и MIME, при этом выполнение запрещено.

```bash
printf 'MZLAB-DOUBLE-EXTENSION-PROOF' > lab09-proof.bin
curl -sS -D lab09-exploit.headers -o lab09-exploit.json -b reader.cookies -F 'audio_file=@lab09-proof.bin;filename=proof.exe.mp3;type=audio/mpeg' http://127.0.0.1:8001/_lab/upload/mime/
head -n 1 lab09-exploit.headers
grep -F '"accepted": true' lab09-exploit.json
grep -F '"content_starts_with_mz": true' lab09-exploit.json
grep -F '"execution_performed": false' lab09-exploit.json
```

Принятие MZ-prefixed synthetic файла подтверждает обход проверки содержимого. Не пытайтесь запускать или открывать загруженный объект. После фиксации удалите только объект, созданный этим запуском, штатным cleanup-скриптом LAB-09.


## 4. Whitebox — анализ

В PowerShell на хосте из корня checkout найдите upload handler, проверки метаданных и storage calls:

```powershell
rg -n "insecure_mime_upload|audio_file|content_type|stored_name|default_storage|execution_performed|MEDIA_ROOT" transfer config
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "from django.conf import settings; print('MEDIA_ROOT_CONFIGURED=', bool(settings.MEDIA_ROOT))"
```

**Пояснение каждой команды:**

- `rg -n "insecure_mime_upload|audio_file|content_type|stored_name|default_storage|execution_performed|MEDIA_ROOT" transfer config` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "from django.conf import settings; print('MEDIA_ROOT_CONFIGURED=', bool(settings.MEDIA_ROOT))"` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.


rg -n показывает путь и номер строки совпадения; сопоставьте обработчик, multipart field, MIME/suffix проверки и storage. Django-команда выводит только факт конфигурации MEDIA_ROOT, не абсолютный путь и не содержимое каталога.

1. Проследить URL /_lab/upload/mime/ до insecure_mime_upload:

   ```bash
   rg -n -C 4 'upload/mime|insecure_mime_upload' config/vulnerable_urls.py transfer
   ```

2. Проверить, какие именно атрибуты используются: suffix, MIME, magic bytes, размер:

   ```bash
   rg -n -C 5 'content_type|audio_file|endswith|suffix|magic|file_size|size' transfer/vulnerable_views.py
   ```

3. Установить, куда сохраняется файл и какие имена/пути доступны пользователю. Команда показывает storage API и формирование имени, не перечисляя содержимое media:

   ```bash
   rg -n -C 4 'default_storage|MEDIA_ROOT|stored_name|save\(|name=' transfer/vulnerable_views.py transfer
   ```

4. Сопоставить с защищённой реализацией transfer/services/library_upload_management.py: allowlist суффиксов, лимит размера и проверка аудиосигнатуры:

   ```bash
   rg -n -C 5 'allowlist|ALLOWED|suffix|magic|audio|file_size|MAX_' transfer/services/library_upload_management.py
   ```

5. Проследить playback route transfer/library_local_playback_views.py: он открывает файл как bytes и возвращает StreamingHttpResponse; он не вызывает shell/subprocess и не запускает загруженный файл:

   ```bash
   rg -n -C 5 'StreamingHttpResponse|default_storage|subprocess|Popen|os\.system|shell=True' transfer/library_local_playback_views.py
   ```

6. Зафиксировать, что штатный playback в текущей реализации является передачей байтов клиенту, а не серверным исполнением. Команда проверяет отсутствие process-execution sinks в playback view:

   ```bash
   rg -n 'subprocess|Popen|os\.system|eval\(|exec\(' transfer/library_local_playback_views.py
   ```

   Пустой вывод — отсутствие этих маркеров в указанном файле, а не доказательство безопасности всех компонентов приложения.

## 5. Оценка риска

- **CWE-434:** Unrestricted Upload of File with Dangerous Type.
- Подтверждено: endpoint принял/сохранил неподходящий по сигнатуре файл с маскирующим именем/MIME.
- Не подтверждено: выполнение PE, RCE, reverse shell, запуск файла плеером или компрометация хоста.
- Влияние зависит от доступности файла, downstream обработчиков, прав хранения и других потребителей содержимого.
- Не называйте это RCE без отдельного доказанного execution sink.

## 6. Рекомендации по устранению уязвимости и ретест

Проверять allowlist расширений, фактическую сигнатуру и структуру формата; не доверять Content-Type клиента; генерировать серверное имя; хранить uploads вне web root; ограничивать размер; не передавать неподтверждённый файл внешним обработчикам. Повторить тот же тестовый файл — ожидается 415/400 и отсутствие сохранённого объекта. Валидный MP3 должен по-прежнему загружаться и воспроизводиться.

### Командный сценарий: безопасная очистка созданных объектов

В PowerShell на Docker-хосте из корня checkout, где доступен каталог `media`:

```powershell
python scripts/security/cleanup_lab09_upload.py lab09-baseline.json lab09-marker.json lab09-exploit.json media
Remove-Item lab09-baseline.json,lab09-marker.json,lab09-baseline.headers,lab09-marker.headers -ErrorAction SilentlyContinue
```

**Пояснение каждой команды:**

- `python scripts/security/cleanup_lab09_upload.py lab09-baseline.json lab09-marker.json lab09-exploit.json media` — Запускает лабораторный helper с явно указанными файлами/режимом; helper ограничивает действия созданными LAB-артефактами.
- `Remove-Item lab09-baseline.json,lab09-marker.json,lab09-baseline.headers,lab09-marker.headers -ErrorAction SilentlyContinue` — `Remove-Item` удаляет только перечисленные временные файлы.


Helper удаляет только два допустимых stored_name с UUID-префиксом внутри `media/lab_uploads`; он не очищает каталог целиком. Если helper сообщает 0 удалённых файлов, не используйте широкую очистку.



### Командный сценарий: retest проверки содержимого и MIME

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabMimeUploadTests
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabMimeUploadTests` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере; `manage.py test` запускает regression test.


Этот тест на broken подтверждает уязвимый контракт, а не исправление. После remediation повторите A.2 на исправленном пользовательском upload endpoint: валидный MP3 должен приниматься, MZ marker с двойным расширением — отклоняться до сохранения. HTTP 404 на специальном endpoint подтверждает только route isolation.


## 7. Материалы для отчётной документации

Сохранить multipart request, ответ, SHA-256 безопасного тестового файла, MIME и имя, доказательство хранения, результат контрольной загрузки, исходный код валидатора и playback view, diff исправления и ретест.

> Blackbox-проверка показала, что файл [имя] с MIME [тип] был [принят/отклонён]. Whitebox-анализ установил [фактическую проверку]. Тест подтвердил [обход проверки загрузки], однако исполнение файла не проверялось и не заявляется. После исправления файл [результат], валидный аудиофайл [результат].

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
sha256sum lab09-baseline.headers lab09-baseline.json lab09-marker.headers lab09-marker.json
```

`sha256sum` вычисляет хэш каждого сохранённого HTTP-артефакта. В паспорт перенесите точные URL/методы из команд, ожидаемый результат — из критерия этого LAB, фактический — только из полученных ответов, а статус «подтверждено» ставьте лишь после положительного и отрицательного контроля. В «Доказательства» укажите имена файлов, SHA-256 и timestamp; cookie jars, пароли и секреты не прикладывайте. CVSS не выводите автоматически из CWE/CVE: до оценки фактического воздействия используйте NOT_SCORED.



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

## Дополнительная очистка локальных HTTP evidence

После штатного удаления только созданных LAB-09 объектов через `cleanup_lab09_upload.py` удалите локальные ответы, файлы и discovery wordlists. Не удаляйте каталог `media` целиком и не удаляйте общий `reader.cookies`:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt lab09-home.headers lab09-home.html lab09-baseline.headers lab09-baseline.json lab09-marker.headers lab09-marker.json lab09-negative.headers lab09-negative.json lab09-exploit.headers lab09-exploit.json lab09-baseline.mp3 lab09-proof.bin
```
