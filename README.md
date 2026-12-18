# Grillo

Полноценный сервис подготовки к собеседованиям: адаптивный web-интерфейс, авторизация, постоянные интервью-сессии, разбор PDF-резюме и многоэтапное интервью с HR-, technical- и manager-агентами и итоговый разбор от агента-аналитика.

## Архитектура

- `frontend` (`http://localhost:3000`) — React/Vite, адаптивный интерфейс и демо-режим;
- `backend` (`http://localhost:8000`) — FastAPI, JWT, управление сессиями, LangGraph-интервью;
- `resume-parser` (`http://localhost:8001`) — извлечение текста PDF, анализ резюме, GitHub lookup и генерация персональных вопросов;
- `analyst` (`http://localhost:8002`) — агент-аналитик: после завершения интервью считает статистику, пишет итоговый фидбек и отвечает на вопросы кандидата;
- `db` — PostgreSQL 16;
- таблица `sessions` хранит контекст резюме и состояние интервью между запросами.

## Быстрый запуск

```bash
cp .env.example .env
docker compose up --build
```

Откройте `http://localhost:3000`. По умолчанию `LLM_MODE=stub`: весь сценарий работает локально без внешнего ключа. Интерфейс также содержит демо-режим, который можно посмотреть без регистрации. Swagger backend доступен на `http://localhost:8000/docs`, parser — на `http://localhost:8001/docs`, analyst — на `http://localhost:8002/docs`.

Для реального GigaChat укажите в `.env`:

```dotenv
LLM_MODE=gigachat
GIGACHAT_CREDENTIALS=<новый credential>
```

Не используйте credential, ранее попавший в ветку `pdf_parser_agent`: его необходимо отозвать. Настоящий `.env` не должен попадать в Git.

Остановка без удаления данных:

```bash
docker compose down
```

## Контракты v2 и локальный mock-стенд

[Схемы, общие примеры, генерация типов и запуск стенда](contracts/v2/README.md)
для второй итерации доступны отдельно от API v1. Проверка из корня репозитория

```sh
uv run --project contracts/v2 --locked python contracts/v2/verify.py
```

## Авторизация v2 (G-003)

У v1 и v2 общие учётные записи. Access JWT действует только в своей версии API.

| Запрос | Результат |
|---|---|
| `POST /api/v2/auth/sign-up` | `201 Token` и cookie, при повторной регистрации `409` |
| `POST /api/v2/auth/sign-in` | `200 Token` и cookie, при неверных данных `401` |
| `POST /api/v2/auth/refresh` | `200 Token` и новая cookie. Повтор старой даёт `401` |
| `POST /api/v2/auth/sign-out` | `204`, удаление cookie и отзыв доступа для этого входа |

При регистрации и входе отправляйте JSON с `email` и `password`. Для чтения сессии
передавайте `Authorization: Bearer <access_token>`.
Вход v2 ограничен 10 попытками за календарную минуту на пару адрес клиента и email.
При превышении API вернёт `429`. Счётчик хранится в памяти одного процесса.

Браузер отправляет `grillo_refresh` на `/api/v2/auth` при обновлении и выходе.
Cookie имеет `HttpOnly`, `SameSite=Strict` и в production `Secure`. Срок действия
составляет 30 дней с последнего обновления. В БД хранится только SHA-256 токена.
Отправляйте один запрос обновления за раз. При потере ответа с новой cookie потребуется вход.

Перед запуском задайте одинаковый `SERVICE_JWT_SECRET` для backend, парсера и аналитика.
Для production включите `APP_ENV=production`, HTTPS и замените оба ключа независимыми
случайными значениями длиной не менее 32 символов. Backend подписывает сервисный JWT
на 60 секунд с `aud=context` для парсера и `aud=analyst` для аналитика.
Compose публикует порты агентов только на loopback. Проверки `/health` остаются открытыми.

## Сессии v2 (G-004)

Все три маршрута используют Bearer JWT v2.

| Запрос | Результат |
|---|---|
| `POST /api/v2/sessions` | `201 Session` с ролью, уровнем, режимом и временем ответа |
| `GET /api/v2/sessions` | Свои сессии от новых к старым, с `items` и `next_cursor` |
| `GET /api/v2/sessions/{session_id}` | Своя сессия v2. Для чужой, отсутствующей или v1 возвращается `404` |

Тело POST содержит `title`, `target_position`, `level`, `mode` (`standard` или
`portfolio_defense`) и `answer_limit_seconds` (30–600). Передавайте `Idempotency-Key`
длиной 8–128 символов. Повтор с тем же ключом и полями вернёт исходный ответ
`201`. Изменённые поля дадут `409`. Ключ привязан к пользователю и созданию сессии.

