# LAB-01 — Раскрытие диагностической информации Django при DEBUG=True

**Класс:** конфигурационная ошибка / CWE-215  
**Проверяемая среда:** только локальный vulnerable Compose overlay  
**Порядок:** Blackbox → Whitebox → remediation → retest

## 1. Цель и критерии

Установить, раскрывает ли приложение диагностические сведения Django при обработке исключения. Blackbox-этап не предполагает доступа к репозиторию: исследователь наблюдает HTTP-поведение и формирует гипотезу. Whitebox-этап подтверждает её настройками и обработчиками.

Успехом считается только фактически полученная диагностическая страница с чувствительными техническими деталями. Обычная страница 404 или факт наличия DEBUG в файле настроек сами по себе не доказывают раскрытие через HTTP.

## 2. Подготовка и границы

**Общая подготовка Kali и запуск уязвимого overlay:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md), разделы 1–2. Этот LAB анонимный; cookie jar не требуется.

- Работать на `http://127.0.0.1:8001`, без Cloudflare Tunnel, Quick Tunnel или публичного ingress.
- Использовать отдельную тестовую БД и тестовые аккаунты.
- Зафиксировать дату, commit SHA ветки `broken`, digest/ID образа и конфигурацию Compose.
- Не отправлять в отчёт cookies, пароли, OAuth-токены, SECRET_KEY или реальные переменные окружения.

