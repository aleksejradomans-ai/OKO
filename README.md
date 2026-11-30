# Око — локальный ассистент на Ollama с Telegram-интерфейсом

Личный проект: ассистент, который целиком работает на домашнем ПК под Windows.
Генерация и эмбеддинги — через локальную Ollama, интерфейс — Telegram-бот,
память и база знаний — SQLite и ChromaDB. Ядро (диалог, судья, память, база
знаний) работает локально и облачных API не вызывает.

В облако ходят только опциональные модули — и только при явном включении:

- `src/smartthings_oauth.py` — токены SmartThings для наблюдения за техникой
  дома (`src/device_watch.py`). Включается переменной `OKO_SMARTTHINGS_TOKEN`
  в `.env` или файлом токенов `data/.smartthings_tokens.json` (путь меняет
  `OKO_ST_TOKENS`), который создаёт `python src/smartthings_oauth.py exchange`.
  Нет ни того, ни другого — наблюдение выключено, запросов в облако нет.
- `src/robo_cloud_inventory.py` — разовый список устройств Roborock из аккаунта
  (только чтение). Бот его не загружает; запускается только вручную:
  `python src/robo_cloud_inventory.py --email <почта>` (нужен `python-roborock`).
- `src/garmin_sync.py` и `src/garmin_report.py` — загружают суточные метрики Garmin Connect
  (сон, пульс, HRV, стресс, Body Battery, тренировки) из облака Garmin в локальную
  SQLite (`data/oko.db`, путь меняет `OKO_GARMIN_DB`) и отправляют сводки в Telegram в 08:00
  и 21:00. Включается только файлом токенов `data/.garmin_tokens.json` (путь меняет
  `OKO_GARMIN_TOKENS`), который создаёт разовый вход из консоли
  `python src/garmin_sync.py login` (почта и пароль — из `GARMIN_EMAIL` /
  `GARMIN_PASSWORD`, пароль не сохраняется; нужен `garminconnect`). Нет файла
  токенов — сводки не планируются, запросов в облако Garmin нет.
- `src/smartthings_probe.py` и `src/st_*.py` — ручные пробы облака SmartThings
  (список устройств, программы и функции стиральной/сушильной машины Samsung).
  Бот их не загружает; запускаются только вручную из консоли с токеном
  `OKO_SMARTTHINGS_TOKEN` в окружении (`smartthings_probe.py` также читает
  `%LOCALAPPDATA%\oko\smartthings_token.txt`). Часть проб отправляет команды
  машине (`st_mode_walk.py`, `st_full_walk.py`, `st_option_probe.py`,
  `st_power_test.py`, `st_pause_test.py`; `st_name_walk.py` выбирает программу);
  `st_course_map.py` работает без сети — по сохранённому состоянию.

Проект однопользовательский: бот отвечает только ID из `ADMIN_USER_IDS`.

## Что умеет

- **Диалог с памятью.** Журнал переписки в `data/memory/memory.db`
  (ключ — локальный `subject_id`, а не Telegram ID). `/memory` — что хранится,
  `/forget` → `/forget confirm` — полное удаление.
- **База знаний с ручной модерацией.** Файл в `data/knowledge/` → карантин
  (`staging/`) → кнопки Approve/Reject в Telegram с проверкой хэша → индексация
  в SQLite и ChromaDB. `/discuss <файл>` — разговор по одному документу целиком;
  весь ответ проходит того же судью в режиме «только блокировка» (без прохода коррекции).
  Ответ, который не помещается в окно судьи (в любом режиме), проверяется по фрагментам
  с перекрытием: результат показывается только при PASS на каждом фрагменте.
- **Судья ответов.** Каждый ответ проверяется вторым вызовом той же модели
  (`temperature=0`) по двум правилам из `src/manifesto.py`. FAIL → одна
  попытка коррекции, HALT → блокировка. Нераспознанный вердикт и
  неустранённое нарушение не отдаются пользователю.
- **Отказоустойчивость.** Транспортные сбои Ollama не запускают повторных
  вызовов модели (F1); предохранитель `CircuitBreaker` отклоняет запросы при
  массовых нарушениях; 14 служебных кодов `[ERR: …]` с фиксированным уровнем
  лога («светофор»), см. `docs/kernel_codes.txt`.
- **Игровой режим.** `game_watcher.ps1` (v2): пока идёт игра из `games.txt`, бот
  продолжает работать (устройства, ТВ, Garmin, печать), а модели выгружаются из VRAM.
  Вопросы к модели в это время получают ответ-заглушку (`src/game_mode.py`, режим `sleep`);
  `/force_brain [минуты|off]` временно включает модель. `OKO_GAME_MODE=0` отключает режим.

## Архитектура

```mermaid
flowchart LR
    TG[Telegram] --> BOT["src/bot.py, allowlist ADMIN_USER_IDS"]
    SHELL["Oko Shell, src/shell_channel.py, только loopback"] --> BOT
    BOT --> ROUTER["src/router.py, правила раньше модели"]
    ROUTER -->|команда устройству| DEV["src/tv_bot_handler.py, шлюз Σ src/sigma_gate.py"]
    ROUTER -->|не взято правилами| HYG["DataHygieneFilter, src/data_hygiene.py"]
    HYG --> GOV["AgentGovernor, src/governor.py: судья, CircuitBreaker"]
    GOV --> OLLAMA[Ollama]
    BOT --- MEM["MemoryCore, data/memory/memory.db"]
    BOT --- RAG["ChromaDB oko_rag/ и knowledge_base.db"]
    KN["data/knowledge/"] --> WATCH["src/run_system.py"] --> STG["staging, Approve/Reject в Telegram"] --> IDX["src/knowledge_indexer.py"] --> RAG