Для следующей страницы передайте `next_cursor` как `cursor`. Значение `null`
означает конец списка. `limit` принимает от 1 до 100 сессий, по умолчанию 20.

## Очередь задач (G-005)

`app.services.jobs.enqueue_job` добавляет задачу в транзакцию вызывающего кода.
Повтор ключа в рамках одной сессии и типа задачи возвращает исходную задачу.
`available_at` задаёт время, с которого задачу можно получить. По умолчанию
доступно три попытки.

`claim_job` пропускает заблокированные строки через `FOR UPDATE SKIP LOCKED`.
Зафиксируйте транзакцию получения до вызова внешнего сервиса. Истёкший lease
можно получить с новым токеном, пока есть попытки. `fail_job` ставит повтор
на `retry_at` или завершает задачу ошибкой.

`complete_job` проверяет lease и текущую ревизию сессии. Для задач с другой
версией ресурса передайте `is_current`, который проверяет её в той же транзакции
под блокировкой, используемой при изменении ресурса. При успешном завершении
сохраните видимый результат и изменения ресурса в этой же транзакции.

## Попытки интервью (G-006)

`GET /api/v2/billing/entitlements` возвращает владельцу доступность пробной попытки,
остаток пакетов, число активных резервов и срок действующего безлимита.

`app.services.attempts.reserve_attempt` выбирает безлимит, пробную попытку, затем
пакет. При исчерпанном праве операция возвращает `402 entitlement_required`.
Вызывайте её при старте в одной транзакции с изменением сессии и постановкой задачи.
Резерв пакета сразу уменьшает доступный остаток.

`spend_attempt` фиксирует первый принятый ответ или финальную отправку кода. Вызывайте
её в транзакции записи этого события. `release_attempt` освобождает неиспользованный
резерв при отмене или завершении без ответов. Только терминальный инфраструктурный
сбой интервью позволяет вернуть уже списанную попытку. Сбой отчёта и повтор
его сборки обходятся без изменения баланса.

Запись баланса сериализуется блокировкой пользователя. При изменении сессии
берётся сначала блокировка сессии, затем пользователя.

## API v1

| Метод и путь | Авторизация | Назначение |
|---|---|---|
| `GET /health` | Нет | Готовность backend и БД |
| `POST /api/v1/auth/sign-up` | Нет | Регистрация |
| `POST /api/v1/auth/sign-in` | Нет | Bearer access token |
| `POST /api/v1/sessions` | Bearer | Создать сессию |
| `GET /api/v1/sessions` | Bearer | Список своих сессий |
| `GET /api/v1/sessions/{session_id}` | Bearer | Получить свою сессию |
| `POST /api/v1/sessions/{session_id}/resume` | Bearer, multipart | Разобрать и сохранить PDF-резюме |
| `GET /api/v1/sessions/{session_id}/interview` | Bearer | Возобновить интервью и получить историю диалога |
| `POST /api/v1/sessions/{session_id}/interview/start` | Bearer | Начать интервью |
| `POST /api/v1/sessions/{session_id}/interview/answer` | Bearer | Отправить ответ и получить следующий вопрос/итог |
| `POST /api/v1/sessions/{session_id}/feedback/chat` | Bearer | Задать вопрос аналитику по итогам завершённого интервью (`{"question", "history"}`) |

Создание сессии:

```json
{
  "title": "Python Junior",
  "target_position": "Python developer",
  "experience_level": "junior"
}
```

Ответ кандидата:

```json
{"answer": "На проекте я измерил проблему и изменил план выполнения."}
```

Вопросы, сгенерированные парсером по резюме, передаются агентам этапов (`hr` / `tech` / `manager`) по полю `target_agent` и добавляются в их промпт как заготовки.

При завершении интервью backend отправляет итоговое состояние в analyst и кладёт ответ в `final_feedback.analyst` (`stats` + `feedback`). Если analyst недоступен, интервью всё равно завершается, а `final_feedback` содержит только `skill_averages` и `weaknesses`.

Допустимые уровни: `intern`, `junior`, `middle`, `senior`. Все операции с сессией проверяют владельца. Повторный старт и ответ до старта или после завершения возвращают `409`.

## Конфигурация

