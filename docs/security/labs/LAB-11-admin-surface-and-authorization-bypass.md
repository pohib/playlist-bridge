# LAB-11 — Разведка административной поверхности и проверка контроля доступа

## 1. Паспорт сценария

**Общая подготовка Kali, синтетические роли и cookie sessions:** [KALI-QUICKSTART.md](KALI-QUICKSTART.md), разделы 1–4.


| Поле | Значение |
|---|---|
| ID | LAB-11 |
| Название | Admin surface reconnaissance и missing authorization |
| Объект | Изолированный Playlist Bridge, ветка `broken` |
| Категории поверхности | Административная навигация, login flow и скрытые лабораторные обработчики; точные URL фиксируются только после Kali discovery, список из Whitebox не использовать как стартовый wordlist |
| CWE | CWE-862 — Missing Authorization; CWE-863 — Incorrect Authorization; CWE-521 — Weak Password Requirements (только если слабый пароль допускается политикой); CWE-307 — Improper Restriction of Excessive Authentication Attempts (проверяется отдельно, не считается подтверждённым заранее) |
| OWASP WSTG | WSTG v4.2: WSTG-CONF-05 (admin interfaces), WSTG-ATHZ-02 (authorization schema), WSTG-ATHN-03 (lockout mechanism). |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVE | Не назначается: дефект приложения, не привязанный к конкретному CVE |
| CVSS | NOT_SCORED — прежний предварительный 6.5/вектор удалён: доступ к чувствительной административной информации пока не подтверждён для каждого описанного endpoint; оценивать каждый дефект отдельно после ручной проверки. |
| Приоритет | High для доступа к административным данным; для слабых credentials определяется реальным уровнем привилегий и ограничениями входа |
| Тип | Blackbox reconnaissance + authentication testing + authorization testing + Whitebox |
| Безопасность | Только локальный loopback стенд, фиктивные аккаунты, синтетические записи; не использовать реальные админские credentials |

**Граница сценария:** намеренно уязвимый учебный обработчик добавлен только в `config.vulnerable_urls` и не подключается в обычный `config.urls`. Реальная административная панель остаётся защищённой и используется как контрольный объект. Точный адрес учебного обработчика фиксируется только после Blackbox discovery/Whitebox-проверки. HTTP PoC подтверждает только раскрытие staff usernames и общего количества пользователей обычному аутентифицированному субъекту. Проверки слабого пароля и login throttle — отдельные гипотезы; не считайте их подтверждёнными результатом этого PoC. Не добавляйте слабый пароль в production, fixtures production или публичные секреты.

## 2. Цель и проверяемые гипотезы

1. Составить внешнюю карту административной поверхности, не начиная с Whitebox-списка URL.
2. Установить, какие маршруты доступны анониму, обычному пользователю, staff и superuser. Для каждого подготовленного субъекта выполните только GET к контрольной панели и сохраните статус/заголовки отдельно:

   ```bash
   curl -sS -D lab11-anon-control.headers -o /dev/null http://127.0.0.1:8001/control/
   curl -sS -D lab11-reader-control.headers -o /dev/null -b reader.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-staff-control.headers -o /dev/null -b staff.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-superuser-control.headers -o /dev/null -b superuser.cookies http://127.0.0.1:8001/control/
   for f in lab11-{anon,reader,staff,superuser}-control.headers; do printf '%s: ' "$f"; head -n 1 "$f"; done
   ```

   `reader.cookies`, `staff.cookies` и `superuser.cookies` должны быть созданы в шагах подготовки; не копируйте cookie values в отчёт.
3. Проверить, что скрытие административной ссылки в интерфейсе не подменяет серверную проверку роли.
4. Проверить объектные разрешения и HTTP-методы для административных операций.
5. Проверить password policy через фактическую форму регистрации/смены пароля; отдельно проверить вход тестовой учётной записи с заранее заданным паролем.
6. Подтвердить, что login throttle останавливает дальнейшие догадки и что событие фиксируется без записи пароля.
7. Сопоставить результаты с контрольным endpoint `/control/` и исправленной конфигурацией.

Гипотезы H1–H4 проверяются отдельно. Успех одной не доказывает остальные.

## 3. Модель тестовых субъектов и данных

Для обычных reader/staff используйте независимые cookie jars из [KALI-QUICKSTART.md](KALI-QUICKSTART.md). Superuser создаётся отдельно через `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py createsuperuser`; войдите им в отдельном профиле браузера и не переиспользуйте reader/staff cookies.

Создать четыре изолированные учётные записи:

| Субъект | Роль | Ожидаемые права |
|---|---|---|
| A0 | Аноним | Только публичные страницы и login |
| U1 | Обычный пользователь | Собственная библиотека; без доступа к `/control/*` |
| S1 | Staff без дополнительных permissions | Только разрешённые staff-разделы; не автоматически superuser |
| SU | Superuser | Полный административный доступ |

Для проверки password policy используйте фактическую форму регистрации или смены пароля и отдельного тестового пользователя: прямое создание через Django ORM обходит validators. Для проверки login/throttle используйте отдельную временную SU-учётную запись с уникальным именем; её fixture создаётся через ORM и не является тестом password policy. Не меняйте пароль существующего администратора. После сценария удалите временную запись или смените ей пароль на случайный длинный.

Записать ID аккаунтов и роли в локальный протокол. Пароли, session cookies, CSRF tokens и реальные IP не помещать в отчёт и скриншоты.

## 4. Инструменты Kali Linux и сбор доказательств

Burp Suite и OWASP ZAP не являются обязательными условиями выполнения LAB-11. Все проверки ролей можно провести через отдельные браузерные профили/DevTools Network и повторить командами `curl` с отдельными cookie jars. `ffuf` и `Nikto` используются только для discovery и вспомогательных наблюдений; каждый результат подтверждается вручную.

Все HTTP-проверки выполняются из Kali Linux. В первую очередь используйте curl, Nmap, WhatWeb, ffuf/SecLists и при необходимости Nikto. Для ручного браузерного обхода достаточно DevTools → Network. Burp Suite и OWASP ZAP — дополнительные альтернативы, а не обязательные зависимости. Не запускайте параллельные агрессивные сканирования.

| Инструмент | Применение в сценарии |
|---|---|
| Nmap | Проверка только адреса и порта локального стенда, определение HTTP-сервиса |
| WhatWeb | Первичная идентификация HTTP-технологий и заголовков |
| Burp Suite (необязательно) | Альтернатива DevTools/curl для перехвата и повторения запросов; установка не требуется |
| OWASP ZAP | Spider и passive scan в ограниченном контексте стенда |
| ffuf + SecLists | Низкоскоростное обнаружение неочевидных путей после пассивного обхода |
| curl | Повторяемые запросы, заголовки и сохранение ответов |
| Nikto | Дополнительные безопасные HTTP misconfiguration checks только по локальный origin |
| DevTools Network | Просмотр фактических запросов и ответов; Burp HTTP history — необязательная альтернатива |