Запуск:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml build --no-cache web
docker compose -f compose.yaml -f compose.vulnerable.yaml up
```

## 3. Blackbox — разведка из Kali Linux до проверки DEBUG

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

### 3.1 Обнаружение error handling

1. Сформировать уникальный несуществующий путь и запросить его из Kali. Команда ниже отправляет только GET и не изменяет состояние приложения:

   ```bash
   curl -sS -i http://127.0.0.1:8001/__recon_missing_not_found__/
   ```

   Ожидается HTTP 404. Сохраните статус и тело ответа; сам по себе обычный 404 не подтверждает утечку DEBUG.

2. Повторить проверку с некорректным, но безопасным query parameter только на уже обнаруженном GET-маршруте (в примере — корневой GET /, предварительно подтвердите его доступность). Команда кодирует значение параметра, не отправляет POST и не меняет данные:

   ```bash
   curl -sS -i --get --data-urlencode 'lab_probe=%ZZ' http://127.0.0.1:8001/
   ```

   Ожидается штатный ответ обнаруженного маршрута. Если параметр игнорируется, это тоже результат; не подбирайте изменяющие endpoints ради генерации исключения.

3. Сравнить оба ответа с baseline 404 по status, заголовкам, размеру, HTML title, наличию traceback, абсолютных путей, Django settings и имён модулей. Команды сохраняют заголовки и тела отдельно, выводят status line, размер и диагностические маркеры:

   ```bash
   curl -sS -D /tmp/lab01-baseline.headers -o /tmp/lab01-baseline.body http://127.0.0.1:8001/__recon_missing_not_found__/
   curl -sS -D /tmp/lab01-query.headers -o /tmp/lab01-query.body --get --data-urlencode 'lab_probe=%ZZ' http://127.0.0.1:8001/
   printf '%s\n' '--- baseline status/headers ---'
   head -n 1 /tmp/lab01-baseline.headers
   grep -iE '^(content-type|content-length|server|location):' /tmp/lab01-baseline.headers
   printf '%s\n' '--- query status/headers ---'
   head -n 1 /tmp/lab01-query.headers
   grep -iE '^(content-type|content-length|server|location):' /tmp/lab01-query.headers
   printf '%s\n' '--- body sizes ---'
   wc -c /tmp/lab01-baseline.body /tmp/lab01-query.body
   printf '%s\n' '--- diagnostic markers ---'
   grep -Ein 'title>|Traceback|Exception Type|Exception Value|settings\.py|urlpatterns|Request Method|Request URL' /tmp/lab01-baseline.body /tmp/lab01-query.body || true
   ```

   head показывает HTTP status line, grep — выбранные заголовки и признаки debug page, wc -c — фактический размер тела. Сравните результаты вручную; отсутствие совпадений grep не заменяет просмотр HTML title и всего обезличенного тела.

4. Зафиксировать вывод по фактическим ответам. Команда создаёт текстовую запись, которую затем можно приложить к паспорту тест-кейса:

   ```bash
   printf '%s\n' 'LAB-01: DEBUG information disclosure через проверенные внешние ошибки не подтверждён; traceback и внутренние сведения в ответах не обнаружены.' | tee /tmp/lab01-blackbox-conclusion.txt
   ```

   Используйте эту формулировку только если оба ответа действительно не содержат traceback и внутренних сведений. Если маркеры найдены, замените текст на конкретные наблюдения и приложите обезличенные артефакты. Не создавайте исключение искусственным повреждением БД.

### 3.2 Подтверждение

Положительный результат — ответ содержит подробную Django debug page с внутренними деталями. Сохранить минимальный обезличенный фрагмент, замаскировать SECRET_KEY, tokens, cookies и пользовательские данные. Только после этого переходить к Whitebox и проверять DEBUG/configuration.

### Командный сценарий: разведка и baseline

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS -i http://127.0.0.1:8001/healthz/
curl -sS -i http://127.0.0.1:8001/__lab01_missing_not_found__/
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет GET запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl -sS -i http://127.0.0.1:8001/healthz/` — Отправляет GET запрос на `http://127.0.0.1:8001/healthz/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl -sS -i http://127.0.0.1:8001/__lab01_missing_not_found__/` — Отправляет GET запрос на `http://127.0.0.1:8001/__lab01_missing_not_found__/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.


Третий запрос создаёт безопасный 404. Подтверждение — Django technical 404 с URL patterns, Request Method/URL или traceback; обычный 404 не подтверждает DEBUG disclosure.


### 3.3 Эксплуатация уязвимости в Blackbox

Эксплуатация ограничена получением диагностической страницы на локальном стенде. Не вызывайте искусственные ошибки через POST, повреждение данных или изменение конфигурации.

```bash
curl -sS -D lab01-exploit.headers -o lab01-exploit.html http://127.0.0.1:8001/__blackbox_lab01_missing__/
head -n 1 lab01-exploit.headers
grep -Ein 'Django tried these URL patterns|Request Method|Request URL|Exception Type|settings\.py|urlpatterns' lab01-exploit.html
```

Команда создаёт только GET-запрос к отсутствующему пути. Эксплуатация подтверждена только если тело действительно раскрывает внутреннюю структуру Django; стандартный 404 означает, что удалённое использование DEBUG через этот вектор не доказано. Сохраните обезличенный ответ и не копируйте SECRET_KEY или cookies в отчёт.

## 4. Whitebox — установление первопричины

1. Изучите config/settings_vulnerable.py и фактический DJANGO_SETTINGS_MODULE процесса web. Поиск показывает только имена параметров, не значения секретов:

   ```bash
   rg -n 'DEBUG|ALLOWED_HOSTS|ROOT_URLCONF|MIDDLEWARE|handler404|handler500' config/settings_vulnerable.py config/settings.py
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import os; print('DJANGO_SETTINGS_MODULE=', os.environ.get('DJANGO_SETTINGS_MODULE', '<unset>'))"
   ```

2. Проверьте эффективные значения DEBUG, ALLOWED_HOSTS, ROOT_URLCONF. Команда печатает только настройки, необходимые для оценки DEBUG exposure:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG); print('ALLOWED_HOSTS=', settings.ALLOWED_HOSTS); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"
   ```

3. Установите, какие middleware и обработчики ошибок активны:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('MIDDLEWARE='); print('\\n'.join(settings.MIDDLEWARE)); print('HANDLER404=', getattr(settings, 'handler404', '<default>')); print('HANDLER500=', getattr(settings, 'handler500', '<default>'))"
   ```

4. Сопоставьте traceback из HTTP-ответа с модулем и строкой исходного кода. Сначала найдите соответствующий request в логах контейнера, затем откройте только упомянутый исходный файл:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml logs --tail=150 web | grep -Ein 'Traceback|Exception|__recon_missing_not_found__|__lab01_missing_not_found__' || true
   ```

   Если приложение не пишет traceback в server log, зафиксируйте отсутствие серверного события; не создавайте исключение искусственным повреждением БД.

