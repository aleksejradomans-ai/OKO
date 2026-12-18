# Глава 2. Архитектура

Глава описывает, какие процессы входят в «Око», как они стартуют, и по каким путям идут данные. Каждое утверждение
привязано к коду снимка (формат `путь::символ`, см. главу 0). Что лежит в базах и файлах — глава 4; где проходят
границы доверия — глава 3.

## 2.1. Процессы и точки входа

| процесс | точка входа | что делает | файлы состояния процесса |
|---|---|---|---|
| Бот | `src/bot.py::main` | Telegram-бот: проверка отправителя, маршрутизация, вызов модели и судьи, память, кнопки карантина документов, фоновые задачи | `bot.pid`, `bot.heartbeat` в каталоге данных (`src/bot.py::main`, `src/bot.py::heartbeat_job`) |
| Наблюдатель | `src/run_system.py::main` | следит за `knowledge/`, ставит файлы в карантин; снаружи бота следит за его heartbeat; отправляет уведомления из ящика | `run_system.pid`, `run_system.heartbeat` (`src/run_system.py::main`) |
| Сторож здоровья | `src/process_watchdog.py::main` | по pid-файлу, heartbeat и логу целевого процесса проверяет: свежесть heartbeat, число строк ERROR/CRITICAL в окне, потолок памяти | читает файлы целевого процесса (`src/process_watchdog.py::check_heartbeat`, `check_error_rate`, `check_memory`) |
| Окно на ПК | `src/oko_shell.py` (GUI, PyQt6), клиент `src/shell_client.py` | показывает чат и «тахограф»; текст отдаёт боту по локальному TCP | сервер канала — внутри процесса бота: `src/shell_channel.py::ShellChannel` |
| Наблюдатель игр | `game_watcher.ps1` | пока идёт процесс из `games.txt`, пишет флаг игрового режима и выгружает модели из VRAM | `game_mode.flag`, `brain_force.flag` |
| Управление службами | `oko-ctl.ps1` | `start` / `stop` / `restart` / `status` / `logs` через `nssm.exe` | — |
| Установка служб | `setup_service.ps1` | ставит две службы NSSM (бот и наблюдатель) | — |
| Сторожа Linux | `deploy/oko-bot-watchdog.service`, `deploy/oko-watcher-watchdog.service` | запускают `process_watchdog.py` рядом с юнитами бота и наблюдателя | — |
| Ручные инструменты | `tools/*` (глава 20), пробы `src/*_probe.py`, `src/st_*.py` | разовые проверки, калибровка, карта контроля | — |

Сторож здоровья сам не перезапускает процесс: при деградации он посылает целевому процессу сигнал завершения
(`src/process_watchdog.py::terminate_target`), а перезапуск — задача менеджера служб (в модульной строке файла
сказано, что откат кода он намеренно не делает).

### Службы, логи и расхождения между скриптами

Имена служб и пути логов в скриптах репозитория **не совпадают** — оба варианта приведены как есть, расхождение
вынесено в отчёт.

| источник | службы | журналы |
|---|---|---|
| `setup_service.ps1` (NSSM) | `OkoBot` (`src/bot.py`), `OkoWatcher` (`src/run_system.py`) | `logs\OkoBot.stdout.log`, `logs\OkoBot.stderr.log`, `logs\OkoWatcher.stdout.log`, `logs\OkoWatcher.stderr.log`; ротация NSSM по 10 485 760 байт (`AppRotateBytes` в `setup_service.ps1`) |
| `oko-ctl.ps1` | `OllamaService`, `OkoSystemWatcher`, `OkoBotService` (переменные `$servicesUp` / `$servicesDown`) | команда `logs` читает `logs\bot_stderr.log` |
| `game_watcher.ps1` | проверяет и запускает службу `OkoBot` (`$BotService`) только при переходе со старого формата флага | `logs\game_watcher.log` (`$LogFile`) |
| `deploy/oko-bot.service`, `deploy/oko-watcher.service` (systemd) | `oko-bot`, `oko-watcher` и сторожа `oko-bot-watchdog`, `oko-watcher-watchdog` | `<data>/bot.log` и `<data>/run_system.log` (`StandardOutput=append:`); сторожа читают те же файлы |
| `src/daily_report.py::EXPECTED_SERVICES` | ожидает `OkoBot`, `OkoWatcher`, `ollama` | — |
| `src/hud_state.py::query_service` | по умолчанию опрашивает службу `OkoBot` | — |