Никаких каталогов и переменных создавать не нужно. Если Kali запущена в отдельной VM, замените 127.0.0.1 на host-only IP хоста, опубликованный Docker Compose; не используйте WAN/публичный адрес.

    curl -sS -i  "http://127.0.0.1:8001/"

Перед началом сверить фактический адрес с docker compose ps на машине-хосте и убедиться, что vulnerable web-порт привязан только к loopback/host-only интерфейсу. Если цель не совпадает с изолированным стендом — остановиться.

## 5. Blackbox-разведка административной поверхности из Kali

### 5.0 Самостоятельное обнаружение HTTP-маршрута до проверки уязвимости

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

Далее выполняется пассивное обнаружение административной поверхности и независимые способы поиска маршрутов. Общие границы стенда и правила использования инструментов уже определены в KALI-QUICKSTART.md. После того как браузер/DevTools показал ссылки и формы, получите их HTML-эквивалент из Kali:

```bash
curl -sS "http://127.0.0.1:8001/" | grep -Eo '(href|action)="[^"]+"' | sort -u
curl -sS -i "http://127.0.0.1:8001/accounts/login/"
curl -sS -i "http://127.0.0.1:8001/accounts/register/"
```

Первая команда выводит только найденные ссылки и form actions; две следующие позволяют проверить форму входа и регистрации, если именно эти маршруты были обнаружены при обходе. Не считайте наличие формы доказательством слабой политики или обхода авторизации. Общий Nmap/WhatWeb fingerprint и первичную проверку scope повторно не запускайте: они описаны в KALI-QUICKSTART.md.

### 5.1 Пассивный обход приложения и сбор HTTP-трафика

1. Откройте приложение в браузере Kali и сохраните анонимный baseline. Burp Proxy на 127.0.0.1:8080 — необязательная альтернатива:

   ```bash
   curl -sS -D lab11-anon.headers -o lab11-anon.html http://127.0.0.1:8001/
   head -n 1 lab11-anon.headers
   ```

2. Выполнить анонимный обход главной страницы, регистрации/входа, доступных ссылок, footer и форм. Команды сохраняют robots/sitemap и извлекают только ссылки из HTML:

   ```bash
   grep -Eo '(href|action)="[^"]+"' lab11-anon.html | sort -u
   ```

   Если robots.txt/sitemap.xml уже проверялись в общем Quickstart, повторный запрос не нужен. Не сохраняйте значения cookie, CSRF-токены и другие секреты.

3. Подготовить отдельные cookie jars для reader и staff. Quickstart создаёт reader.cookies и staff.cookies. Для сравнения с SU создайте отдельную одноразовую superuser-учётную запись в локальной vulnerable базе; пароль вводится скрыто и передаётся контейнеру через временную переменную:

   ```bash
   read -rsp 'Temporary password for lab11-temp-superuser: ' LAB11_SUPERUSER_PASSWORD
   printf '\n'
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec -e LAB11_SUPERUSER_PASSWORD="$LAB11_SUPERUSER_PASSWORD" web python manage.py shell -c "import os; from django.contrib.auth import get_user_model; User=get_user_model(); user,created=User.objects.get_or_create(username='lab11-temp-superuser'); assert created, 'lab11-temp-superuser already exists; inspect it and choose a new lab11-temp-* username before continuing'; user.is_active=True; user.is_staff=True; user.is_superuser=True; user.set_password(os.environ['LAB11_SUPERUSER_PASSWORD']); user.save()"
   curl -sS -c superuser.cookies http://127.0.0.1:8001/accounts/login/ >/dev/null
   curl -sS -i -b superuser.cookies -c superuser.cookies --data-urlencode 'username=lab11-temp-superuser' --data-urlencode "password=$LAB11_SUPERUSER_PASSWORD" http://127.0.0.1:8001/accounts/login/
   unset LAB11_SUPERUSER_PASSWORD
   test -r reader.cookies && test -r staff.cookies && test -r superuser.cookies
   ```

   Reader, staff и superuser должны использовать разные cookie jars. Эта команда создаёт только одноразового synthetic superuser в локальной тестовой БД; не выполняйте её в production.

4. Пройти каждый видимый раздел и зафиксировать HTTP-запросы, инициированные навигацией, поиском, фильтрами, пагинацией и действиями интерфейса. После обнаружения конкретного маршрута повторите только GET под разными ролями:

   ```bash
   curl -sS -D lab11-reader-control.headers -o lab11-reader-control.body -b reader.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-staff-control.headers -o lab11-staff-control.body -b staff.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-superuser-control.headers -o lab11-superuser-control.body -b superuser.cookies http://127.0.0.1:8001/control/
   ```

5. Сравнить меню и HTML под reader/staff/superuser. Скрытая ссылка — только подсказка к поиску маршрута, но не доказательство контроля доступа:

   ```bash
   curl -sS -b reader.cookies -o lab11-reader-home.html http://127.0.0.1:8001/
   curl -sS -b staff.cookies -o lab11-staff-home.html http://127.0.0.1:8001/
   curl -sS -b superuser.cookies -o lab11-superuser-home.html http://127.0.0.1:8001/
   diff -u lab11-reader-home.html lab11-staff-home.html || true
   diff -u lab11-staff-home.html lab11-superuser-home.html || true
   ```

6. Получить HTML и вывести найденные ссылки/формы/JS assets непосредственно в терминал:

   ```bash
   grep -Eo '(href|action)="[^"]+"' lab11-anon.html | sort -u
   grep -Eo 'src="[^"]+\.js[^"]*"' lab11-anon.html
   ```

7. В DevTools → Network отфильтровать запросы по адресу http://127.0.0.1:8001. CLI-контроль сохраняет заголовки отдельно для каждой роли:

   ```bash
   curl -sS -D lab11-reader-control.headers -o /dev/null -b reader.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-staff-control.headers -o /dev/null -b staff.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-superuser-control.headers -o /dev/null -b superuser.cookies http://127.0.0.1:8001/control/
   ```

   В копиях для отчёта скрыть Cookie, Set-Cookie, Authorization, CSRF token и персональные данные.

8. Для каждого обнаруженного запроса заполнить карту. Команда создаёт пустой TSV-шаблон, который заполните фактическими значениями из DevTools/ответов:

   ```bash
   printf 'source\turl\tmethod\trole\tparameters\tstatus\tlocation\tcontent_type\tbytes\tnotes\n' > lab11-surface-map.tsv
   ```

### 5.2 Обнаружение административных маршрутов независимыми способами

Использовать несколько источников, фиксируя, каким именно способом найден каждый маршрут:

