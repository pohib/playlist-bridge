# Сверка runtime-маршрутов и OpenAPI

## Назначение

`export_django_routes.py` извлекает фактические URL patterns из активного Django URLconf. `compare_openapi_routes.py` сопоставляет версионированные `/api/v1/*` пути с путями опубликованной OpenAPI-схемы. Endpoint `/api/v1/openapi.json` исключён из сравнения: это документ, публикующий контракт, а не бизнес-маршрут, который должен документировать сам себя.

Сверка выявляет недокументированные или устаревшие пути, но сама по себе не подтверждает методы, аутентификацию, авторизацию или уязвимость.

## Воспроизводимая проверка

Из корня репозитория в том же окружении и с тем же settings module, что использует приложение:

```bash
python scripts/security/export_django_routes.py --urlconf config.urls --output /tmp/playlist-bridge-routes.json
curl --fail --silent --show-error http://127.0.0.1:8000/api/v1/openapi.json -o /tmp/playlist-bridge-openapi.json
python scripts/security/compare_openapi_routes.py /tmp/playlist-bridge-routes.json /tmp/playlist-bridge-openapi.json
```

Для уязвимого URLconf отдельно выгрузите маршруты с `--urlconf config.vulnerable_urls`, но не смешивайте лабораторные `/_lab/*` пути с публичной версионированной API-схемой.

## Интерпретация

- Код завершения `0`: множества версионированных runtime API paths и OpenAPI paths совпадают.
- Код завершения `1`: есть недокументированные runtime paths и/или пути в схеме без runtime route. Исправьте документацию либо удалите устаревшую запись после проверки контракта.
- Код завершения `2`: ошибка чтения JSON или формирования runtime inventory.

Проверка сравнивает только шаблоны путей. HTTP methods и security schemes требуют отдельного анализа; function views в route inventory намеренно не получают выдуманный список методов. Сравнение должно выполняться для одного и того же checkout и settings configuration.