5. Проверьте, не является ли раскрытие результатом отдельного debug endpoint или reverse proxy, а не Django DEBUG:

   ```bash
   rg -n 'DEBUG|debug_toolbar|technical_404|technical_500|error_page|proxy_intercept_errors|handler404|handler500' config nginx transfer
   ```

   Сопоставьте найденные настройки с фактическим HTTP-ответом. Одного совпадения строки DEBUG в файле недостаточно для подтверждения внешней экспозиции.

Команда для фиксации эффективного значения:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `exec` запускает команду в работающем контейнере.


## 5. Эксплуатация и доказательство

Эксплуатация в рамках этой LAB — получение debug-страницы через обычный HTTP-запрос, не извлечение секретов. Сопоставьте один запрос и один ответ, укажите, какие именно сведения раскрыты и кому доступен endpoint (анонимно или после входа).

### Командный сценарий: безопасное подтверждение и доказательства

```bash
curl -sS http://127.0.0.1:8001/__lab01_missing_not_found__/ | grep -Ein 'Django tried these URL patterns|URLconf|urlpatterns|Request Method|Request URL|Exception Type|Exception Value|Traceback'
curl -sS -D lab01-debug.headers -o lab01-debug.html http://127.0.0.1:8001/__lab01_missing_not_found__/
sha256sum lab01-debug.headers lab01-debug.html
```

**Пояснение каждой команды:**

- `curl -sS http://127.0.0.1:8001/__lab01_missing_not_found__/ | grep -Ein 'Django tried these URL patterns|URLconf|urlpatterns|Request Method|Request URL|Exception Type|Exception Value|Traceback'` — Отправляет GET запрос на `http://127.0.0.1:8001/__lab01_missing_not_found__/`. `-sS` скрывает progress meter, но показывает сетевые ошибки.
- `curl -sS -D lab01-debug.headers -o lab01-debug.html http://127.0.0.1:8001/__lab01_missing_not_found__/` — Отправляет GET запрос на `http://127.0.0.1:8001/__lab01_missing_not_found__/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-D` сохраняет response headers в указанный файл; `-o` сохраняет response body в указанный файл.
- `sha256sum lab01-debug.headers lab01-debug.html` — `sha256sum` вычисляет SHA-256 перечисленных файлов, чтобы связать доказательства с паспортом тест-кейса.


Первая команда выделяет диагностические признаки, вторая сохраняет ответ, третья фиксирует хэши. Перед публикацией удалите из доказательств случайные секреты и cookies.


## 6. Оценка риска

- **CWE-215:** Insertion of Sensitive Information Into Debugging Code.
- Конфиденциальность: возможное раскрытие путей, структуры приложения, фрагментов исходного кода и диагностических значений.
- Целостность/доступность: сама debug-страница их не подтверждает.
- Условия: доступность ошибки и возврат диагностической страницы клиенту.
- Не утверждайте, что DEBUG автоматически раскрывает все секреты: перечисляйте только наблюдавшиеся данные.

## 7. Рекомендации по устранению уязвимости и повторная проверка

1. Установить DEBUG=False в production-конфигурации. После изменения проверьте наличие явного значения в исправленной конфигурации, не полагаясь только на файл vulnerable settings:

   ```bash
   rg -n '^[[:space:]]*DEBUG[[:space:]]*=' config/settings.py config/settings_production.py config
   ```

2. Хранить секреты в окружении/secret store, не в исходниках. Для проверки конфигурации используйте только безопасный индикатор наличия, не печатайте значение SECRET_KEY:

   ```bash
   docker compose -f compose.yaml exec web python manage.py shell -c "from django.conf import settings; print('SECRET_KEY_SET=', bool(settings.SECRET_KEY)); print('SECRET_KEY_LENGTH=', len(settings.SECRET_KEY))"
   ```