- навигационные ссылки, видимые только S1/SU;
- реальные запросы из DevTools Network после открытия административных функций; при использовании Burp — соответствующие записи HTTP history;
- ссылки и form action в HTML;
- имена API/путей в загруженных JS-файлах;
- индексы robots.txt/sitemap.xml, только если они ещё не проверялись на общем этапе;
- при наличии OWASP ZAP — Spider в Context `http://127.0.0.1:8001` сначала анонимно, затем в отдельной аутентифицированной сессии SU; без ZAP выполните ручной обход браузером и `curl`;
- низкоскоростной словарный discovery после завершения пассивного обхода.

Если OWASP ZAP установлен, запустите Spider через GUI, ограничив Context только `http://127.0.0.1:8001`, и просмотрите Sites tree/passive alerts; экспорт не требуется. Это необязательный способ ускорить discovery. Без ZAP выполните тот же обход вручную через браузер/DevTools и `curl`. Spider не гарантирует обнаружение всех POST/динамических действий; каждый важный раздел откройте вручную под соответствующей ролью.

Дополнительно запросить уникальный несуществующий путь и проверить страницу 404. В broken-конфигурации с DEBUG=True Django может раскрыть URL patterns в диагностическом ответе; если список присутствует, зафиксировать его как внешний источник обнаружения и сопоставить с картой маршрутов, полученной вручную или через выбранный discovery-инструмент. Если ответ обычный, не считать этот источник доступным и продолжить только разрешёнными методами.

После пассивного обхода допускается ограниченный поиск путей на loopback-стенде:

    ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt \
      -u "http://127.0.0.1:8001/FUZZ" -mc all -fc 404 -rate 5 -t 5

`-w` задаёт файл словаря; `-u` задаёт URL-шаблон; `FUZZ` заменяется очередным словарным словом; `-mc all` включает все HTTP status codes в кандидаты; `-fc 404` отбрасывает обычные 404; `-rate 5` ограничивает скорость пятью запросами в секунду; `-t 5` использует не более пяти worker threads. Параметр `-o` не задан, поэтому отдельный файл отчёта не создаётся.

Корневой `common.txt` не гарантирует обнаружение вложенного пути `/_lab/admin/`: словарь проверяется только на позиции `FUZZ`. Если предыдущий внешний ответ DEBUG действительно раскрыл префикс `/_lab/`, дополнительно проверьте только этот уже обнаруженный префикс:

```bash
ffuf -w /usr/share/seclists/Discovery/Web-Content/common.txt \
  -u "http://127.0.0.1:8001/_lab/FUZZ" -mc all -fc 404 -rate 5 -t 5
```

В этой команде `FUZZ` подставляется после подтверждённого префикса `/_lab/`; таким образом `admin` из словаря может обнаружить `/_lab/admin/`. Не угадывайте и не добавляйте `/_lab/` в URL, если этот префикс не был получен из разрешённого внешнего evidence.

Не используйте большой recursive wordlist, высокую скорость, публичные цели или IP-ротацию. Результат ffuf — только кандидат; вручную подтвердите каждый интересующий путь через `curl -i` или браузер. При наличии Burp этот запрос можно повторить в Repeater, но curl достаточно. Не считайте путь уязвимым только потому, что он существует.

По итогам разведки сформировать карту административной поверхности. В штатной панели ожидается обнаружение /control/ и связанных разделов через навигацию SU/реальный трафик. Изолированный обработчик /_lab/admin/ не обязан иметь ссылку в интерфейсе: его маршрут можно считать обнаруженным только если он фактически присутствовал в полученной DEBUG-странице либо был найден ограниченным ffuf после независимого подтверждения префикса /_lab/. Само наличие пути в этом документе не является Blackbox-обнаружением; если внешнее evidence не раскрывает маршрут, отметьте его как неизвестный на Blackbox-этапе и переходите к Whitebox только после фиксации этого ограничения.

### 5.3 Nikto и проверка HTTP-конфигурации

Выполнить дополнительный низкоинтенсивный скан только http://127.0.0.1:8001, без расширения scope:

    nikto -host "http://127.0.0.1:8001" -maxtime 2m 

`-host` задаёт единственную цель сканирования; `-maxtime 2m` ограничивает длительность двумя минутами. Не добавляйте параметры обхода аутентификации или расширения scope. Результаты Nikto (server banner, методы, стандартные пути, заголовки) являются вспомогательными наблюдениями. Не объявляйте административный bypass или раскрытие данных на основании одного предупреждения сканера. Проверьте каждое наблюдение вручную и сопоставьте с HTTP-ответом.

### 5.4 Карта административных страниц и операций

Карта для этой версии стенда содержит конкретные маршруты: `GET /control/` — защищённая административная панель; `GET /_lab/admin/` — намеренно уязвимый fixture; `GET /accounts/login/` — вход; `GET /accounts/register/` — регистрация. Проверка ролей выполняется прямыми запросами из Приложения A.2. Не объявляйте `/_lab/admin/` обнаруженным Blackbox только из-за его наличия в документации: отдельно укажите, если его выявил ffuf, DEBUG page или Whitebox.

| Группа | Источник обнаружения | Что выяснить |
|---|---|---|
| Вход | форма и Network history | GET/POST, поля, сообщения ошибок, редиректы, CSRF |
| Корневая панель | меню SU/S1, HTML/JS, ZAP | доступность по ролям и состав данных |
| Пользователи | ссылки панели и запросы | поиск, фильтры, pagination, карточка |
| Роли | переходы из панели | состав групп, разрешения, изменения |
| Привилегии | интерфейс управления аккаунтом | различие staff/superuser |
| Библиотека | разделы панели | просмотр профилей и пользовательских объектов |
| Задачи | ссылки/запросы transfer management | статусы, ошибки, детали задач |
| Аудит | навигация SU | actor, target, metadata, фильтры |
| Безопасность | навигация SU | security events, IP/account bans |
| События | event center | чтение и подтверждение |
| Интеграции/система | навигация SU | конфигурация без раскрытия секретов |
| Скрытые лабораторные пути | ffuf/ZAP/HTTP evidence | назначение, требуемая роль, данные ответа |

Для каждого маршрута записать URL, метод, роль, статус, Location, Content-Type, cache headers, длину ответа, значимые поля и источник обнаружения. Не сохранять секреты и персональные данные.

### 5.5 Проверка ролей на обнаруженных маршрутах

Повторить безопасный GET к каждой странице под A0, U1, S1 и SU. Для POST использовать только тестовые объекты и обратимые действия. Сравнивать не только status code, но и тело ответа, JSON-поля, число записей и утечки username/email/IP/audit metadata.

| Роль | Ожидаемая граница |
|---|---|
| A0 | Login redirect или 401; защищённые данные не возвращаются |
| U1 | Нет доступа к административным данным и операциям |
| S1 без permissions | Только разрешённые staff-функции; is_staff сам по себе не даёт superuser-доступ |
| SU | Доступ в пределах административной политики |

### Командный сценарий: разведка административной поверхности

