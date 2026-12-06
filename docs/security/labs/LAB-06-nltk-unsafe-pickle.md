# LAB-06 — Небезопасная десериализация NLTK (CWE-502 / CVE-2026-78683)

**Контрольный маршрут (ориентир для Whitebox после discovery):** `POST /_lab/cve/nltk-model/`. В Blackbox сначала обнаружить фактический upload workflow; путь не является начальной точкой разведки.
**Граница PoC:** используется фактический `TransitionParser.parse()` из NLTK; пустой список dependency graphs исключает inference и оставляет только уязвимую десериализацию модели

## 1. Цель

Проверить, достигает ли контролируемый модельный файл уязвимого вызова `TransitionParser.parse()` в NLTK 3.9.4. Метод загружает модель через `pickle_load()` с `restricted=False`. Для PoC передаётся пустой список dependency graphs: это заставляет метод выполнить десериализацию, но не запускает inference и не требует обученной модели. Маркерный файл создаётся в temp-каталоге процесса и удаляется обработчиком после проверки.

## 2. Подготовка

Использовать vulnerable overlay, тестовую учётную запись, loopback-only адрес и отдельную лабораторную БД. В изолированном наборе зависимостей должны присутствовать NLTK 3.9.4 и его обязательные runtime-зависимости (`click`, `joblib`, `regex`, `tqdm`). В vulnerable Dockerfile они перечисляются явно, поскольку установка выполняется с `--no-deps`; отсутствие этих библиотек может прервать импорт NLTK до вызова уязвимого метода. Проверить отсутствие публичного ingress. Записать commit SHA и фактический image ID.

## 3. Blackbox — разведка импорта моделей из Kali

### 3.1 Обнаружение загрузочного workflow

    export BASE=http://127.0.0.1:8001
    mkdir -p evidence/lab06
    bash scripts/security/kali_recon.sh "$BASE" evidence/lab06/recon
    whatweb -a 1 "$BASE/" | tee evidence/lab06/whatweb.txt

В браузере Kali через Burp Proxy пройти доступные функции библиотеки, импорта и загрузки. В HTTP history обнаружить фактический multipart запрос, записать URL, метод, имя multipart field, расширение, MIME, размер, роль и ответ. Если upload UI не найден, проверить HTML/JS, OpenAPI и ограниченный ffuf discovery на локальном BASE. Не начинать с заранее подставленного URL.

### 3.2 Baseline и проверка версии поведения

1. Загрузить маленький допустимый тестовый файл, затем маленький невалидный файл; сохранить status и сообщение ошибки.
2. Сравнить ограничения расширения, MIME, размера и содержимого. Не загружать модели из интернета или неизвестные pickle.
3. В Kali подготовить локальный маркерный артефакт из доверенного генератора проекта:

    python3 tools/generate_nltk_cve_payload.py
    sha256sum lab-model.pkl | tee evidence/lab06/payload.sha256
    file lab-model.pkl

4. Перед отправкой вручную просмотреть исходник генератора: payload выполняет только фиксированную команду `printf`, создающую файл `/tmp/nltk-cve-78683-lab-proof.txt` в temp-каталоге процесса. Обработчик удаляет этот файл после чтения. Payload не читает другие файлы, секреты и не открывает сеть.

### 3.3 Безопасное подтверждение CVE

Отправить файл через обнаруженную multipart форму/Burp Repeater с корректным именем поля и тестовой сессией. Положительное доказательство — ответ содержит `deserialization_path=TransitionParser.parse` и ожидаемый marker; это подтверждает достижение upstream vulnerable method. Сохранить обезличенные request/response, точную версию NLTK и SHA-256 payload. Не использовать сторонние pickle и не расширять PoC.

## 4. Blackbox-гипотеза

Если маркер появляется после вызова `TransitionParser.parse()` с загруженным файлом, подтверждено выполнение pickle gadget во время десериализации. Сам факт приёма файла или HTTP 200 не доказывает эксплуатацию.

## 5. Whitebox — первопричина

