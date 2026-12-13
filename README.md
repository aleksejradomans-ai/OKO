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
  массовых нарушениях; 15 служебных кодов `[ERR: …]` с фиксированным уровнем
  лога («светофор»), см. `docs/kernel_codes.txt`.
- **Игровой режим.** `game_watcher.ps1` (v2): пока идёт игра из `games.txt`, бот
  продолжает работать (устройства, ТВ, Garmin, печать), а модели выгружаются из VRAM.
  Вопросы к модели в это время получают ответ-заглушку (`src/game_mode.py`, режим `sleep`);
  `/force_brain [минуты|off]` временно включает модель. `OKO_GAME_MODE=0` отключает режим.
- **Боевой шлюз Σ для ТВ.** По умолчанию вердикт Σ только пишется в журнал. При `OKO_SIGMA_LIVE=1` команда ТВ уходит,
  только если шлюз (`src/sigma_gate.py`) дал `EXECUTE`; запись в ТВ возможна лишь через `src/tv_bot_handler.py::_execute`:
  шлюз выдаёт одноразовый пропуск на ровно эту запись, клиент ТВ проверяет его перед каждым запросом
  (`src/sigma_live.py::check_write`). Пути записи мимо шлюза (повтор пробуждения, мосты подсветки и звука, CLI) в боевом
  режиме отказывают (`sigma_live.tv_client`, `refusal`). Если боевой режим включён, а модуль шлюза не загрузился, команды ТВ
  не отправляются (HALT, код `SIGMA_MODULE_MISSING`). Тревога Σ хранится в отдельном файле с цепочкой хэшей: пропажа файла
  или разрыв цепочки останавливают шлюз (`src/sigma_gate.py::_load_latch`).
- **Согласия Оператора с подписью.** Ответ Оператора в Telegram (`/consent`, `src/consent_bot.py`) пишет запись в журнал
  согласий и печать Ed25519 (`src/consent_handler.py`, `src/consent_sig.py`); блоки сами не подписывают. CI принимает новую
  строку разрешения только с печатью, проверенной открытым ключом опубликованной базы; печать действует 7 суток и один блок,
  запись журнала используется один раз. Отпечаток ключа сверяется с переменной репозитория `CONSENT_KEY_FP`
  (`tools/weakening_guard.py --key-anchor`). Подпись пакетная: обычные строки блока (`/consent all`) и строки красной зоны
  (`/consent red`) — раздельные пакеты, в карточке красной зоны каждая строка видна целиком.
- **Пульт выпуска (КПП).** Кнопка в Telegram запускает шаг блока только из закрытого списка действий
  (`SELFRUN`, `RUN`, `STAGE`, `PROMOTE`; `MIND_ASK` — только уведомление) для хозяина в личном чате, по одноразовой кнопке
  на 60 минут, после проверки хэша пакета (`src/kpp.py`, `src/kpp_bot.py`). `PROMOTE` дополнительно требует слово.
  Шаг идёт без повышения прав, без строки оболочки (`cmd.exe /d /c <скрипт>`), с окружением без секретных переменных,
  из защищённой рабочей копии проверенных файлов; отчёты и картинки шага кладутся в лоток вне папки блока. Квитанция
  собирается из белого списка полей (`src/receipts.py`). КПП не создаёт свою базу сам: нет `kpp.db` — кнопки закрыты.
- **Отчёт за сутки.** Кнопка «📋 Отчёт за сутки» и ежедневная отправка в 21:00 по зоне Оператора
  (`src/daily_report.py`, `src/bot.py::install_daily_report`, `daily_check_job`): службы, модель, сбои за 24 часа, GPU,
  число запросов. Без модели; нет данных — пишется «нет данных», а не ноль.