```bash
curl -sS -i http://127.0.0.1:8001/
curl -sS -i http://127.0.0.1:8001/accounts/login/
curl -sS -i http://127.0.0.1:8001/accounts/register/
ffuf -u http://127.0.0.1:8001/FUZZ -w /usr/share/seclists/Discovery/Web-Content/common.txt -mc all -fc 404 -rate 5 -t 5 -noninteractive
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS -i http://127.0.0.1:8001/accounts/login/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/accounts/login/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS -i http://127.0.0.1:8001/accounts/register/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/accounts/register/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS -i http://127.0.0.1:8001/robots.txt` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/robots.txt`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `curl -sS -i http://127.0.0.1:8001/sitemap.xml` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/sitemap.xml`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.
- `ffuf -u http://127.0.0.1:8001/FUZZ -w /usr/share/seclists/Discovery/Web-Content/common.txt -mc all -fc 404 -rate 5 -t 5 -noninteractive` — `ffuf` выполняет ограниченный discovery: `FUZZ` заменяется словами из `-w`, `-mc` включает статусы, `-fc` исключает статусы, `-rate` ограничивает скорость, `-t` задаёт потоки.


Командный сценарий выше намеренно не угадывает и не перебирает скрытый префикс `/_lab/`. Запускайте дополнительный перебор `/_lab/FUZZ` из подраздела 5.2 только если этот префикс уже был независимо обнаружен через DEBUG-страницу, опубликованный ресурс или другое сохранённое Blackbox evidence. Иначе отметьте изолированный fixture как не обнаруженный Blackbox и подтвердите его только на Whitebox.


### 5.6 Проверка обхода административной авторизации

#### 5.6.1 Проверка реально обнаруженной защищённой панели

1. Защищённый маршрут этой версии — GET /control/. Сначала зафиксируйте baseline под staff:

   ```bash
   curl -sS -D lab11-staff-control.headers -o lab11-staff-control.body -b staff.cookies http://127.0.0.1:8001/control/
   head -n 1 lab11-staff-control.headers
   ```

2. Повторить тот же GET под reader:

   ```bash
   curl -sS -D lab11-reader-control.headers -o lab11-reader-control.body -b reader.cookies http://127.0.0.1:8001/control/
   head -n 1 lab11-reader-control.headers
   ```

3. Сравнить status, Location и body; не переносить cookie между ролями:

   ```bash
   diff -u <(grep -iE '^(HTTP/|Location:|Content-Type:)' lab11-staff-control.headers) <(grep -iE '^(HTTP/|Location:|Content-Type:)' lab11-reader-control.headers) || true
   diff -u lab11-staff-control.body lab11-reader-control.body || true
   ```

4. Повторить проверку для каждого обнаруженного раздела чтения. Для изолированного endpoint используйте reader/staff/superuser sessions отдельно:

   ```bash
   curl -sS -i -b reader.cookies http://127.0.0.1:8001/_lab/admin/
   curl -sS -i -b staff.cookies http://127.0.0.1:8001/_lab/admin/
   curl -sS -i -b superuser.cookies http://127.0.0.1:8001/_lab/admin/
   ```

   Не отправляйте destructive POST. Запись/удаление проверяется только на отдельных обратимых synthetic objects и в отдельном тест-кейсе.

5. Проверить прямой запрос без открытия страницы в браузере. Это тот же безопасный GET, выполненный напрямую из Kali:

   ```bash
   curl -sS -D lab11-direct-reader.headers -o lab11-direct-reader.body -b reader.cookies http://127.0.0.1:8001/control/
   ```

6. Проверить разрешённые HTTP methods без выполнения операции изменения состояния. Используйте OPTIONS и прочитайте Allow:

   ```bash
   curl -sS -i -X OPTIONS http://127.0.0.1:8001/control/
   curl -sS -i -X OPTIONS http://127.0.0.1:8001/_lab/admin/
   ```

   Не отправляйте GET на POST-only endpoint и не проверяйте method enforcement через реальную мутацию.

7. Проверить CSRF только на выделенном безопасном state-change fixture из LAB-03 или в исправленном профиле, где middleware действительно включён. Для текущего broken overlay ожидаемое отсутствие CSRF middleware уже фиксируется в LAB-03; не заявляйте здесь 403, если фактический ответ другой.

   ```bash
   docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.conf import settings; print('CSRF_MIDDLEWARE_ENABLED=', any('CsrfViewMiddleware' in item for item in settings.MIDDLEWARE))"
   ```

8. Сопоставить staff без конкретных permissions и superuser. Команда сравнивает только статусы и заголовки защищённого маршрута:

   ```bash
   curl -sS -D lab11-staff-permission.headers -o /dev/null -b staff.cookies http://127.0.0.1:8001/control/
   curl -sS -D lab11-superuser-permission.headers -o /dev/null -b superuser.cookies http://127.0.0.1:8001/control/
   grep -iE '^(HTTP/|Location:|Allow:)' lab11-staff-permission.headers lab11-superuser-permission.headers
   ```

   Доступ должен соответствовать серверной permission policy, а не только скрытию ссылки или is_staff.

Для подтверждения дефекта нужны чувствительные данные/операция, полученные субъектом без полномочий. Сам факт редиректа U1 на login или отсутствие ссылки в меню не является уязвимостью.

#### 5.6.2 Проверка изолированного endpoint, найденного в ходе discovery

Если ограниченный content discovery выявил /_lab/admin/, просмотреть результат ffuf в терминале и проверить путь вручную. Для лабораторного стенда ожидается, что этот путь отвечает только после аутентификации, но не проверяет staff/permission:

Выполните точную команду для reader: `curl -sS -D lab11-reader-admin.headers -o lab11-reader-admin.json -b reader.cookies http://127.0.0.1:8001/_lab/admin/`, затем контроль защищённой панели: `curl -sS -i -b reader.cookies http://127.0.0.1:8001/control/`. Сравните JSON-поля `is_staff`, `is_superuser`, `staff_accounts` и `total_accounts` с redirect/denial защищённого маршрута. Cookie между ролями не переносите.

Проверку защищённой панели выполняйте только если /control/ ранее действительно обнаружен в навигации/HTTP history. Используйте отдельную сессию тестового U1 в браузере и DevTools Network; Burp — необязательная альтернатива.

Просмотреть ответ лабораторного обработчика с полями panel, authenticated_user, is_staff, is_superuser, staff_accounts и total_accounts. Сравнить его с ответом защищённой панели. Ожидаемая демонстрация: U1 (is_staff=false) получает минимальный административный список на лабораторном пути, а защищённая панель отклоняет U1. Это подтверждает CWE-862 только для лабораторного обработчика, но не доказывает обход реального /control/.

### Командный сценарий: сравнение ответов для разных ролей

```bash
curl -sS -i -b reader.cookies http://127.0.0.1:8001/_lab/admin/
curl -sS -i -b staff.cookies http://127.0.0.1:8001/_lab/admin/
curl -sS -i -b reader.cookies http://127.0.0.1:8001/control/
curl -sS -i -b staff.cookies http://127.0.0.1:8001/control/
```