1. Проверить `requirements-vulnerable.txt`, обязательные runtime-зависимости NLTK и фактическую версию пакета в контейнере.
2. Проследить `/_lab/cve/nltk-model/` до `insecure_nltk_model_import`.
3. Подтвердить путь `insecure_nltk_model_import` → `TransitionParser.parse([], model_path)` → `pickle_load(f)` с параметром `restricted=False` по исходнику NLTK 3.9.4.
4. Сопоставить вызов с официальным advisory NLTK [GHSA-rhp5-r9x4-f5g2](https://github.com/nltk/nltk/security/advisories/GHSA-rhp5-r9x4-f5g2) / CVE-2026-78683.
5. Зафиксировать границу: LAB вызывает upstream `TransitionParser.parse()` напрямую из изолированного endpoint; пустой список dependency graphs исключает inference. Это подтверждает уязвимый метод библиотеки, но не означает, что штатные бизнес-функции Playlist Bridge используют NLTK.

Проверка версии зависимости выполняется на Docker-хосте только для Whitebox-инвентаризации; все HTTP-разведка и эксплуатационные запросы выполняются из Kali Linux:

```text
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python -c "import nltk; print(nltk.__version__)"
```

## 6. Оценка риска

- **CWE-502:** Deserialization of Untrusted Data.
- **CVE-2026-78683:** affected NLTK `<=3.9.4`, fixed в `3.10.0`. Upstream CVSS 3.1: 9.6 (`CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:H/I:H/A:H`); CVSS 4.0: 9.4 (`CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:P/VC:H/VI:H/VA:H/SC:H/SI:H/SA:H`). Это upstream оценки, а не автоматически app-level score. Официальный advisory: [GHSA-rhp5-r9x4-f5g2](https://github.com/nltk/nltk/security/advisories/GHSA-rhp5-r9x4-f5g2); уязвимый upstream source: [NLTK 3.9.4 `transitionparser.py`](https://github.com/nltk/nltk/blob/3.9.4/nltk/parse/transitionparser.py).
- Подтверждено только поведение конкретного sink и маркерного артефакта.
- Условия: endpoint достижим, файл контролируется атакующим, уязвимая реализация присутствует.
- Не утверждать, что штатная бизнес-функция Playlist Bridge использует NLTK, если это не доказано.

## 7. Рекомендации по устранению уязвимости и ретест

Для устранения CVE-2026-78683 минимальная исправленная версия — NLTK `3.10.0`; однако для актуального защищённого развёртывания не следует останавливаться на `3.10.0`: использовать поддерживаемую версию не ниже `3.10.3` с учётом последующих исправлений небезопасной pickle-десериализации и проверять актуальные advisories перед фиксацией версии. По возможности полностью исключить загрузку pickle из недоверенных источников, контролировать происхождение и целостность моделей, ограничить права процесса и вынести обработку моделей в изолированный worker. Пересобрать образ, проверить фактическую версию и повторить тот же payload: запрещённый global должен отклоняться до создания marker-файла. Отдельно проверить легитимный импорт доверенной модели.

## 8. Материалы для отчётной документации

Приложить HTTP multipart request/response, SHA-256 артефакта, исходник генератора, фактическую версию NLTK, фрагмент call chain, advisory и вывод теста.

> Blackbox-этап показал [фактический ответ]. Whitebox-анализ подтвердил путь `TransitionParser.parse()` → `pickle_load()` в NLTK [версия]. Маркерный файл [SHA-256] вызвал [результат]. Тест подтверждает upstream vulnerable method на изолированном endpoint; использование NLTK в иных бизнес-функциях оценивается отдельно.


## полный паспорт тест-кейса

| Поле | Заполняемые сведения |
|---|---|
| ID / название | LAB-06 — Небезопасная десериализация NLTK |
| Объект / версия | Playlist Bridge, broken; NLTK [фактическая версия]; commit [SHA] |
| Методика | Blackbox → Whitebox → dependency fix → retest |
| Точка входа / метод | POST /_lab/cve/nltk-model/; multipart model |
| CWE / CVE | CWE-502 / CVE-2026-78683 |
| OWASP WSTG | OWASP WSTG latest (2026): WSTG-INJT-22 — Insecure Deserialization; зафиксировать редакцию руководства при оформлении результата. |
| MITRE ATT&CK | Не назначается автоматически: локальный PoC и CWE/CVE сами по себе не доказывают конкретную технику ATT&CK; указывать технику только при совпадении с фактически наблюдавшимся поведением. |
| CVSS | Upstream CVSS 3.1: 9.6 и CVSS 4.0: 9.4; app-level score пересчитать с учётом обязательной аутентификации endpoint и фактического пути загрузки |
| Актив / CIA | Процесс web-контейнера, модельный артефакт и доступные процессу ресурсы |
| Предусловия / роль | [аутентификация, доступ к upload endpoint, лимит файла, версия NLTK] |
| Инструменты и версии | [Burp/curl/Python/Docker, генератор payload, версии] |
| Разведка | [upload surface, формат, ограничения, baseline легитимной модели] |
| Гипотеза | [загруженный файл достигает `TransitionParser.parse()` и вызывает небезопасную десериализацию] |
| Шаги | [генерация marker pickle, multipart upload, вызов `TransitionParser.parse()` с пустым dependency-graph list, фиксация ответа] |
| Контрольный сценарий | [легитимный доверенный артефакт или безопасный отказ] |
| Ожидаемый результат | [маркерный результат на зафиксированной уязвимой версии] |
| Фактический результат | [версия, HTTP status, proof; без дополнительных payload effects] |
| Доказательства | [payload SHA-256, request/response, pip show, timestamp] |
| Статус | [CVE method reproduced / not reproduced / patched version blocks marker] |
| Whitebox-причина | [endpoint → `TransitionParser.parse()` → `pickle_load(f, restricted=False)`] |
| Влияние CIA | [выполнение в контексте процесса при достижимости sink] |
| Границы | [изолированный endpoint подтверждает upstream method; пустой graph list исключает inference; не утверждать использование NLTK другими бизнес-функциями без отдельного call-path evidence] |
| Риск | [версия advisory и применимость к приложению] |
| Исправление | Обновить до исправленной версии и исключить десериализацию недоверенных моделей |
| Retest | [тот же benign marker не исполняется; легитимный workflow работает] |
| Регрессия | [импорт доверенных данных и штатные функции] |
| Итог | [приложение уязвимо / демонстрация библиотеки / не подтверждено] |

**Шаблон описания результата:** «В LAB-06 проверена обработка модельного файла библиотекой NLTK [версия]. Blackbox-запрос привёл к [результат]. Whitebox-анализ показал достижение [sink] и сопоставление версии с CVE-2026-78683. При этом [указать, доказана ли связь с бизнес-функцией приложения]. После обновления до [версия] повторный benign marker test дал [результат]».

**Приложения:** E-01 upload request/response; E-02 генератор и SHA-256 артефакта; E-03 версия зависимости; E-04 upstream advisory/call chain; E-05 diff и retest. Не публиковать payload, содержащий реальные команды/данные; использовать только безопасный маркер.