Следствие: после установки через `setup_service.ps1` команда `oko-ctl.ps1 status` ищет службы с другими именами, а
`oko-ctl.ps1 logs` читает файл, которого `setup_service.ps1` не создаёт. Какой из двух вариантов «правильный», по коду
не определить.

Ещё одно расхождение внутри кода: в комментарии `src/bot.py::handle_staging_callback` упомянута служба
`OkoGameWatcher`, а ни один скрипт репозитория такую службу не ставит; способ запуска `game_watcher.ps1` в репозитории
не описан.

Логгер пишет только в stderr (`src/logger.py::setup_logging`, формат `LOG_FORMAT`); файл появляется только за счёт
менеджера служб. Путь лога, по которому работают «сон» бота и телеметрия, задаёт переменная `OKO_LOG_FILE`; без неё
«сон» выключен (`src/config.py::OKO_LOG_FILE`, `src/bot.py::sleep_cycle_job`).

### Каталог данных

Корень данных — `config.BASE_DIR`: переменная `AI_BASE_DIR`, умолчание `./data`, путь резолвится относительно
рабочей папки процесса (`src/config.py::BASE_DIR`). Поэтому юнит systemd закрепляет рабочую папку
(`WorkingDirectory=` в `deploy/oko-bot.service`), а при старте в лог попадает имя каталога и признак существования
(`src/config.py`, строка `[config] BASE_DIR resolved`).

Часть модулей не использует `config.BASE_DIR`, а берёт `<корень репозитория>/data` напрямую — см. раздел 4.5 о
расхождении расположений.

## 2.2. Старт бота

Последовательность `src/bot.py::main`:

1. `oko_logger.setup_logging()` — один раз за процесс (`src/logger.py::setup_logging`).
2. Запись `bot.pid` (до любой другой инициализации).
3. Если `ADMIN_USER_IDS` пуст — предупреждение; бот молчит для всех (`src/config.py::ADMIN_USER_IDS`).
4. `Registry()` и `AgentGovernor()` (судья, предохранители, HTTP-клиент к Ollama); `ComplianceMonitor` для входного
   трафика; `StagingRepository.setup_database()` и `StagingManager` (очередь карантина документов в SQLite).
5. Построение приложения Telegram и подключение обработчиков по группам:
   - группа −3: фильтр устаревших обновлений `src/bot.py::drop_stale_updates` — всё, что старше запуска процесса или без
     даты, отбрасывается;
   - группа −2: охранник неподдерживаемых типов `src/bot.py::refuse_unsupported` и текстовый шлюз КПП
     `src/kpp_bot.py::text_gate`;
   - группа −1: учёт активности `src/bot.py::_touch_activity`, перехват кнопок ежедневного отчёта
     `src/bot.py::install_daily_report`;
   - группа 0: команды `/status`, `/memory`, `/talk`, `/lock`, `/discuss`, `/enddiscuss`, `/forget`, `/newepoch`, `/tv`,
     `/consent`, `/garmin`, `/force_brain`, `/cam`, `/amb`; обработчик кнопок `handle_staging_callback`; приём документов;
     голос `handle_voice`; обычный текст `handle_message`.
6. Фоновые задачи (`app.job_queue`):

| задача | периодичность | символ |
|---|---|---|
| проверка здоровья и алерты | `ALERT_CHECK_INTERVAL_S`, по умолчанию 60 с | `src/bot.py::alert_checker_job` |
| уведомление о новых документах в карантине | `STAGING_CHECK_INTERVAL_S`, по умолчанию 10 с, первый запуск через 5 с | `src/bot.py::staging_monitor_job` |
| heartbeat | 30 с | `src/bot.py::heartbeat_job` |
| ежедневный отчёт, замер GPU | 300 с | `src/bot.py::daily_check_job`, `gpu_sample_job` |
| автосброс режима ТОЛК | 60 с | `src/bot.py::talk_expiry_job` |
| срок хранения памяти | 6 ч (работает, только если `OKO_MEMORY_TTL_DAYS` > 0) | `src/bot.py::memory_ttl_job` |
| цикл «сна» (сводка лога) | `SLEEP_CHECK_INTERVAL_S`, по умолчанию 300 с | `src/bot.py::sleep_cycle_job` |
| сводки Garmin | 08:00 по местному поясу — `run_daily`; вечерняя — через `daily_check_job` | `src/bot.py::garmin_job` (только при `garmin_report.enabled()`) |
| прогрев распознавания речи | один раз через 20 с | `src/bot.py::_stt_warmup` |
| наблюдение за техникой | `device_watch.poll_interval_s()`: 60 с по умолчанию, не меньше 30 | `src/bot.py::device_watch_job` (только при `device_watch.enabled()`) |
| смена сети | `net_context.POLL_S` = 60 с | `src/bot.py::net_context_job` |
| сканирование карточек КПП | `SCAN_INTERVAL_S` = 15 с | `src/kpp_bot.py::scan_job` |