| Переменная | Назначение |
|---|---|
| `DATABASE_URL`, `POSTGRES_*` | Подключение и контейнер PostgreSQL |
| `JWT_SECRET`, `JWT_ALGORITHM` | Подпись access-токенов |
| `SERVICE_JWT_SECRET` | Отдельный ключ подписи сервисных JWT |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Время жизни access-токена |
| `ALLOWED_ORIGINS` | CORS origins через запятую |
| `LLM_MODE` | `stub` для автономного запуска или `gigachat` |
| `GIGACHAT_*` | Credential, scope, model и SSL-настройка GigaChat |
| `GITHUB_TOKEN` | Необязательный токен для увеличения лимита GitHub API |
| `RESUME_PARSER_URL` | Внутренний URL parser-сервиса |
| `ANALYST_URL`, `ANALYST_TIMEOUT`, `ANALYST_PORT` | Внутренний URL, таймаут (сек) и порт на хосте для analyst-сервиса |
| `MAX_RESUME_BYTES`, `MAX_RESUME_CHARS` | Лимиты PDF и извлечённого текста |
| `INTERVIEW_HR_TOPICS`, `INTERVIEW_TECH_TOPICS`, `INTERVIEW_MANAGER_TOPICS` | Сколько разных тем обсуждает каждый этап (по умолчанию 3 / 4 / 3) |
| `INTERVIEW_MAX_FOLLOWUPS` | Сколько уточняющих вопросов можно задать по одной теме (по умолчанию 2) |
| `FRONTEND_PORT`, `BACKEND_PORT`, `RESUME_PARSER_PORT` | Порты сервисов на хосте |

## Frontend

Для локальной разработки интерфейса:

```bash
cd frontend
npm install
npm run dev
```

Vite проксирует `/api` на backend по адресу `http://localhost:8000`. В production-контейнере это делает nginx.

## Локальная разработка

```bash
uv sync --locked
docker compose up -d --wait db
export APP_ENV=test
export DATABASE_URL=postgresql+psycopg://grillo:grillo@127.0.0.1:5432/grillo
export JWT_SECRET=test-secret-with-at-least-thirty-two-characters
export SERVICE_JWT_SECRET=test-secret-for-internal-services-only
export LLM_MODE=stub
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

Parser отдельно:

```bash
uv run uvicorn pdf_parser_agent.app.main:app --port 8001 --reload
```

## Проверки

```bash
sh scripts/verify_tests.sh
sh scripts/verify_migrations.sh
sh scripts/verify_stack.sh
uv run --no-sync python scripts/verify_source_hygiene.py
uv run --no-sync python scripts/verify_docs.py
```

`verify_tests.sh` запускает pytest в отдельной БД `grillo_test`. Тесты пересоздают таблицы,
поэтому при прямом запуске pytest используйте только одноразовую БД.
`verify_stack.sh` собирает Compose, запускает три сервиса и проводит authenticated smoke flow до итогового feedback.

## Миграции

Backend автоматически выполняет `alembic upgrade head` при старте. Для новой миграции:

```bash
uv run alembic revision --autogenerate -m "describe change"
```

Миграция `20261213_0004` создаёт `refresh_sessions` и добавляет в `sessions`
режим интервью и лимит ответа. Перед откатом остановите запись и сохраните резервную
копию. Команда `uv run alembic downgrade 20261213_0003` завершит все входы v2.
Если уже есть интервью v2, откат заблокирован для сохранения их настроек.

Миграция `20261218_0005` добавляет хранение ревизий и исходных ответов на
создание сессий. API записывает сессию, ревизию 0 и результат для повторов
в одной транзакции. Откат защищает уже записанные ревизии и результаты от удаления.

Миграция `20261218_0006` создаёт очередь `jobs`. Откат остановится, если в ней есть задачи.
Миграция `20261218_0007` добавляет баланс и резервы попыток. Откат останавливается
при наличии записей в реестре.

### Совместимость с MVP (G-002)

Миграция `20261213_0003` добавляет `sessions.api_version`. Существующие сессии и новые
записи старого клиента получают версию 1 по умолчанию. Пользователи, контекст резюме
и JSON с историей, текущим вопросом и итоговым отчётом остаются без изменений.
Клиент продолжает интервью через `GET /api/v1/sessions/{id}/interview` и
`POST /api/v1/sessions/{id}/interview/answer` с прежним телом `{"answer": "..."}`.

Перед первой записью v2 обновите все экземпляры API. Только обновлённые обработчики
v1 скрывают сессии версии 2. При создании сессии v2 явно задавайте `api_version=2`.
Версия хранится на сервере и не входит в контракт клиента v1.

Перед выкладкой сохраните резервную копию БД. Для отката с `20261213_0003` остановите
запись и выполните `uv run alembic downgrade 20261002_0002`. Если уже есть сессии v2,
миграция прервёт откат, чтобы старый API не принял их за сессии MVP. В этом случае
сохраните схему и версию API с фильтром, отключите запись v2 и исправьте проблему
следующей миграцией.