3. Настроить корректные ALLOWED_HOSTS, безопасную обработку 404/500 и серверное журналирование. Команда показывает только связанные настройки и не раскрывает секреты:

   ```bash
   rg -n 'ALLOWED_HOSTS|handler404|handler500|LOGGING|DEBUG' config nginx
   ```

4. Перезапустить исправленную конфигурацию. Команды выполняются из корня checkout на Docker-хосте:

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml down
   docker compose -f compose.yaml up -d --build
   docker compose -f compose.yaml ps
   ```

5. Повторить тот же запрос: ожидается стандартная 404/500 без traceback и внутренних путей:

   ```bash
   curl -sS -D /tmp/lab01-fixed.headers -o /tmp/lab01-fixed.body http://127.0.0.1:8000/__recon_missing_not_found__/
   head -n 1 /tmp/lab01-fixed.headers
   grep -Ein 'Traceback|Exception Type|Exception Value|settings\.py|urlpatterns|Request Method|Request URL' /tmp/lab01-fixed.body || true
   wc -c /tmp/lab01-fixed.body
   ```

6. Проверить, что диагностические подробности доступны только в локальной разработке и не отдаются внешнему клиенту. Сверьте effective DEBUG и повторите безопасный GET:

   ```bash
   docker compose -f compose.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG)"
   curl -sS -i http://127.0.0.1:8000/__recon_missing_not_found__/
   ```

   Ожидается DEBUG=False и стандартная ошибка без внутренней диагностики. Если production settings имеют другое имя, используйте фактический модуль, который указан в контейнере.

### Командный сценарий: Whitebox-проверка и retest

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"
docker compose -f compose.yaml -f compose.vulnerable.yaml down
docker compose -f compose.yaml up -d --build
curl.exe -sS -i http://127.0.0.1:8000/
curl.exe -sS -i http://127.0.0.1:8000/__lab01_missing_not_found__/
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('DEBUG=', settings.DEBUG); print('ROOT_URLCONF=', settings.ROOT_URLCONF)"` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `exec` запускает команду в работающем контейнере.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml down` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `down` останавливает и удаляет контейнеры этого Compose-проекта.
- `docker compose -f compose.yaml up -d --build` — Команда Docker Compose управляет тестовым профилем. `-f` объединяет базовый Compose-файл с vulnerable overlay; `up` запускает сервисы; `--build` пересобирает образы; `-d` запускает в фоне.
- `curl.exe -sS -i http://127.0.0.1:8000/` — Отправляет GET запрос на `http://127.0.0.1:8000/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.
- `curl.exe -sS -i http://127.0.0.1:8000/__lab01_missing_not_found__/` — Отправляет GET запрос на `http://127.0.0.1:8000/__lab01_missing_not_found__/`. `-sS` скрывает progress meter, но показывает сетевые ошибки; `-i` включает HTTP status и response headers в вывод.


Уязвимый профиль должен показать DEBUG=True. После remediation ожидается стандартная error page без диагностических деталей. Не выводите SECRET_KEY.


## 8. Автоматизированная проверка

В изолированном `broken-lab-dast` workflow выполняется GET на случайный отсутствующий путь. Критерий подтверждения — HTTP 404 с Django debug-страницей, перечнем URL patterns и именем `config.vulnerable_urls`. Проверка не извлекает значения настроек и не создаёт изменяющих операций.

## 9. Материалы для отчётной документации

Таблица: дата; URL; метод; статус; анонимная/аутентифицированная сессия; наблюдавшиеся диагностические поля; первопричина; исправление; статус ретеста.

**Шаблон вывода (заполнить фактическими данными):**

> В ходе Blackbox-разведки было исследовано поведение приложения при обращении к отсутствующему маршруту. Ответ [статус] содержал [конкретные диагностические сведения]. На этапе Whitebox-анализа установлено, что причиной являлось [фактическая настройка/обработчик]. После изменения конфигурации повторный запрос вернул [фактический результат], диагностическая информация клиенту более не раскрывалась.

## 10. Доказательства и воспроизводимость