7. `app.run_polling(drop_pending_updates=True)` — очередь Telegram до старта процесса не исполняется.
8. В `post_init` (до первого опроса): ожидание модели `wait_for_model` — до 6 попыток с паузами 3, 6, 12, 24, 30 с
   (`src/bot.py::_startup_delays`, `STARTUP_BACKOFF_CAP_S`); не дождались — `RuntimeError`, бот не начинает опрос;
   запуск клиента `governor.start()`; каталог функций `_caps_apply`; журнал событий `event_log.init`; проверка
   `report_sigma_module_missing`; канал окна `shell_channel.start_from_config` (ошибка запуска канала — только
   предупреждение).

`Registry.boot_check` (проверка записи в каталог и доступности порта Ollama) определён в `src/registry.py::Registry.boot_check`,
но из рабочего кода не вызывается — только тестами; фактическая проверка модели при старте — `check_model_loaded`
через `wait_for_model`.

## 2.3. Старт наблюдателя

`src/run_system.py::main`: `run_system.pid`; создание `knowledge/`; `StagingRepository.setup_database()` (идемпотентно, так
как два процесса стартуют без гарантированного порядка); два наблюдателя файловой системы — за `knowledge/`
(`KnowledgeHandler`) и за `oko_rag/documents/` (`OkoRagDocumentsHandler`, переносит файлы в `knowledge/`); стартовый
проход `_schedule_existing` ставит в очередь файлы, которые лежали в `knowledge/` до старта. В цикле раз в секунду:
каждые `BOT_WATCH_EVERY_S` = 5 с — проверка heartbeat бота (`beacon.HeartbeatWatch`), каждые `OUTBOX_EVERY_S` = 15 с —
ящик уведомлений (`notify_outbox.OutboxWatch`), каждые 30 с — собственный heartbeat. Обе подсистемы (heartbeat-сторож и
ящик) при сбое создания не мешают основной работе: ошибка пишется в лог и они отключаются (`_bot_heartbeat_watch`,
`_outbox_watch`).

## 2.4. Поток 1 — текстовое сообщение

Порядок в `src/bot.py::handle_message`; затем `src/bot.py::_route_reply` и `src/bot.py::process_logic`.

```mermaid
flowchart TD
    IN["сообщение Telegram или окна"] --> ACL{"id в ADMIN_USER_IDS и свой личный чат?"}
    ACL -->|нет| DROP["тишина (в лог только id и длина)"]
    ACL -->|да| MODE["ТОЛК (sandbox_talk), оценки (rating_log), раскладка (layout_fix), режим ТВ, печать"]
    MODE --> RT["_route_reply: host_only, sign_route, router.route, bind_layer"]
    RT -->|ответ модулем| CODE["ответ кодом, модель не вызывается"]
    RT -->|BRAIN или сбой маршрута| PL["process_logic"]
    PL --> GM{"game_mode: sleep?"}
    GM -->|да| SLEEP["SLEEP_TEXT"]
    GM -->|нет| SQ{"self_question и не хозяин?"}
    SQ -->|да| SELFT["role_guard.SELF_TEXT"]
    SQ -->|нет| HYG["DataHygieneFilter.dispatch: маскирование"]
    HYG --> CTX["история 10 сообщений, база знаний, факты дома"]
    CTX --> GOV["AgentGovernor.execute_request: модель, судья"]
    GOV --> OUTG["сторожа ответа: role_guard, fake_api, fake_done, anti-echo"]
    OUTG --> MEM["запись в память memory.db"]
    MEM --> OUT["ответ Telegram"]
```