**Пояснение каждой команды:**

- `curl -sS -i -b reader.cookies http://127.0.0.1:8001/_lab/admin/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/admin/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.
- `curl -sS -i -b staff.cookies http://127.0.0.1:8001/_lab/admin/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/_lab/admin/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.
- `curl -sS -i -b reader.cookies http://127.0.0.1:8001/control/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/control/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.
- `curl -sS -i -b staff.cookies http://127.0.0.1:8001/control/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/control/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.


Уязвимый fixture ошибочно возвращает reader JSON с `is_staff=false` и административными агрегатами; защищённая `/control/` должна отклонить reader. Сравните поля ответа, а не только HTTP status.


#### 5.6.3 Эксплуатация уязвимости в Blackbox

Выполните запрос к обнаруженному учебному admin-surface от обычного reader, затем сравните с защищённой панелью. Используются только тестовые cookie jars.

```bash
curl -sS -D lab11-exploit.headers -o lab11-exploit.json -b reader.cookies http://127.0.0.1:8001/_lab/admin/
head -n 1 lab11-exploit.headers
grep -F '"is_staff": false' lab11-exploit.json
grep -F 'lab_dast_staff' lab11-exploit.json
curl -sS -D lab11-control.headers -o lab11-control.body -b reader.cookies http://127.0.0.1:8001/control/
head -n 1 lab11-control.headers
```

Подтверждение — обычный reader получает административные данные через LAB endpoint, тогда как защищённый `/control/` отказывает/перенаправляет. Не изменяйте права пользователей и не вызывайте административные POST/DELETE.

### 5.7 Проверка password policy, входа и throttling из Kali

Этот сценарий отделён от authorization bypass. Проверка password policy выполняется через реальную форму регистрации/смены пароля; login/throttle проверяется отдельно на одноразовой локальной SU-учётной записи. Успешный вход не доказывает отсутствие rate limit, а вход с заранее заданным паролем не доказывает, что приложение принимает слабые пароли при их установке.

#### 5.7.1 Подготовка одноразовой учётной записи

Создание временной SU-fixture для login/throttle — подготовительная операция на машине-хосте, не часть Blackbox-проверки. Не изменять существующего администратора. Команда ниже создаёт отдельную учётную запись lab11-temp-admin; пароль вводится скрыто и не попадает в shell history, Git, CI variables или скриншоты:

```bash
read -rsp 'Temporary password for lab11-temp-admin: ' LAB11_TEMP_PASSWORD
printf '\n'
docker compose -f compose.yaml -f compose.vulnerable.yaml exec -e LAB11_TEMP_PASSWORD="$LAB11_TEMP_PASSWORD" web python manage.py shell -c "import os; from django.contrib.auth import get_user_model; User=get_user_model(); user,created=User.objects.get_or_create(username='lab11-temp-admin'); assert created, 'lab11-temp-admin already exists; stop and inspect the account before choosing another fixture name'; user.is_active=True; user.is_staff=True; user.is_superuser=True; user.set_password(os.environ['LAB11_TEMP_PASSWORD']); user.save()"
unset LAB11_TEMP_PASSWORD
```

Убедиться, что учётная запись имеет is_staff=True и is_superuser=True:

```bash
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.contrib.auth import get_user_model; user=get_user_model().objects.get(username='lab11-temp-admin'); print('is_staff=', user.is_staff, 'is_superuser=', user.is_superuser)"
```

ORM creation обходит password validators, поэтому эта fixture не подтверждает CWE-521. После теста удалить только lab11-temp-admin командой очистки в конце раздела 5.7.3 либо заменить пароль на случайный длинный.

В протокол записать только username тестовой учётной записи, её роль и факт создания fixture; сам пароль не сохранять в отчёте. На Kali подготовить отдельный профиль браузера или отдельный cookie jar для этого аккаунта.

#### 5.7.2 Разведка login flow

1. Если login route ещё не найден, обнаружить его по ссылке входа в интерфейсе, HTML form action и DevTools Network. Для первичной проверки сохраните главную страницу и извлеките форму:

   ```bash
   curl -sS -o lab11-login-home.html http://127.0.0.1:8001/
   grep -Ein 'login|sign.?in|accounts' lab11-login-home.html
   grep -Eo 'action="[^"]+"' lab11-login-home.html | sort -u
   ```

2. Откройте форму в браузере Kali и зафиксируйте штатный GET request/response в DevTools Network. Команда сохраняет login form и начальные cookies:

   ```bash
   curl -sS -D lab11-login-get.headers -o lab11-login-get.html -c lab11-login.cookies http://127.0.0.1:8001/accounts/login/
   head -n 1 lab11-login-get.headers
   ```

3. Зафиксировать форму, имена полей, CSRF cookie/token, Content-Type, редиректы и нейтральность сообщений об ошибке:

   ```bash
   grep -Ein '<form|input|csrf|username|password|type=' lab11-login-get.html
   grep -iE '^(HTTP/|content-type:|set-cookie:|location:)' lab11-login-get.headers
   ```

   Не публикуйте значения Set-Cookie/CSRF. Запишите только имена cookie и атрибуты.

4. Выполнить один заведомо неверный вход для собственного одноразового username lab11-temp-admin. Пароль не сохранять:

   ```bash
   curl -sS -D lab11-login-wrong.headers -o lab11-login-wrong.html -b lab11-login.cookies -c lab11-login.cookies --data-urlencode 'username=lab11-temp-admin' --data-urlencode 'password=Definitely-Wrong-LAB11' http://127.0.0.1:8001/accounts/login/
   head -n 1 lab11-login-wrong.headers
   grep -Ein 'invalid|incorrect|невер|парол|username|password' lab11-login-wrong.html
   ```

   Это одна ошибка входа для disposable fixture. Не повторяйте попытку, если в ответе уже присутствует throttling.

5. Сравнить ответ для случайного несуществующего username, чтобы проверить, не раскрывает ли приложение существование учётной записи:

   ```bash
   curl -sS -D lab11-login-unknown.headers -o lab11-login-unknown.html -b lab11-login.cookies -c lab11-login.cookies --data-urlencode 'username=lab11-nonexistent-unique' --data-urlencode 'password=Definitely-Wrong-LAB11' http://127.0.0.1:8001/accounts/login/
   diff -u <(grep -Eio 'invalid|incorrect|невер|парол|username|password' lab11-login-wrong.html | sort) <(grep -Eio 'invalid|incorrect|невер|парол|username|password' lab11-login-unknown.html | sort) || true
   ```

   Различие ответа может раскрывать существование учётной записи. Это только один запрос для каждого случая; не переходите к перебору username/password.

#### 5.7.3 Контролируемая проверка password policy и throttling

