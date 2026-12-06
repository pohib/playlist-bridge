# LAB-03 — Отсутствие CSRF-защиты изменяющего endpoint (CWE-352)

**Точка входа:** `POST /_lab/csrf/change-state/`  
**Порядок:** Blackbox → Whitebox → remediation → retest

## 1. Цель

Проверить, можно ли изменить состояние сессии аутентифицированного пользователя запросом без CSRF-токена, а затем отдельно установить, возможна ли отправка такого запроса с другого сайта с учётом браузерных cookie-политик. Эти две проверки нельзя смешивать.

## 2. Подготовка

Локальный vulnerable overlay, два отдельных профиля браузера или чистые сессии, тестовый пользователь. Не используйте реальные пользовательские действия или финансовые операции. Убедитесь, что приложение доступно только на loopback.

## 3. Blackbox — разведка

1. Без исходников составьте список изменяющих состояние действий: формы, POST/PUT/PATCH/DELETE, AJAX/fetch.
2. Через DevTools Network зафиксируйте метод, URL, Content-Type, cookies и наличие CSRF-токена. Значения cookie не сохраняйте.
3. Выберите лабораторный endpoint и установите ожидаемый результат изменения тестового значения.
4. Войдите тестовым пользователем и отправьте POST без CSRF-токена:

```javascript
const response = await fetch("/_lab/csrf/change-state/", {
  method: "POST",
  headers: {"Content-Type": "application/x-www-form-urlencoded"},
  body: new URLSearchParams({value: "csrf-state-was-changed"})
});
console.log(response.status, await response.text());
```

5. Сохраните статус и JSON. HTTP 200 вместе с изменённым состоянием подтверждает, что сервер принял запрос без токена.
6. Проверьте cookie attributes: SameSite, Secure, HttpOnly, Path, Domain. Зафиксируйте браузер и версию.
7. Для подтверждения межсайтовой достижимости используйте отдельную локальную тестовую origin-страницу и наблюдайте, отправляет ли браузер session cookie при cross-site POST. Не делайте вывод о CSRF только из same-origin fetch.

## 4. Blackbox-гипотеза и ограничения

Гипотеза: сервер не требует CSRF-токен для state-changing POST. Положительный same-origin тест подтверждает отсутствие токенной проверки, но не доказывает, что браузер стороннего сайта отправит cookie. SameSite=Lax/Strict, Origin/Referer validation и другие браузерные ограничения могут влиять на эксплуатируемость.

## 5. Whitebox — первопричина

1. Проверьте фактический `MIDDLEWARE` и наличие `django.middleware.csrf.CsrfViewMiddleware`.
2. Проследите URL до `insecure_csrf_state_change`.
3. Убедитесь, что view действительно меняет сессионное состояние.
4. Проверьте декораторы `csrf_exempt`, ручную проверку Origin/Referer и CSRF cookie settings.
5. Сопоставьте Blackbox-запрос с конкретным view и настройками. Не считайте отсутствие middleware достаточным доказательством для всех маршрутов, если есть отдельные проверки.

## 6. Повторяемый тест

```powershell
docker compose -f compose.yaml -f compose.vulnerable.yaml exec web python manage.py test transfer.tests.test_broken_lab.BrokenLabCsrfTests
```

Зафиксируйте фактический вывод. В тесте должны быть две ветки: vulnerable POST без токена проходит; контрольная конфигурация с middleware отклоняет запрос без токена и принимает с корректным токеном.

## 7. Оценка риска

- **CWE-352:** Cross-Site Request Forgery.
- Подтверждённое: endpoint изменяет тестовое состояние без CSRF-токена.
- Дополнительно необходимое для межсайтовой эксплуатации: браузер жертвы отправляет аутентификационную cookie и запрос проходит проверки origin.
- Влияние: изменение состояния с полномочиями пользователя в пределах доступных endpoint.
- Не заявляйте cross-site exploit, если проверен только same-origin запрос.

## 8. Исправление и ретест

Включить CSRF middleware, убрать необоснованный `csrf_exempt`, использовать `{% csrf_token %}` и `X-CSRFToken` для AJAX, сохранять безопасные cookie attributes и origin validation. Повторить запрос без токена — ожидается 403; с корректным токеном — успешный результат. Повторить cross-site browser test и записать фактическое поведение cookie.

## 9. Материалы для ВКР

Сохранить карту state-changing endpoints, HTTP request/response до и после исправления, cookie attributes без значений, браузер/версию, вывод тестов и diff.

> На Blackbox-этапе исследованы [маршруты]. Запрос [метод/URL] без CSRF-токена вернул [фактический результат]. Отдельная браузерная проверка показала [передача/непередача cookie]. Whitebox-анализ выявил [настройку/view]. После исправления запрос без токена получил [статус], легитимный запрос с токеном — [статус].