Шаги и опоры:

1. Отправитель. Только `from_user.id` из `ADMIN_USER_IDS` **и** только в собственном приватном чате
   (`src/bot.py::_owner_chat_ok`: тип чата `private` и `chat.id == user_id`). Чужой id — предупреждение с id и длиной
   текста, текст не пишется; групповой чат — тишина (`src/bot.py::handle_message`).
2. Режимы до маршрутизатора (в порядке кода): кнопки ТОЛК / БОЕВОЙ (`sandbox_talk.BTN_TALK`, `BTN_LOCK`), активный
   режим ТОЛК (`_talk_turn`), оценка `#так` / `#нетак` (`rating_log.parse`), исправление раскладки
   (`layout_fix.normalize`), режим телевизора (`_tv_mode_active`, окно `TV_MODE_S` = 300 с), «печать» отдельным
   сообщением (`doc_print.wants_print`).
3. Маршрутизатор. `_route_reply` проверяет: хозяин (`host_only.is_host`, затем `router.host_route`); знаковые команды
   «+N»/«−N» (`tv_bot_handler.sign_route`); `router.route` (при игровом сне без модели смысла — `intent=None`); связки
   `bind_layer`. Виды маршрута: `TV`, `SELF`, `HINT`, `CLARIFY`, `HISTORY`, `TVSTATE`, `DEVICES`, Garmin — ответ даёт код;
   `BRAIN` — идёт к модели. Сбой маршрутизатора: исключение ловится, пишется `ROUTE_ERROR`, текст уходит модели, а не
   устройству (`src/bot.py::_route_reply`, блок `except`).
4. `process_logic`: игровой сон (`game_mode.brain_asleep`) → шаблон вопроса о себе (`role_guard.self_question`; у хозяина
   шаблон снят) → фильтр гигиены → история (`HISTORY_LIMIT` = 10 сообщений) и база знаний
   (`retrieve_context`), факты дома (`_home_facts`) → `AgentGovernor.execute_request`.
5. После ответа модели: нормализация и сторожа выхода — `role_guard.normalize_answer`, `health_cut`, `stamp_cut`;
   `router.fake_api`, `router.fake_done`, `role_guard.false_memory`, `receipts` (`_anti_echo`), `role_guard.observe`; обмен
   пишется в память только если ни один сторож не остановил запись (`_save_exchange`). В ходе разговора об устройстве,
   где команда не исполнялась, реплика модели сохраняется с меткой `router.NO_EXEC_TAG`.
6. Окно на ПК использует те же обработчики: `src/shell_channel.py::dispatch` вызывает `handle_message` / `handle_tv` /
   `handle_status`; своего маршрута и своего вызова модели у канала нет.

`DataHygieneFilter` не блокирует: `dispatch` всегда возвращает `is_allowed=True` (`src/data_hygiene.py::DataHygieneFilter.dispatch`),
поэтому ветка `[BLOCKED: …]` в `process_logic` с этим фильтром недостижима.

## 2.5. Поток 2 — модель и судья

`src/governor.py::AgentGovernor`:

1. Предохранитель качества `CircuitBreaker(error_threshold=0.5, min_sample=10, cooldown_s=PROBE_COOLDOWN_S)` с
   `PROBE_COOLDOWN_S = 60.0` (`src/governor.py::AgentGovernor.__init__`). В состоянии `OPEN` запрос отклоняется кодом
   `SYSTEM_DEGRADED` без обращения к модели; в `HALF_OPEN` пропускается одна проба (`execute_request`).
2. `_run_request` → `_process` (запрос к модели через `_route_to_llm`, ограничение одновременных вызовов
   `GPU_CONCURRENCY`, по умолчанию 1) → `_enforce_compliance` (судья) → `_cjk_guard`.
3. Предохранитель связи `TransportGate` (`src/transport_gate.py::TransportGate`): после `THRESHOLD` = 3 транспортных сбоев
   подряд запросы не уходят, пауза `BASE_S * 2**step` от 5 с до потолка `MAX_S` = 300 с с разбросом ±20 %; проба —
   `GET /api/version`.
