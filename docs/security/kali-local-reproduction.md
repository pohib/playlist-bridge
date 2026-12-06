# Локальное воспроизведение CI LAB из Kali Linux

Документ описывает повторение **того же набора HTTP-проверок**, который выполняет job `broken-lab-dast`. Все действия предназначены только для локального стенда Playlist Bridge на ветке `broken`.

## 1. Что именно воспроизводится

Скрипт `scripts/security/broken_lab_dast_check.sh` выполняет запросы от отдельного клиента Kali и проверяет фактические HTTP-ответы. В текущем CI подтверждаются девять live-HTTP сценариев: LAB-01, LAB-03, LAB-04, LAB-05, LAB-06, LAB-08, LAB-09, LAB-10 и LAB-11.

LAB-02 относится к проверке исходников/конфигурации и не входит в этот HTTP-набор. LAB-07 пока является offline probe: он проверяет внутреннюю подготовку redirect request в Requests, но **не отправляет сетевой запрос и не доказывает утечку заголовка внешнему узлу**.

Успешное прохождение скрипта подтверждает именно заданные маркеры и условия. Оно не означает, что все возможные варианты уязвимости или все URL приложения исследованы.

## 2. Требования и границы сети

- Windows/Linux-хост с Docker Engine и Docker Compose v2.
- Kali Linux VM в той же виртуальной сети.
- Для VM использовать отдельный **Host-only** адаптер. Не Bridged, не публичный интерфейс и не WAN.
- Уязвимый HTTP-порт публиковать только на host-only IPv4 хоста.
- Не включать Cloudflare Tunnel, Quick Tunnel, reverse proxy ingress или проброс порта на роутере.
- Использовать только локальную тестовую БД и синтетические учётные записи.

Проверить host-only адрес хоста. В VirtualBox это можно посмотреть в настройках Host-only Network; в VMware — в Virtual Network Editor. Ниже `192.168.56.1` приведён только как пример: замени его фактическим адресом хоста в host-only сети.

## 3. Зафиксировать версию исходников

На хосте в каталоге репозитория:

```powershell
git fetch origin
git switch broken
git pull --ff-only origin broken
git rev-parse HEAD
```

Для воспроизведения предыдущего CI запуска используй commit:

```text
dd3b0209195948bd764d076561f7d9763c849f0e
```

Если ветка уже содержит более новые коммиты, для строгого сравнения переключись на этот SHA, а после эксперимента вернись на актуальную вершину `broken`. Не переносить изменения в `main`.

## 4. Подготовить изолированное окружение

Создай отдельный локальный `.env.broken-lab` (не изменяй существующий `.env` и не коммить лабораторный файл). В начале файла обязательно задай `APP_ENV_FILE=.env.broken-lab`, чтобы Compose передал именно лабораторный файл внутрь контейнеров; один только параметр CLI `--env-file` не заменяет явно прописанный в Compose `env_file`. Затем задай уникальные значения:

```dotenv
APP_ENV_FILE=.env.broken-lab
DJANGO_SECRET_KEY=replace-with-a-long-random-local-only-secret
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost,192.168.56.1
DJANGO_CSRF_TRUSTED_ORIGINS=http://127.0.0.1:8001,http://192.168.56.1:8001
TOKEN_ENCRYPTION_KEY=MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=
POSTGRES_PASSWORD=replace-with-a-local-only-db-password
SESSION_COOKIE_SECURE=false
CSRF_COOKIE_SECURE=false
LAB_BIND_ADDRESS=192.168.56.1
```

Замени оба вхождения `192.168.56.1` на реальный host-only IPv4. `LAB_BIND_ADDRESS` управляет адресом публикации порта 8001. Не используй `0.0.0.0`.

Сгенерируй отдельный временный пароль тестовых пользователей. Не используй пароль от реальных аккаунтов:

```powershell
$env:DAST_PASSWORD = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLower()
```

Собери и подними только vulnerable overlay:

```powershell
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml build web
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml up -d web proxy db redis
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml ps
```

Дождись готовности приложения:

```powershell
curl.exe --fail http://127.0.0.1:8001/healthz/
```

Если healthcheck не проходит, остановись и изучи логи, не переходи к Kali-сканированию:

```powershell
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml logs --no-color web proxy db redis
```

Убедись, что Docker опубликовал порт именно на host-only IP:

```powershell
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml port proxy 8080
```

## 5. Создать тестовые аккаунты и данные

Bootstrap должен запускаться внутри web-контейнера, чтобы использовать ту же БД, настройки Django и миграции:

```powershell
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml exec -T `
  -e PYTHONPATH=/app -e DAST_PASSWORD="$env:DAST_PASSWORD" web `
  python scripts/security/broken_lab_dast_bootstrap.py
```

Создаются/обновляются только синтетические пользователи:

- `lab_dast_owner` — владелец приватного плейлиста;
- `lab_dast_reader` — обычный пользователь, используемый для проверок;
- `lab_dast_staff` — staff без superuser.

Пароль у всех трёх — локальный `DAST_PASSWORD`. Не сохраняй его в Git, отчёт, скриншоты или HTTP evidence.

## 6. Проверить доступность из Kali

В Kali:

```bash
export TARGET_HOST=192.168.56.1   # замени адресом host-only интерфейса хоста
export BASE="http://$TARGET_HOST:8001"
mkdir -p evidence/ci-reproduction
date -u +"%Y-%m-%dT%H:%M:%SZ" | tee evidence/ci-reproduction/start-utc.txt
ip route
curl -fsS "$BASE/healthz/"
```

Если `healthz` не отвечает, проверь host-only адрес, firewall хоста и публикацию Docker-порта. Не переключай VM в Bridged и не открывай порт на внешнем интерфейсе ради обхода проблемы.

## 7. Запустить те же HTTP-проверки, что и в CI

Передай временный пароль в Kali безопасным способом через локальный терминал/переменную окружения. Не помещай пароль непосредственно в историю shell:

```bash
read -rsp 'Local DAST password: ' DAST_PASSWORD
echo
export DAST_PASSWORD
```

Получить скрипт можно из checkout той же версии репозитория. Если репозиторий уже доступен в Kali:

```bash
mkdir -p evidence/ci-reproduction/report
bash scripts/security/broken_lab_dast_check.sh \
  "$BASE" "$DAST_PASSWORD" evidence/ci-reproduction/report
```

Скрипт сам выполняет login двух тестовых субъектов и проверяет контрольные baseline/PoC. При первой ошибке он завершится с ненулевым кодом. Сохрани полный stdout/stderr и не редактируй исходный JSON до создания контрольной суммы.

Ожидаемые артефакты:

- `broken-lab-dast.txt` — последовательность PASS/INFO;
- `broken-lab-dast.json` — структурированные live-HTTP доказательства для девяти подтверждённых LAB и отдельный массив `component_probes` для офлайн-проверки LAB-07;
- `start-utc.txt` — время начала прогона.

LAB-07 записывается в `component_probes` с `verification=offline-component`, версией Requests, фактом подготовки заголовка и явными полями `network_request_sent=false` и `destination_received_header=null`. Конвертер проверяет эти ограничения, но не создаёт для LAB-07 SARIF alert. Это предотвращает смешивание офлайн-подтверждения компонента с доказательством сетевой утечки.

## 8. Сохранить целостность доказательств

После завершения:

```bash
date -u +"%Y-%m-%dT%H:%M:%SZ" | tee evidence/ci-reproduction/end-utc.txt
sha256sum evidence/ci-reproduction/report/* evidence/ci-reproduction/*.txt \
  | tee evidence/ci-reproduction/SHA256SUMS
```

В протоколе укажи commit SHA, адрес стенда, версию Kali, версии Docker/Compose, время, код завершения и фактические результаты. Удали из копий для отчёта cookies, пароли, CSRF-токены и другие секреты. Оригиналы evidence храни локально с ограниченным доступом.

## 9. Интерпретация результатов

| LAB | Проверка CI | Что считается подтверждением |
|---|---|---|
| 01 | GET случайного отсутствующего URL | HTTP 404 с Django debug URL patterns |
| 03 | POST без CSRF token | HTTP 200 и динамический маркер изменения состояния |
| 04 | Сначала owner baseline, затем reader к owner ID | Ответ reader содержит приватный маркер владельца |
| 05 | Безвредная команда `printf` | Ответ содержит маркер stdout команды |
| 06 | Сгенерированный benign pickle | Ответ содержит маркер прохождения NLTK parser |
| 08 | Reader baseline и SQLi запрос | Baseline содержит только свою запись, SQLi — обе синтетические записи |
| 09 | Файл с MZ-маркером, именем `.exe.mp3` и MIME audio/mpeg | Сервер принимает и сохраняет содержимое; выполнение файла не проводится |
| 10 | Контролируемый внешний `next` | HTTP 302 и внешний URL в Location; redirect не открывается |
| 11 | Reader к лабораторной admin-поверхности и контрольный /control/ | LAB endpoint раскрывает staff marker, защищённая панель отказывает |

Для LAB-05/06/09 фиксируй только описанное безопасное воздействие. Успешная загрузка не доказывает RCE; выполнение маркера в тестовом процессе не доказывает возможность произвольного закрепления; прохождение pickle payload не является разрешением использовать сторонние вредоносные pickle.

## 10. Повторный запуск и очистка

Для повторения сценария можно повторно запустить bootstrap и DAST script. Он использует фиксированные UUID синтетических объектов и обновляет записи, не создавая каждый раз новые тестовые плейлисты.

После сбора материалов останови только лабораторный Compose overlay:

```powershell
docker compose --env-file .env.broken-lab -f compose.yaml -f compose.vulnerable.yaml down -v
```

Команда удаляет контейнеры и volumes этого Compose-проекта, включая лабораторную БД. Убедись, что не используешь этот проект для нужных локальных данных. Удали временный `.env.broken-lab` и очисти `APP_ENV_FILE` и `DAST_PASSWORD` из сессии.

## 11. Что этот запуск не доказывает

- Он не заменяет полную ручную разведку каждой LAB с Burp Suite/ZAP.
- Он не проверяет все параметры, роли, HTTP-методы и граничные условия.
- Он не подтверждает LAB-02 (секреты/конфигурация) как runtime-уязвимость.
- Он не подтверждает сетевую утечку Proxy-Authorization для LAB-07.
- Он не превращает PASS в универсальное утверждение о любом развертывании приложения.
- Зелёный CI подтверждает конкретные проверки на конкретном commit и конфигурации runner. Для отчёта о собственном исследовании необходимо выполнить локальный прогон и сохранить собственные request/response evidence.