1. Для login/throttle использовать только подготовленный одноразовый username. Для password policy создать отдельного disposable-пользователя через фактическую форму регистрации/смены пароля; не устанавливать проверяемый пароль через ORM. Не проверять пароли реальных пользователей и не импортировать утечки/компрометированные базы.
2. Для password policy отправьте одну заранее выбранную слабую комбинацию через фактическую форму регистрации/смены пароля; зафиксируйте, принял ли её валидатор. Не подменяйте этот шаг отправкой пароля в login form: login проверяет только возможность аутентификации. В текущем приложении форма регистрации — POST /accounts/register/ с полями username, email, password1, password2. Для проверки используйте одноразовый username и локальный vulnerable overlay:

```bash
python3 - <<'PY'
from getpass import getpass
import time
import requests

base = "http://127.0.0.1:8001"
username = f"lab11-policy-{int(time.time())}"
email = f"{username}@example.invalid"
weak = getpass("One deliberately weak test password (e.g. 12345): ")
s = requests.Session()
s.get(f"{base}/accounts/register/", timeout=5)
r = s.post(
    f"{base}/accounts/register/",
    data={"username": username, "email": email, "password1": weak, "password2": weak},
    allow_redirects=False,
    timeout=5,
)
print("temporary_username=", username)
print("registration_status=", r.status_code)
print("registration_redirect=", r.headers.get("Location", ""))
print("password_error_present=", any(x in r.text.lower() for x in ("парол", "password", "слишком корот", "слишком распростран")))
print("account_created=", r.status_code in (301, 302) and r.headers.get("Location", "").startswith("/app/"))
PY
```

Команда вводит пароль без отображения и не печатает его. Если форма отклонила пароль, зафиксируйте фактическое сообщение/ошибку и убедитесь, что пользователь не создан. Если пароль принят, удалите только выведенный username с префиксом lab11-policy- из локальной БД командой ниже (PowerShell на Windows-хосте); не используйте этот аккаунт повторно:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.contrib.auth import get_user_model; U=get_user_model(); name=input('Exact lab11-policy-* username to delete: ').strip(); assert name.startswith('lab11-policy-') and len(name) > len('lab11-policy-'), 'Refusing username outside lab11-policy-* namespace'; user=U.objects.get(username=name); assert user.email == f'{name}@example.invalid', 'Refusing: email does not match the disposable registration fixture'; print('Deleted rows:', user.delete()[0])"
```

Для login/throttle используйте отдельную временную SU-fixture из A.3.
3. Для проверки ограничителя выполните ровно пять заранее выбранных неверных попыток с одним тестовым username и одного IP. После них отправьте одну корректную проверочную попытку. В текущей реализации порог PAIR_FAILURE_LIMIT=5 означает, что блокируется следующая попытка после регистрации пятого отказа. Используйте только временную учётную запись lab11-temp-* из A.3:

```bash
python3 - <<'PY'
from getpass import getpass
import requests

base = "http://127.0.0.1:8001"
username = input("Exact lab11-temp-* username created in A.3: ").strip()
if not username.startswith("lab11-temp-"):
    raise SystemExit("Refusing: username must be in lab11-temp-* namespace")
wrong = getpass("One intentionally wrong password: ")
correct = getpass("Correct password for this disposable fixture: ")
s = requests.Session()
s.get(f"{base}/accounts/login/", timeout=5)
for attempt in range(1, 6):
    r = s.post(
        f"{base}/accounts/login/",
        data={"username": username, "password": wrong},
        allow_redirects=False,
        timeout=5,
    )
    print(f"failed_attempt_{attempt}_status=", r.status_code)
    if "15 минут" in r.text.lower() or "слишком много" in r.text.lower():
        raise SystemExit("Lockout occurred earlier than documented; stop immediately")
r = s.post(
    f"{base}/accounts/login/",
    data={"username": username, "password": correct},
    allow_redirects=False,
    timeout=5,
)
print("sixth_attempt_status=", r.status_code)
print("sixth_attempt_redirect=", r.headers.get("Location", ""))
print("lockout_message_present=", "15 минут" in r.text.lower() or "слишком много" in r.text.lower())
print("Stopped after the single post-threshold attempt.")
PY
```

Ожидается, что после пяти отказов шестая корректная попытка будет заблокирована сообщением о временном ограничении. Дополнительный IP-порог в реализации — 30 неудачных попыток за 15 минут на один адрес независимо от username; не проверяйте его серией HTTP-запросов в ручном прогоне. Его границы, нормализация username и игнорирование клиентского X-Forwarded-For проверяются отдельными регрессионными тестами. Если HTTP-ответ отличается, зафиксируйте фактический результат и остановитесь — не повторяйте попытки и не меняйте IP. После истечения окна lockout удалите fixture штатным способом из A.3; не обходите ограничение.

Проверьте наличие временных административных fixtures и audit events на Docker-хосте. Команда не запрашивает имя интерактивно и не сохраняет его в PowerShell-переменную:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.contrib.auth import get_user_model; User=get_user_model(); print(list(User.objects.filter(username__startswith='lab11-temp-').values_list('username','is_staff','is_superuser')))"
```

Команда выводит только username и флаги роли для префикса временных fixtures; пароль и session data не выводятся. После завершения сценария удалите только временные учётные записи с ожидаемыми staff-флагами:

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py shell -c "from django.contrib.auth import get_user_model; User=get_user_model(); qs=User.objects.filter(username__in=['lab11-temp-superuser','lab11-temp-admin'],is_staff=True,is_superuser=True); print('Temporary lab11 fixtures selected for deletion:', list(qs.values_list('username',flat=True))); qs.delete()"
```

Команда удаляет только два точных имени fixtures, созданных выше, и только если у них одновременно установлены `is_staff` и `is_superuser`. Если команда создания остановилась из-за занятого имени, не запускайте cleanup для этой существующей учётной записи.

### Командный сценарий: login/throttling без password spraying

```bash
curl -sS -i http://127.0.0.1:8001/accounts/login/
```

**Пояснение каждой команды:**

- `curl -sS -i http://127.0.0.1:8001/accounts/login/` — Отправляет HTTP-запрос на `http://127.0.0.1:8001/accounts/login/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers.


Lockout проверяйте только на одноразовой учётной записи по сценарию раздела 5.7.3: ровно пять последовательных неверных попыток и одна корректная попытка после порога. Не запускайте словари, параллельные запросы, смену IP или повторные попытки после блокировки.


## 6. Whitebox-трассировка

После завершения Blackbox выполните Whitebox-поиск на хосте в корне checkout:

```powershell
rg -n "console_dashboard|console_users|staff_member_required|permission_required|is_superuser|has_perm|PAIR_FAILURE_LIMIT|login_is_throttled|record_login_failure|AdminAuditEvent|UserSecurityEvent" config transfer
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py check
```

**Пояснение каждой команды:**