4. Судья — второй вызов той же модели с `DETERMINISTIC_OPTIONS`; допустимые вердикты `PASS`, `FAIL:POL_001`,
   `HALT:POL_002` (`src/governor.py::AgentGovernor._parse_verdict`). Нераспознанный вердикт, сбой судьи, слишком
   длинный ответ — ответ не выдаётся: `JUDGE_UNPARSEABLE`, `JUDGE_ERROR`, `JUDGE_TOO_LONG`
   (`_enforce_compliance`, `_judge_failure`, `_judge_too_long`). Длинный ответ проверяется кусками с нахлёстом
   `JUDGE_CHUNK_OVERLAP_PCT` = 10 %, кусков не больше `JUDGE_CHUNK_MAX` (по умолчанию 8).
5. Служебные коды — единый реестр `YELLOW_CODES` (8), `RED_CODES` (6), `SPLIT_CODES` (1), всего 15
   (`src/governor.py::SERVICE_CODES`); неизвестный код — `ValueError` (`log_service_code`).

Мимо судьи идут: ответ, целиком равный одному служебному маркеру (`is_service_marker`); ответы кода (шаблоны,
команды). Режим ТОЛК проходит судью «только блокировка» (`src/bot.py::_talk_judge` → `_judge_block_only`).

## 2.6. Поток 3 — команда устройству и запись в телевизор через Σ

```mermaid
flowchart LR
    R["router: TV / /tv / связка"] --> H["tv_bot_handler.handle"]
    H --> E["tv_bot_handler._execute"]
    E --> F{"OKO_SIGMA_LIVE=1 или OKO_SIGMA_SHADOW=1?"}
    F -->|нет| CORE["_execute_core: клиент ТВ"]
    F -->|да| G["tv_bot_handler._sigma_before → sigma_gate.Gate.before: вердикт Σ"]
    G -->|боевой, не EXECUTE| STOP["команда не отправляется"]
    G -->|боевой, EXECUTE| P["sigma_live.carry(ticket)"]
    G -->|теневой| J["вердикт в журнал, команда как раньше"]
    P --> CORE
    J --> CORE
    CORE --> TV["tv_control.TVClient._request: check_write"]
    CORE --> LOG["журнал logs/sigma_shadow.jsonl"]
```

- Единственная точка исполнения команд телевизору — `src/tv_bot_handler.py::_execute`. Без `OKO_SIGMA_SHADOW=1` и без
  `OKO_SIGMA_LIVE=1` шлюз Σ не вызывается вовсе (`_execute`: ветка `not shadow_enabled() and not live`).
- Флаг боевого режима читает одна функция `src/sigma_live.py::live` (`OKO_SIGMA_LIVE` в окружении процесса). Если модуль
  шлюза не импортируется, `sigma_gate.live_enabled` возвращает `True` (шлюз ведёт себя как боевой), а `_execute` при
  `sigma_gate is None` и боевом флаге возвращает отказ без отправки (`SIGMA_MISSING_WHY`).
- В боевом режиме `_sigma_live_block` не пропускает вердикты кроме `EXECUTE`; при тревоге `A_t = 1` выполняется только
  контрольное чтение (`Gate.probe`, клиент-обёртка `_ProbeTV` разрешает только `get_*`).
- Одноразовый пропуск: шлюз выпускает `TVPass` (`src/sigma_gate.py::TVPass`), курьер `_execute` несёт его через
  `sigma_live.carry`, а сам клиент телевизора перед отправкой байтов вызывает `sigma_live.check_write`
  (`src/tv_control.py::TVClient._request`). Запись без пропуска, с чужим, повторным или просроченным пропуском →
  `BypassRefused`.
- Точки записи в ТВ мимо шлюза (мост подсветки, звук, CLI, проба, `/cam calib auto`, повтор пробуждения) берут клиента
  только через `src/sigma_live.py::tv_client` и при боевом флаге ничего не пишут. Лампы (`amb_music`) в боевом режиме
  молчат совсем (`src/amb_music.py::lamps_closed`).
- Потолок громкости 15 действует для знаковых команд (`src/tv_commands.py::SIGN_VOLUME_MAX`).
- Теневой журнал `logs/sigma_shadow.jsonl` (путь `OKO_SIGMA_SHADOW_PATH`) пишет только поля белого списка
  `src/tv_bot_handler.py::SHADOW_FIELDS`.

