# Контракты Grillo v2

[OpenAPI 3.1](openapi.json) задаёт пути, методы, operationId, схемы и статусы.
[Общие фикстуры](fixtures.json) содержат синтетические данные для Web, API, Worker и агентов.
Команды выполняются из корня Git-репозитория. Нужен uv. Стенд использует своё окружение
и работает без PostgreSQL, Docker и ключей провайдеров.

```sh
uv run --project contracts/v2 --locked python contracts/v2/verify.py
uv run --project contracts/v2 --locked pytest -q contracts/v2
uv run --project contracts/v2 --locked uvicorn mock:app --app-dir contracts/v2 --host 127.0.0.1 --port 8010
```

## Выбор ответа

При запуске сервер создаёт по маршруту на каждую операцию в OpenAPI.
Используйте обычный путь API и синтетические данные. Для защищённых запросов
передайте `Authorization: Bearer fixture-only`, для операций с идемпотентностью
также `Idempotency-Key` длиной 8–128 символов. Вход выдаёт тестовую cookie для refresh и sign-out.

```sh
curl -i http://127.0.0.1:8010/api/v2/billing/catalog

curl -i -H 'Authorization: Bearer fixture-only' -H 'X-Mock-Fixture: job-failure' \
  http://127.0.0.1:8010/api/v2/jobs/10000000-0000-4000-8000-000000000004

curl -i -X POST -H 'Authorization: Bearer fixture-only' -H 'Idempotency-Key: mock-test' \
  -H 'X-Mock-Status: 402' \
  http://127.0.0.1:8010/api/v2/sessions/10000000-0000-4000-8000-000000000001/interview/start
```

- По умолчанию возвращается первый подходящий пример с минимальным статусом 2xx.
  Для `getReport` доступны готовый отчёт (200) и ожидающая задача (202).
- `X-Mock-Status` выбирает объявленный статус. `X-Mock-Fixture` выбирает
  пример по id внутри операции и статуса. Для пар запрос–ответ приоритет у точного совпадения.
  Ошибки без отдельного примера используют общую фикстуру Error по статусу.
- Стенд проверяет параметры, JSON и multipart. Для multipart передавайте файл с MIME
  из OpenAPI вместо строкового заполнителя. Неверный запрос, чужой пример или
  неподдерживаемый статус дают диагностический 422. Фикстуры с `valid: false`
  используются только для проверок.
- Данные между запросами не сохраняются. UUID в ответах и даты фиксированы.
  Авторизация проверяется по наличию cookie или формату заголовка. Стенд не проверяет
  подпись JWT, не запускает код и не проводит платежи. Используйте его только локально.

## Обновление

Измените схемы в OpenAPI и примеры в fixtures.json, затем выполните

```sh
uv run --project contracts/v2 --locked python contracts/v2/verify.py --generate
```

Команда обновляет встроенные примеры и [типы TypeScript](../../frontend/src/api-v2.generated.ts).
Например, `Operations["createSession"]["body"]` задаёт тело запроса, а
`Operations["getReport"]["responses"][202]` — тип ожидающей задачи.
Условия JSON Schema и соответствие ответа входным данным проверяются в Python.
Перезапустите стенд после правок. Проверка без `--generate` выявляет устаревшие файлы.

Соблюдайте [порядок согласования](reviews.md). Генератор не обновляет хеш
согласованного контракта. Проверки CI включают запуск сервера и сборку фронтенда.