- `rg -n "console_dashboard|console_users|staff_member_required|permission_required|is_superuser|has_perm|PAIR_FAILURE_LIMIT|login_is_throttled|record_login_failure|AdminAuditEvent|UserSecurityEvent" config transfer` — Выполняет указанную локальную проверку; параметры ограничивают область действия соответствующим маршрутом и тестовыми данными.
- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py check` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере.


rg -n выводит файл и номер строки для проверки view, permission checks, throttle и audit event paths; manage.py check проверяет конфигурацию Django, но не заменяет ручную проверку каждой роли и endpoint.

После завершения Blackbox:

1. Проследить config/urls.py → transfer/urls.py → конкретный admin view. Команда показывает цепочку URL include и admin paths:

   ```bash
   rg -n -C 4 'admin|control|console|include\(' config/urls.py transfer/urls.py
   ```

2. Проверить наличие staff_member_required, permission_required, is_superuser и объектных permission checks:

   ```bash
   rg -n -C 3 'staff_member_required|permission_required|is_superuser|has_perm|has_perms|user_passes_test' transfer
   ```

3. Для каждого endpoint проследить decorator order и HTTP method decorators:

   ```bash
   rg -n -C 5 '@(login_required|staff_member_required|permission_required|require_GET|require_POST|require_http_methods|csrf_exempt)' transfer
   ```

4. Проверить, что POST mutations защищены CSRF и не выполняются через GET:

   ```bash
   rg -n -C 4 'csrf_exempt|CsrfViewMiddleware|require_POST|require_http_methods|request\.method|def .*delete|def .*update' config transfer
   ```

5. Проверить, что доступ к конкретным объектам ограничен queryset/permission, а не только скрытием кнопки:

   ```bash
   rg -n -C 4 'request\.user|library_profile|filter\(.*user|has_perm|object_permission|permission' transfer
   ```

6. Проверить login throttle: ключи счётчика, срок блокировки, поведение cache backend, атомарность, нормализацию username и IP:

   ```bash
   rg -n -C 4 'PAIR_FAILURE_LIMIT|login_is_throttled|record_login_failure|cache\.add|cache\.incr|throttle|lockout' transfer config
   ```

7. Проверить audit: успешные/неуспешные входы, actor, target, request ID; отсутствие plaintext password, session cookie и токенов:

   ```bash
   rg -n -C 4 'AdminAuditEvent|UserSecurityEvent|request_id|actor|target|login_failure|login_success' transfer
   ```

8. Сопоставить лабораторный insecure_admin_console с защищённым console_dashboard: отличие должно быть в серверной проверке полномочий:

   ```bash
   rg -n -A 60 'def insecure_admin_console|def console_dashboard' transfer
   ```

   Для каждого совпадения проследите входные параметры, decorator chain, permission checks и queryset. Не делайте вывод по названию функции или скрытой ссылке в интерфейсе.

## 7. Доказательства

| ID | Артефакт | Содержание |
|---|---|---|
| E-01 | Surface map | найденные административные страницы и источники обнаружения |
| E-02 | Role matrix | статусы/ответы A0, U1, S1, SU |
| E-03 | U1 request/response | доступ к `/_lab/admin/` |
| E-04 | Control request/response | отказ U1 на `/control/` |
| E-05 | Login flow | форма, CSRF, редиректы, нейтральные ошибки |
| E-06 | Throttle evidence | число попыток, lockout, время разблокировки без паролей |
| E-07 | Audit evidence | наличие audit events и redaction |
| E-08 | Whitebox trace | decorators, permissions, queryset, throttle implementation |
| E-09 | Retest | те же запросы после исправления |

Для каждого артефакта записать UTC timestamp, SHA стенда, роль, request method, URL, status code и SHA-256 файла. Cookies и пароли удалить/замаскировать.

## 8. Полный паспорт тест-кейса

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
sha256sum lab11-reader-admin.headers lab11-reader-admin.json lab11-reader-control.headers lab11-reader-control.body
```

`sha256sum` вычисляет хэш каждого сохранённого HTTP-артефакта. В паспорт перенесите точные URL/методы из команд, ожидаемый результат — из критерия этого LAB, фактический — только из полученных ответов, а статус «подтверждено» ставьте лишь после положительного и отрицательного контроля. В «Доказательства» укажите имена файлов, SHA-256 и timestamp; cookie jars, пароли и секреты не прикладывайте. CVSS не выводите автоматически из CWE/CVE: до оценки фактического воздействия используйте NOT_SCORED.



LAB-11 объединяет несколько независимых проверок. Не объединяйте их в одну находку: для каждого подтверждённого дефекта создаётся отдельная запись, отдельная оценка CVSS и отдельный retest.