## 2.7. Поток 4 — документ → карантин → база знаний

```mermaid
flowchart LR
    TGD["документ из Telegram"] --> INC["data/incoming + кнопки doc_intake"]
    INC -->|в базу| K["data/knowledge/"]
    D["oko_rag/documents/"] -->|перенос| K
    K --> W["KnowledgeHandler: debounce, backup"]
    W --> S["StagingManager.move_to_staging: sha256, дубли пропускаются"]
    S --> T["Telegram: Approve / Reject"]
    T -->|Approve| A["StagingManager.approve: сверка sha256"]
    A --> I["knowledge_indexer.process_single"]
    I --> DB["knowledge_base.db"]
    I --> C["ChromaDB: oko_rag/indexer"]
    I -->|empty, unreadable| RJ["archived/rejected"]
    C --> RET["oko_rag/retriever.build_context"]
```

- Расширения, которые видит наблюдатель: `.txt .py .js .sql .pdf .docx .xlsx` (`src/run_system.py::WATCHED_EXTENSIONS`).
  Перед постановкой в очередь делается резервная копия, не больше `MAX_BACKUPS_PER_FILE` (50) на файл
  (`src/run_system.py::KnowledgeHandler._backup_file`, `_cleanup_old_backups`).
- Дубликат по байтам не ставится в очередь (`StagingManager.move_to_staging` возвращает `None`).
- Approve: `StagingManager.approve` сверяет sha256; несовпадение — `ValueError`, бот показывает сообщение
  о подмене файла (`src/bot.py::handle_staging_callback`). Индексация идёт в отдельном потоке
  (`asyncio.to_thread`).
- `process_single`: PDF читает `oko_rag/loader.py::load_document` (с OCR для сканов), Office — `office_text.extract`,
  остальное — UTF-8; пустой или нечитаемый файл не пишется ни в SQLite, ни в ChromaDB и уходит в `archived/rejected`;
  дубль по `content_hash` пропускается (`INSERT OR IGNORE`, уникальный индекс `idx_content_hash`).
- Поиск отбрасывает источники по маске имени (`OKO_RAG_BRAIN_EXCLUDE`, умолчание `tv_philips_api_*`) и, при
  заданном `OKO_RAG_MAX_DISTANCE`, чанки дальше порога; умолчание порога — 0 (порог выключен)
  (`oko_rag/retriever.py::build_context`, `_max_distance`).

## 2.8. Поток 5 — согласие → подпись → проверка в CI

1. Командой `/consent` (только хозяин — `host_only.is_host` — и только из собственного личного чата) бот показывает
   строки изменения и принимает ответ `1` или `0` (`src/bot.py::handle_consent` → `src/consent_bot.py::telegram_command`).
   Окно на ПК к этой команде маршрута не имеет: обработчик отказывает любому каналу, кроме Telegram
   (докстринг `src/bot.py::handle_consent`, словарь обработчиков в `src/bot.py::post_init` не содержит `consent`).
2. `src/consent_handler.py::answer_live` / `answer_live_batch` — единственный подписывающий: пишет запись в журнал
   согласий (`src/consent.py`) и при ответе `1` ставит печать Ed25519 в файл ожидания; блоки скриптов только переносят
   печати, сами не подписывают.
3. В CI сторож `tools/weakening_guard.py` (запускается в `.github/workflows/pytest.yml`) проверяет все новые или
   изменённые строки разрешений: печать должна проверяться открытым ключом базовой ревизии
   (`src/consent_sig.py::check_delta`); срок печати `TTL_DAYS` = 7; строка одноразовая (журнал `.github/consent_used.txt`).
4. Журнала согласий в CI нет: CI проверяет формат, уникальность и подпись, а не запись журнала; сверка записи журнала с
   строкой — на ПК (`tools/consent_lines.py`).

Подробности и пределы — главы 5 и 22.

## 2.9. Поток 6 — карточка КПП → запуск → квитанция

1. Сканер `src/kpp_bot.py::scan_job` (каждые 15 с) через `Kpp.scan` находит файлы запросов
   `REQUEST_<ЗАДАЧА>_<ДЕЙСТВИЕ>.json` в папках блоков и выпускает карточку с одноразовым ключом (nonce).