- **Сторожа CI.** Сторож ослабления тестов, охраняемая зона, сторож тел тестов карты и закрепление workflow по sha256
  (`docs/GUARDS.md`); мутационные проверки красной зоны (`tools/guard_mutation_smoke.py`, `tools/impl_mutation_smoke.py`).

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
```

Службы Windows (NSSM, `setup_service.ps1`): `OkoBot` (`src/bot.py`) и `OkoWatcher` (`src/run_system.py`).
Подробная карта модулей и потоков — `docs/ARCHITECTURE.md`; правила безопасности и честные пробелы —
`docs/SECURITY.md`; архитектурные инварианты движка — `docs/INVARIANTS.md`; отдельные решения — `docs/ADR-*.md`;
история изменений — `CHANGELOG.md`.

## Требования

- Windows 10/11 (Linux-юниты в `deploy/` есть, но основной деплой — Windows + NSSM)
- Python 3.11+ (проверено на 3.12 и 3.13)
- [Ollama](https://ollama.com) с моделью генерации и моделью эмбеддингов
  (имена задаются в `.env`, умолчания — в `src/config.py` и `oko_rag/rag_config.py`)
- Для OCR в PDF: [Tesseract](https://github.com/tesseract-ocr/tesseract)
- Для служб Windows: [NSSM](https://nssm.cc)

## Установка

```powershell
git clone https://github.com/aleksejradomans-ai/OKO.git oko; cd oko
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r oko_rag\requirements.txt
ollama pull gemma2
ollama pull bge-m3
Copy-Item .env.example .env      # заполнить TELEGRAM_TOKEN и ADMIN_USER_IDS
```

Запуск вручную (из корня репозитория):

```powershell
$env:PYTHONPATH = (Get-Location).Path
python src\bot.py          # бот
python src\run_system.py   # наблюдатель за data\knowledge
```

Как службы (PowerShell от администратора, `nssm.exe` в корне репозитория):

```powershell
.\setup_service.ps1 -PythonExe C:\path\to\python.exe
```

## Тесты

```powershell
python -m pytest src -q
```

Тесты не обращаются к Ollama и Telegram и не читают `.env`: `src/conftest.py`
подставляет временный `AI_BASE_DIR`, фиктивный токен и пустой список админов.
`test_enforce_compliance_live.py` и `scripts/` — ручные проверки на живой Ollama.

CI (GitHub Actions, `.github/workflows/pytest.yml`) — три джоба:

- `pytest-windows` (windows-latest) и `pytest-linux` (ubuntu-latest), Python 3.12, таймаут 45 минут: сторож ослабления
  тестов (по коду снимка и по коду опубликованной базы), мутационные проверки сторожа и реализации, затем тот же набор
  `pytest src` плюс `test_data_hygiene.py`, `tools/test_calibrate_sigma.py`, `tools/test_check_sigma_2e.py`. Пропуски
  сверяются строго, по платформе: `.github/known_skips.txt` и `.github/known_skips_linux.txt`; ожидаемые падения —
  `.github/known_xfail.txt`; лишний или пропавший пропуск — красный джоб.
- `control-map` — после обоих джобов: карта контроля `docs/control_map.csv` по отчётам JUnit **обеих** платформ
  (`tools/verify_control_map.py`) и сверка `docs/CONTROL_MAP.md` со свежей копией; код выхода не 0 — красный джоб.
  Итог виден в аннотации проверки: `both_platforms=yes|no EXIT=<n>`.

## Известные ограничения

- Судья — эвристика на той же малой модели; возможны ложные HALT/FAIL.
  Если судья сам упал не по транспорту (битый ответ Ollama), проверка повторяется один раз;
  при повторном сбое ответ не показывается (`[ERR: JUDGE_ERROR]`, статус `UNCHECKED`). Три таких
  сбоя подряд — состояние `JUDGE_DEGRADED` и одно сообщение об этом; при восстановлении — одно
  сообщение, что проверка снова работает.
- Длинный ответ судья проверяет по кускам: каждый кусок отдельно, без коррекции; блокировка или сбой на
  любом куске блокирует весь ответ. Ответ длиннее восьми кусков не показывается (`[ERR: JUDGE_TOO_LONG]`,
  без усечения). Противоречие между утверждениями из далёких друг от друга кусков судья при этом не видит.
- Индекс памяти пока `_NullIndex`: в контекст попадают только последние 10 сообщений.
- Весь ввод проходит через серверы Telegram до любых локальных фильтров.
- `Registry` — JSON-файл без межпроцессной блокировки (staging уже в SQLite).
- Модель склонна к непрошенным советам; судья их ловит не всегда.
- Потолок громкости 15 действует для знаковых команд («+3», «++»); обычное «громче» и «громкость 20» им не ограничены
  (`docs/SECURITY.md`, §5).
- Песочница для проверки патчей убирает файлы секретов и секретные переменные, но диск и сеть дочернему процессу доступны:
  это не граница безопасности.
- Рабочая копия КПП закрыта для других учётных записей, но процесс под той же учётной записью, что и бот, может добавить в неё
  файл; КПП это обнаруживает по итогам шага (квитанция RED, код `pkg_changed`), а не предотвращает (`src/kpp.py::make_run_copy`).

## Лицензия

MIT, см. файл `LICENSE`.