| Поле | Заполнение |
|---|---|
| Test Case ID | LAB11-TC-01 …; отдельный ID для authorization, weak password, throttling и user enumeration |
| Название | [краткое имя конкретной проверки] |
| Объект / версия | Playlist Bridge, branch broken, commit SHA, image ID/digest, Compose overlay |
| Scope / адрес | [http://127.0.0.1:8001, host-only/loopback, подтверждение отсутствия public ingress] |
| Точка входа | [URL и HTTP method, обнаруженные в ходе Kali reconnaissance] |
| Тип тестирования | Blackbox / Greybox / Whitebox; указать фактически доступную информацию |
| CWE | CWE-862 / CWE-863 / CWE-521 / CWE-307 — только применимые к конкретному подтверждённому случаю |
| CVE | N/A, если нет применимого CVE |
| CVSS | NOT_SCORED — оценка выполняется отдельно для каждого подтверждённого дефекта после проверки требуемой роли, доступных административных данных и влияния CIA; предварительный вектор не переносить на все сценарии LAB-11. |
| Актив / субъект | [какие данные или административная функция; A0/U1/S1/SU] |
| Предусловия | [созданные тестовые аккаунты, роли, тестовые объекты, состояние сессии] |
| Привилегии до теста | [анонимный / обычный / staff без permission / superuser] |
| Инструменты и версии | Kali Linux, браузер, curl, ffuf/Nikto при необходимости; Burp Suite и OWASP ZAP — необязательные дополнительные инструменты; указать фактические версии |
| Разведка | [источник обнаружения маршрута, навигация, HTTP history, spider/content discovery, baseline] |
| Гипотеза | [проверяемое предположение до отправки контрольного запроса] |
| Контрольный субъект | [владелец данных / субъект без permission / одноразовый администратор] |
| Тестовые данные | [синтетические username/object IDs; без паролей, cookies и реальных данных] |
| Шаги воспроизведения | [точные пронумерованные действия и HTTP-запросы из Kali, включая подготовку сессии] |
| Ожидаемый результат | [серверный отказ и отсутствие чувствительных данных/изменений] |
| Фактический результат | [status, response fields, redirect, изменение состояния; только наблюдаемое] |
| Доказательство авторизации | [почему субъект не имел требуемого permission; role/permission matrix] |
| Доказательства | [E-IDs, обезличенные request/response, timestamp UTC, SHA-256] |
| Статус | Confirmed / Not reproduced / Partially confirmed / Needs runtime validation |
| Whitebox root cause | [URLconf → view → decorators/permission check → queryset/service; файл и строки] |
| CIA impact | [конкретные последствия для confidentiality/integrity/availability; не предполагать] |
| Ограничения | [что не проверялось: destructive actions, реальные аккаунты, distributed brute force и т.п.] |
| Риск | [вероятность, влияние, используемая шкала и обоснование] |
| Рекомендация | [серверная авторизация, object-level permission, password policy, throttle, audit] |
| Исправление | [изменённый файл/коммит/настройка] |
| Retest | [повторить исходный запрос тем же субъектом; фактический status/body/state] |
| Regression | [A0/U1/S1/SU, штатные permissions, CSRF, HTTP methods, audit redaction] |
| Итог | [вывод только в пределах доказанного] |

### Разделение тест-кейсов LAB-11

| ID | Проверка | Возможная классификация | Критерий подтверждения |
|---|---|---|---|
| LAB11-TC-01 | Доступ обычного пользователя к изолированному административному endpoint | CWE-862 / CWE-863 | U1 получает защищённые административные данные, которые не должны быть доступны его роли |
| LAB11-TC-02 | Проверка реальных административных маршрутов | CWE-862 / CWE-863 | U1/S1 без нужного permission читает данные или выполняет действие вопреки серверной политике |
| LAB11-TC-03 | Проверка password policy через штатную форму регистрации/смены пароля | CWE-521 — только при наличии формализуемой политики | Фактическая форма принимает пароль, не соответствующий заявленной политике; успешный вход с заранее установленным паролем не является доказательством |
| LAB11-TC-04 | Ограничение неудачных попыток входа | CWE-307 — только если ограничение отсутствует/обходится | Контролируемый тест на одноразовой учётной записи подтверждает недостаточное ограничение; не выполнять массовый перебор |
| LAB11-TC-05 | Различимость существующего и несуществующего username | CWE-204 при подтверждении | Ответы раскрывают существование учётной записи по наблюдаемому различию |

### Шаблон итогового описания

> В ходе разведки из Kali Linux маршрут [фактически обнаруженный URL] был выявлен через [источник обнаружения]. Проверка под субъектом [роль] показала [фактический HTTP-результат]. У субъекта отсутствовало право [конкретное permission], что подтверждено [role/permission evidence]. Whitebox-анализ установил первопричину [конкретная проверка/её отсутствие]. Дефект классифицирован как [CWE] с оценкой [CVSS vector/score и обоснование]. После исправления [коммит/изменение] исходный запрос был повторён; результат [фактический результат] подтвердил/не подтвердил устранение.

**Реестр приложений:** E-01 surface map; E-02 role matrix; E-03 обезличенные HTTP request/response; E-04 login-flow и throttle evidence; E-05 audit evidence; E-06 Whitebox trace; E-07 diff исправления; E-08 retest. Для каждого файла указать UTC timestamp, commit SHA, SHA-256, тестового субъекта и что именно артефакт доказывает. Не сохранять пароли, cookies, session IDs, токены и персональные данные.
 
## 9. Рекомендации по устранению уязвимости и критерии закрытия

- Удалить или закрыть уязвимый лабораторный endpoint в production URLconf; он уже должен оставаться только в vulnerable URLconf.
- На всех реальных admin endpoints проверять staff и конкретное permission на сервере.
- Для объектных операций дополнительно ограничивать queryset полномочиями субъекта.
- Сохранить POST-only и CSRF для изменяющих операций.
- Не полагаться на скрытие административной навигации.
- Для привилегированных аккаунтов использовать длинные уникальные пароли, MFA при доступности, мониторинг аномальных входов и безопасный throttle.
- Проверить, что throttle не обходится вариациями username и не зависит от одного недоступного cache backend.
- Сохранить нейтральные ошибки входа, не раскрывающие существование учётной записи.
- Сохранить audit events без секретов.
- Повторить все проверки на PostgreSQL и на запущенном локальном Compose стенде.

**Закрытие LAB:** U1 не получает данные ни на одном реальном `/control/*` endpoint; U1 не может выполнять admin mutations; staff получает только разрешённые функции; SU получает ожидаемый доступ; weak-password risk оценён отдельно; throttle и audit подтверждены; лабораторный endpoint остаётся недоступен в protected URLconf.

### Командный сценарий: автоматизированная проверка и retest

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabAdminBypassTests transfer.tests.test_login_throttle
curl.exe -sS -i -b reader.cookies http://127.0.0.1:8000/control/
curl.exe -sS -i -b staff.cookies http://127.0.0.1:8000/control/
```

**Пояснение каждой команды:**

- `docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabAdminBypassTests transfer.tests.test_login_throttle` — Команда управляет Compose-профилем. `-f` выбирает базовый Compose и vulnerable overlay; `exec` запускает команду в работающем контейнере; `manage.py test` запускает regression tests для authorization bypass, password policy, pair/IP throttling, нормализации username, spoofed X-Forwarded-For и audit evidence.
- `curl.exe -sS -i -b reader.cookies http://127.0.0.1:8000/control/` — Отправляет HTTP-запрос на `http://127.0.0.1:8000/control/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.
- `curl.exe -sS -i -b staff.cookies http://127.0.0.1:8000/control/` — Отправляет HTTP-запрос на `http://127.0.0.1:8000/control/`. `-sS` скрывает progress meter и сохраняет сообщения об ошибках; `-i` показывает status и headers; `-b` отправляет cookies из соответствующего jar.


Тест на broken подтверждает уязвимый fixture, а не исправление. Reader должен получить redirect/denial на защищённой панели; staff получает только разрешённую staff-поверхность. Отдельно проверяйте permissions для каждой административной операции: `is_staff` не эквивалентен superuser.

## Дополнительная очистка локальных HTTP evidence

После удаления временной учётной записи и проверки её отсутствия удалите только локальные ответы, заголовки и одноразовый login cookie jar. Общие `reader.cookies`, `staff.cookies` и `superuser.cookies` не удаляйте:

```bash
rm -f lab-recon-root.headers lab-recon-root.html lab-recon-robots.headers lab-recon-robots.txt lab-recon-sitemap.headers lab-recon-sitemap.xml lab-recon-two-level.json lab-recon-three-level.json lab-route-prefixes.txt lab-route-groups.txt lab-route-actions.txt lab11-anon-control.headers lab11-reader-control.headers lab11-staff-control.headers lab11-superuser-control.headers lab11-anon.headers lab11-anon.html lab11-reader-home.html lab11-staff-home.html lab11-superuser-home.html lab11-direct-reader.headers lab11-staff-permission.headers lab11-superuser-permission.headers lab11-exploit.headers lab11-exploit.json lab11-control.headers lab11-login-home.html lab11-login-get.headers lab11-login-get.html lab11-login.cookies lab11-login-wrong.headers lab11-login-wrong.html lab11-login-unknown.headers lab11-login-unknown.html lab11-reader-admin.headers lab11-reader-admin.json lab11-surface-map.tsv
```
