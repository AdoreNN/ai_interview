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

## API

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
uv run pytest
sh scripts/verify_tests.sh
sh scripts/verify_migrations.sh
sh scripts/verify_stack.sh
uv run --no-sync python scripts/verify_source_hygiene.py
uv run --no-sync python scripts/verify_docs.py
```

`verify_stack.sh` собирает Compose, запускает три сервиса и проводит authenticated smoke flow до итогового feedback.

## Миграции

Backend автоматически выполняет `alembic upgrade head` при старте. Для новой миграции:

```bash
uv run alembic revision --autogenerate -m "describe change"
```

Доменная схема сохраняет две таблицы — `users` и `sessions`; `alembic_version` является служебной.

## Локальная озвучка интервью

```bash
docker compose -f docker-compose.yml -f docker-compose.tts.yml up --build
```

В обычной интервью-сессии нажмите «Включить голос интервьюера» один раз.
На старте озвучивается первый вопрос, затем новые реплики звучат по порядку,
включая передачу слова между этапами и прощание. Ответы вводятся текстом.
Если браузер заблокировал автовоспроизведение, нажмите Play в плеере.
Можно пропустить отдельную реплику или выключить голос и слушать реплики
по одной кнопкой «Озвучить».
Сервис запускает `Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice` на CPU. При первом
запросе он скачивает веса с Hugging Face и сохраняет их в томе
`qwen_tts_models`. API-ключ не нужен. По умолчанию используются голос
`Ryan`, язык `Russian` и четыре потока. Их можно поменять через
`QWEN_TTS_SPEAKER`, `QWEN_TTS_LANGUAGE` и `QWEN_TTS_THREADS` в `.env`.
Для сравнения произношения смешанных реплик можно попробовать `Auto`.
`QWEN_TTS_TEMPERATURE` регулирует случайность синтеза. По умолчанию используется
`0.65`. Снижение температуры не гарантирует более спокойную интонацию.
Для GPU-сервиса эта переменная задаётся в окружении перед запуском.
Журнал TTS содержит идентификатор запроса, ожидание блокировки, время генерации и
результат. Для просмотра текста реплик в журнале тестового сервиса задайте
`QWEN_TTS_LOG_TEXT=1`. При использовании systemd журнал доступен через
`journalctl -u grillo-tts -f`.

### Озвучка на отдельном Windows-ПК с NVIDIA

На ПК нужен только файл `tts_service/app.py` из этой ветки. Скопируйте его
в папку `qwen-tts-test` с уже подготовленной `.venv`. Для новой машины
создайте окружение в PowerShell:

```powershell
uv venv --python 3.12
uv pip install --python .\.venv\Scripts\python.exe --index-url https://download.pytorch.org/whl/cu128 torch==2.8.0 torchaudio==2.8.0
uv pip install --python .\.venv\Scripts\python.exe faster-qwen3-tts "qwen-tts-hf==0.1.1.post1" "transformers==5.15.1"
```

Установите зависимости HTTP-сервиса и запустите его на приватном IP этого ПК.
В примере используется IP в Tailscale. В одной домашней сети подойдёт LAN IP.

```powershell
uv pip install --python .\.venv\Scripts\python.exe fastapi==0.116.1 uvicorn==0.35.0
$env:QWEN_TTS_DEVICE = "cuda"
$env:TTS_TOKEN = "<случайный общий токен>"
.\.venv\Scripts\python.exe -m uvicorn app:app --host 100.x.y.z --port 8010
```

На RTX 2060 сервис выбирает FP32, на RTX 5070 и RTX 5090 — BF16.
На ноутбуке добавьте в `.env` адрес и тот же токен:

```dotenv
TTS_URL=http://100.x.y.z:8010
TTS_TOKEN=<тот же токен>
```

Запустите **базовый** Compose. Для смены GPU поменяйте `TTS_URL` и при
необходимости токен, затем пересоздайте backend в том же Compose-проекте.

```bash
docker compose up -d --build
# После смены сервера
docker compose up -d --no-deps backend
```

Файл `docker-compose.tts.yml` используется для локального CPU-режима.
В режиме автоозвучки обновлённый CUDA-сервис отправляет аудио по мере генерации.
Браузер начинает воспроизведение с небольшим буфером. На CPU, на старом
TTS-сервисе и при ручной озвучке отдельных реплик доступен готовый WAV.
Проверьте доступность ПК с ноутбука:

```bash
curl --fail --max-time 5 http://100.x.y.z:8010/health
```

Ответ `{"status":"ok","device":"cuda"}` подтверждает доступность сервиса.
Проверка модели и токена выполняется при первом запросе озвучки.
Держите порт TTS в приватной сети. Если Windows блокирует входящее соединение,
разрешите TCP-порт 8010 только с IP ноутбука в выбранной приватной сети.

## Распознавание ответов кандидата

На GPU-ВМ установлен отдельный STT-сервис GigaAM Multilingual-v2 RNN-T
(`stt_service/app.py`). Он работает через порт 8011 и использует отдельное
Python-окружение с Transformers 4.57.3, поскольку TTS использует Transformers 5.
Для установки зависимостей используйте CUDA-сборки torch и torchaudio 2.8.0
и `stt_service/requirements.txt`. Системе нужен ffmpeg в PATH, например
бинарник из imageio-ffmpeg. Веса скачиваются с Hugging Face по фиксированной
ревизии, указанной в сервисе.

В `.env` задаются `STT_URL`, `STT_TOKEN` (тот же токен на STT-сервисе)
и `STT_LANGUAGE` (`auto`, `ru`, `ru-en` или `en`).
Для тестовой ВМ используется `http://10.52.21.101:8011`. При указанном URL
на странице интервью доступна кнопка «Записать ответ». После остановки записи
расшифровка появится в существующем текстовом поле. Её можно исправить
и отправить на оценку. При включённой автоозвучке запись доступна после
завершения реплики интервьюера. Максимальная длительность записи — две минуты.

На ВМ состояние и журнал проверяются через `systemctl status grillo-stt`
и `journalctl -u grillo-stt -f`. Короткая запись распознаётся с полным
контекстом, длинная — через встроенную VAD-сегментацию GigaAM.