Приложить обезличенные request/response, скриншот страницы ошибки, вывод команды эффективной конфигурации, commit SHA до/после и результаты ретеста. Все временные метки привести к одной временной зоне.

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
sha256sum lab01-debug.headers lab01-debug.html
```

`sha256sum` вычисляет хэш каждого сохранённого HTTP-артефакта. В паспорт перенесите точные URL/методы из команд, ожидаемый результат — из критерия этого LAB, фактический — только из полученных ответов, а статус «подтверждено» ставьте лишь после положительного и отрицательного контроля. В «Доказательства» укажите имена файлов, SHA-256 и timestamp; cookie jars, пароли и секреты не прикладывайте. CVSS не выводите автоматически из CWE/CVE: до оценки фактического воздействия используйте NOT_SCORED.



Заполнить по фактическому прогону. Ожидаемые результаты не выдавать за полученные.

| Поле | Значение для отчёта |
|---|---|
| ID / название | LAB-01 — Раскрытие диагностической информации Django при DEBUG=True |
| Объект / версия | Playlist Bridge, ветка broken, commit [SHA], стенд [адрес/конфигурация] |
| Методика | Blackbox-разведка → проверка гипотезы → Whitebox-анализ → исправление → retest |
| Точка входа | GET неизвестного URL; [фактический маршрут] |
| CWE / CVE | CWE-215; CVE отсутствует / неприменима |
| OWASP WSTG | WSTG v4.2: WSTG-ERRH-01 — Improper Error Handling. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | NOT_SCORED — итоговый score не назначен до ручной проверки реального объёма раскрываемой DEBUG-информации и контекста доступности; не выводить оценку только из включённого DEBUG. |
| Актив и данные | [какие сведения фактически раскрыты] |
| Предусловия / привилегии | [доступность маршрута, роль, необходимость аутентификации] |
| Разведка | [проверенные маршруты, baseline-коды, заголовки, ошибки] |
| Гипотеза | [что предполагалось до теста] |
| Инструменты и версии | [curl/браузер DevTools; Burp — необязательный инструмент, версии] |
| Шаги | [точная последовательность запросов] |
| Ожидаемый результат | [что ожидалось при DEBUG=True] |
| Фактический результат | [статус, диагностические блоки, пути, traceback — только увиденное] |
| Доказательства | [E-01 request/response, скриншот, timestamp, SHA-256] |
| Статус | [подтверждено / частично / не подтверждено] |
| Whitebox-причина | [файл, настройка, обработчик, фрагмент кода] |
| Влияние CIA | [конкретное влияние на конфиденциальность/целостность/доступность] |
| Ограничения | [что не раскрывалось и не проверялось] |
| Риск | [вероятность, влияние, используемая шкала и обоснование] |
| Исправление | DEBUG=False, безопасные error handlers, контроль конфигурации |
| Retest | [тот же запрос после исправления, HTTP-статус и тело] |
| Регрессия | [проверка штатных 404/500 и доступности приложения] |
| Итог | [вывод только в пределах доказанного] |

**Шаблон описания результата:** «В рамках LAB-01 была проверена обработка неизвестных URL. Запрос [URL] вернул [фактический результат]. Blackbox-наблюдение подтвердило [сведения]. Whitebox-анализ выявил [настройка/первопричина]. Уязвимость классифицирована как CWE-215. После исправления [изменение] повторный запрос вернул [результат], что [подтвердило/не подтвердило] устранение проблемы».

**Реестр приложений:** E-01 обезличенный HTTP request/response; E-02 заметки разведки; E-03 фрагмент конфигурации/commit; E-04 diff исправления; E-05 результат ретеста. Для каждого артефакта указать имя, дату, SHA-256 и что именно он доказывает.

## Очистка локальных evidence-файлов

Удалите только файлы, созданные командами этой LAB. Не удаляйте checkout или общие cookie jars:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt /tmp/lab01-baseline.headers /tmp/lab01-query.headers /tmp/lab01-blackbox-conclusion.txt lab01-exploit.headers lab01-exploit.html lab01-debug.headers lab01-debug.html /tmp/lab01-fixed.headers /tmp/lab01-baseline.body /tmp/lab01-query.body /tmp/lab01-fixed.body
```