2. Нажатие — `src/kpp_bot.py::on_press` → `Kpp.press`: проверяются владелец и его личный чат, ключ (известен,
   выпущен этим процессом, не использован, не просрочен, 60 минут — `NONCE_TTL_S`), хэш пакета, условие действия.
3. `Kpp.launch` собирает копию проверенных байтов (`make_run_copy`), удерживает её на запись (`PackageHold`), запускает
   скрипт шага и после шага проверяет периметр (`after_step`). `GREEN` — только если код выхода 0 и последняя строка
   `SIGNAL:` равна `SIGNAL: 1`; иначе `RED` или `REFUSED` (`src/kpp.py::Kpp.launch`).
4. Квитанция собирается строго по белому списку полей (`src/receipts.py::build`) и отправляется владельцу; каждое
   событие пишется в журнал `journal_b35.jsonl` (`src/receipts.py::append_journal`).

Действия закрыты списком `ACTIONS` = `SELFRUN`, `RUN`, `STAGE`, `PROMOTE`, `MIND_ASK` (`src/kpp.py::ACTIONS`); путь
скрипта собирается из кода действия и имени блока, путь из сообщения или файла запроса не принимается
(`src/kpp.py::script_path`).

## 2.10. Поток 7 — уведомления владельцу

- Heartbeat бота следит процесс-наблюдатель, а не сам бот: потеря и восстановление — по одному сообщению
  (`src/beacon.py::HeartbeatWatch`, отправитель `beacon.notify_sender` → `tools/notify.py::notify`).
- Ящик уведомлений: файл `<имя>.json` в `<data>/notify_outbox` с ровно двумя ключами `status` и `text`; не более
  `RATE_MAX` = 10 в час, `PER_TICK` = 3 за проход; результат — подпапки `sent/`, `failed/`, `rejected/`
  (`src/notify_outbox.py::process`, `parse_request`).
- Игровой режим: наблюдатель `game_watcher.ps1` каждые 12 с (`$PollIntervalSec`) пишет `game_mode.flag`; бот только читает
  mtime файла (`src/game_mode.py::brain_mode`): `awake` (флага нет), `sleep` (игра), `force` (действует `/force_brain`),
  `stale` (флаг старше `OKO_GAME_FLAG_STALE_S` = 120 с — наблюдатель считается умершим, мозг просыпается), `disabled`
  (`OKO_GAME_MODE=0`).

## 2.11. Пакет `src/oko/**`

Пакет «Алгоритм винегрета» (`src/oko/__init__.py`: распознавание, исполнение, обучение, калибровка) в рабочий контур бота
подключён только двумя символами: `oko.memory.BindMemory` и `oko.registry.open_db` внутри
`src/bind_layer.py::default_memory` (память связок `g6.db`). `Vinaigrette` (`src/oko/pipeline.py`) в бот не импортируется;
в докстринге пакета сказано, что реальные устройства к нему не подключены (исполнение — через протокол `DeviceAdapter`).

## 2.12. Статусы подсистем (по коду)

| подсистема | статус | основание |
|---|---|---|
| бот, маршрутизатор, судья, память | готово | `src/bot.py::main` запускает; тесты — группы главы 21 |
| шлюз Σ | готово в теневом режиме; боевой режим — за флагом `OKO_SIGMA_LIVE` | `src/tv_bot_handler.py::_execute` |
| наблюдение за техникой, Garmin | за токеном; без токена выключено | `src/device_watch.py::enabled`, `src/garmin_report.py::enabled` |
| сетевой шлюз | за флагом `OKO_NET_OPEN`; из бота не вызывается | `src/net_gateway.py::Gateway.is_open`; класс `Gateway` использует `tools/net_fetch.py`; `src/tv_control.py` и `src/amb_music.py` импортируют из него только `default_data_dir` для пути файла-рубильника |
| песочница и применение патчей | не подключены к службам (только `src/cli_patch.py` и тесты) | `src/sandbox_environment.py` (докстринг), импортёры `src/patch_applier.py`, `src/cli_patch.py` |
| `src/quarantine_state.py` | не встроен в службы (докстринг), используется `src/block_finish.py` и `tools/` | `src/quarantine_state.py` |
| пакет `src/oko/**` | частично: подключена память связок | `src/bind_layer.py::default_memory` |
