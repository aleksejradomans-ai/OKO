# Архитектура «Око»

Инженерная карта: процессы, модули, потоки данных и границы контуров. Каждое утверждение опирается на файл или
символ в репозитории. Правила, которые обязан сохранять любой код, — `docs/INVARIANTS.md`; внешние контуры и
хранилища данных — `docs/SECURITY_AND_DATA.md`; правила безопасности и пробелы — `docs/SECURITY.md`.

## 1. Процессы и точки входа

| процесс | точка входа | что делает | как запускается |
|---|---|---|---|
| Бот | `src/bot.py` | Telegram-бот: маршрутизация, вызов модели, память, кнопки карантина документов | фоновый процесс; способ установки в Windows — `setup_service.ps1`; Linux — юнит в `deploy/` |
| Наблюдатель | `src/run_system.py` | следит за `data/knowledge/`, ставит файлы в карантин (staging) | фоновый процесс; Linux — юнит в `deploy/` |
| Сторож здоровья | `src/process_watchdog.py` | heartbeat, доля строк ERROR/CRITICAL в логе, потолок памяти целевого процесса | Linux — юниты сторожей в `deploy/` |
| Игровой режим | `game_watcher.ps1` | пока идёт игра из `games.txt`, пишет `game_mode.flag` и выгружает модели из VRAM | способ запуска в репозитории не описан |
| Управление службами | `oko-ctl.ps1` | `start` / `stop` / `restart` / `status` / `logs` (порядок: Ollama, наблюдатель, бот) | вручную |
| Окно на ПК (Oko Shell) | `src/shell_channel.py` | TCP только на loopback-адресе (константа `HOST`, порт `OKO_SHELL_PORT`, по умолчанию 47321), ключ `OKO_SHELL_KEY`; пустой ключ — канал выключен | внутри процесса бота |
| Служебные скрипты | `tools/*.py`, `tools/*.ps1` | ручные проверки, калибровка Σ, уведомления, карта контроля | вручную или в CI |

## 2. Поток текстового сообщения

Порядок проверок — `src/bot.py::handle_message` и `src/bot.py::_route_reply`. Канал Oko Shell передаёт текст тем же
обработчикам (`src/shell_channel.py`), своего маршрута и своего вызова модели у него нет.

```mermaid
flowchart TD
    IN["сообщение"] --> ACL{"id в ADMIN_USER_IDS?"}
    ACL -->|нет| DROP["игнор, в лог только id и длина"]
    ACL -->|да| PRE["режим ТОЛК (sandbox_talk), оценки #так/#нетак (rating_log), раскладка (layout_fix), режим ТВ, печать"]
    PRE --> RT["_route_reply: host_only.is_host, tv_bot_handler.sign_route, router.route, bind_layer"]
    RT -->|TV / SELF / HINT / CLARIFY / HISTORY / TVSTATE / DEVICES / GARMIN| CODE["ответ кодом, без модели"]
    RT -->|BRAIN или сбой маршрутизатора| PL["process_logic"]
    PL --> GM{"game_mode: sleep?"}
    GM -->|да| SLEEP["SLEEP_TEXT"]
    GM -->|нет| SQ{"role_guard.self_question?"}
    SQ -->|да, не хозяин| SELFT["role_guard.SELF_TEXT"]
    SQ -->|нет| HYG["DataHygieneFilter.dispatch: маскирует ключи, токены, реквизиты"]
    HYG --> CTX["история: HISTORY_LIMIT = 10, RAG: retrieve_context"]
    CTX --> GOV["AgentGovernor.execute_request: модель + судья"]
    GOV --> OUT["ответ"]
```

- `DataHygieneFilter` не блокирует: `dispatch` всегда возвращает `is_allowed=True` (`src/data_hygiene.py`), поэтому
  ветка `[BLOCKED: …]` в `process_logic` с этим фильтром не срабатывает.
- Сбой внутри `_route_reply` пишет в лог `ROUTE_ERROR` и отдаёт текст модели (`return None`), а не устройству.
- `router.route` в игровом режиме вызывается без модели смысла (`intent=None`), иначе — с `router.default_intent`.
- Хозяин (`src/host_only.py::is_host`, только по id из окружения): вопрос о себе идёт к модели, а не к шаблону;
  сторожа выхода при этом действуют (`process_logic`, ветка `[HOST_ONLY]`).

## 3. Модель и судья (`src/governor.py`)

- Судья — второй вызов модели с `DETERMINISTIC_OPTIONS = {"temperature": 0, "seed": 0}` по правилам
  `POL_001` / `POL_002` из `src/manifesto.py`; допустимые вердикты — `PASS`, `FAIL:POL_001`, `HALT:POL_002`
  (`docs/kernel_codes.txt`).
- Длинный ответ проверяется кусками с нахлёстом `JUDGE_CHUNK_OVERLAP_PCT = 10`; кусков не больше
  `JUDGE_CHUNK_MAX` (по умолчанию 8, переменная `OKO_JUDGE_CHUNK_MAX`, `src/config.py`); больше — `JUDGE_TOO_LONG`.
- Предохранитель качества — `CircuitBreaker(error_threshold=0.5, min_sample=10, cooldown_s=PROBE_COOLDOWN_S)`,
  `PROBE_COOLDOWN_S = 60.0`; предохранитель связи с Ollama — отдельный `TransportGate` (`src/transport_gate.py`).
- Служебные коды — единый реестр `YELLOW_CODES` (8), `RED_CODES` (6, с B33 — `SIGMA_MODULE_MISSING`), `SPLIT_CODES`
  (1); маркер `[ERR: КОД]` выдаётся только через `log_service_code`, уровень лога берётся из реестра.
- Пути ответа мимо судьи (B33, полный список): (1) текст, целиком равный одному известному маркеру
  (`is_service_marker`); (2) режим ТОЛК (`/talk`, `src/sandbox_talk.py`, `src/bot.py`) — осознанно: только текст,
  привода нет. Повтор `CJK_GUARD` (новая генерация) с B33 идёт через судью (`_judge_block_only`, `where=cjk_retry`):
  судья не дал PASS — уходит исходный проверенный текст без иероглифов (`cjk_strip`).

## 4. Контур A — команды устройствам

```mermaid
flowchart LR
    R["router: TV"] --> H["tv_bot_handler._execute"]
    H --> F{"OKO_SIGMA_SHADOW=1 или OKO_SIGMA_LIVE=1?"}
    F -->|нет| EX["_execute_core: отправка ТВ"]
    F -->|да| G["sigma_gate.Gate.before: abstraction_layer.decide"]
    G -->|OKO_SIGMA_LIVE != 1| J["вердикт в журнал, команда прежним путём"] --> EX
    G -->|OKO_SIGMA_LIVE = 1, не EXECUTE| STOP["команда не отправляется"]
    G -->|OKO_SIGMA_LIVE = 1, EXECUTE| EX
    EX --> A["Gate.after: журнал logs/sigma_shadow.jsonl"]
```

- Ядро решений — `src/abstraction_layer.py` (`decide`, `guarded_decide`, `DissonanceIntegrator`); шлюз —
  `src/sigma_gate.py` (`Gate.before`, `Gate.after`, `Gate.probe`, `live_enabled`).
- Без `OKO_SIGMA_SHADOW=1` и без `OKO_SIGMA_LIVE=1` шлюз не вызывается вовсе (`src/tv_bot_handler.py::_execute`).
- Путь журнала — `OKO_SIGMA_SHADOW_PATH` или `logs/sigma_shadow.jsonl` (`SHADOW_DEFAULT_PATH`).
- Знаковые команды «+N» / «−N» разбирает `tv_bot_handler.sign_route` до маршрутизатора; потолок громкости —
  `src/tv_commands.py::SIGN_VOLUME_MAX`.
- Связки «фраза → штатная команда» — `src/bind_layer.py` поверх правил, хранение — `src/oko/memory/`.

## 5. База знаний

```mermaid
flowchart LR
    K["data/knowledge/"] --> W["run_system.KnowledgeHandler: debounce, backup, guard_path"]
    D["oko_rag/documents/"] -->|перенос| K
    W --> S["StagingManager.move_to_staging: sha256, дубль пропускается"]
    S --> T["Telegram: Approve / Reject"]
    T -->|approve| I["knowledge_indexer.process_single"]
    I --> DB["knowledge_base.db"]
    I --> C["ChromaDB: oko_rag/indexer.get_collection"]
    C --> Q["oko_rag/retriever.build_context"]
```

- Отслеживаемые расширения: `.txt .py .js .sql .pdf .docx .xlsx` (`src/run_system.py::WATCHED_EXTENSIONS`).
- Резервные копии — `backups/` в каталоге данных, не больше `MAX_BACKUPS_PER_FILE` (по умолчанию 50) на файл.
- Очередь карантина — SQLite через `src/staging_repository.py` (`StagingRepository.setup_database`).
- При старте наблюдатель ставит в очередь файлы, уже лежащие в `data/knowledge/` (`_schedule_existing`).

## 6. Выход в интернет

`src/net_gateway.py` — единственный шлюз GET-запросов: открыт только при `OKO_NET_OPEN=1` и отсутствии файла
`<data>/net/KILL`, только `https`, хост и путь — из `config/net_allowlist.json`. Вызывается из `tools/net_fetch.py`.
Облачные модули (SmartThings, Garmin, Roborock, Midea) и Telegram ходят в сеть мимо шлюза; полный список —
`docs/SECURITY_AND_DATA.md`, раздел 1.

## 7. CI и карта контроля

```mermaid
flowchart LR
    PW["pytest-windows"] --> CM["control-map"]
    PL["pytest-linux"] --> CM
    CM --> V["tools/verify_control_map.py: JUnit обеих платформ, --check-md docs/CONTROL_MAP.md"]
```

- Каждый джоб `pytest-*` (checkout `fetch-depth: 0`): сторож ослабления тестов (`tools/weakening_guard.py --base auto
  --collect`, база — опубликованный коммит `merge-base HEAD origin/oko-live`) кодом снимка и кодом базы, smoke сторожа
  и реализации, `pytest src`,
  тесты вне `src/` (`test_data_hygiene.py`, `tools/test_calibrate_sigma.py`, `tools/test_check_sigma_2e.py`),
  сверка xfail и пропусков со списками `.github/known_*.txt`, карта контроля по отчётам своей платформы.
- Job `control-map` (`needs: [pytest-windows, pytest-linux]`, `if: always()`) скачивает артефакты
  `pytest-reports-windows` и `pytest-reports-linux`, запускает верификатор по четырём отчётам JUnit и сверяет
  `docs/CONTROL_MAP.md` со свежей копией; код выхода верификатора становится кодом шага. Итог —
  аннотация `both_platforms=yes|no EXIT=<n>`, отчёты — артефакт `control-map` (7 дней).
- Источник карты — `docs/control_map.csv` (+ `docs/control_map_plain.csv`); `docs/CONTROL_MAP.md` генерируется
  верификатором и руками не правится. Тесты верификатора на настоящей карте используют фикстуру
  `src/control_map_junit/{windows,linux}.xml` (`src/test_verify_control_map.py`).

## 8. Журналы и хранилища: кто пишет, кто читает

Все пути строятся от `config.BASE_DIR` (`AI_BASE_DIR`, по умолчанию `./data`, `src/config.py:129`) или от корня
репозитория (`data/…`, `logs/…`); у журналов с переменной окружения путь можно переопределить. Ниже — только то, что
видно в коде; чего в коде нет, помечено «нет».

```mermaid
flowchart LR
    BOT["bot.py"] --> EV["events.jsonl"]
    BOT --> PR["proof_registry.jsonl"]
    BOT --> RT["ratings.jsonl"]
    BOT --> ST["sandbox_talk/sessions.jsonl"]
    BOT --> LE["state/layer_events.db"]
    BOT --> MEM["memory/memory.db, g6.db"]
    TVH["tv_bot_handler.py"] --> SH["logs/sigma_shadow.jsonl(.1)"]
    SG["sigma_gate.py"] --> SS["sigma_state.json"]
    GW["net_gateway.py"] --> NJ["net/journal.jsonl"]
    SD["sleep_digest.py"] --> OPS["ops.db"]
    BF["block_finish.py"] --> QS["state/quarantine_state.db"]
    LD["tools/layer_digest.py"] --> QS
    CT["tools/consent.py"] --> CS["state/consent.db"]
    EV --> BOT
    PR --> CAP["capabilities.py"]
    SH --> TOOLS["tools/sigma_*.py, check_sigma_2e.py"]
    OPS --> HUD["hud_state.py"]
    LE --> LD
```

| Журнал / БД | Формат | Кто пишет | Кто читает | Откуда путь |
|---|---|---|---|---|
| `events.jsonl` | JSONL, append | `EventLog.record` (`src/event_log.py:111`, запись `:124`); вызов из `bot.py:894` | `EventLog.recent` / `facts_block` (`event_log.py:131`, `:191`); `bot.py:900`, `:908`, `:1026` | `OKO_EVENT_LOG` или `data/events.jsonl` (`event_log.py:35-36`) |
| `proof_registry.jsonl` | JSONL, append-only | `ProofRegistry.record` (`proof_registry.py:142`, запись `:168`); `bot.py:921` | `ProofRegistry.latest` (`:135`) → `capabilities.build_catalog` (`capabilities.py:184`), `bot.py:1015` | `OKO_PROOF_REGISTRY` или `data/proof_registry.jsonl` (`:40-41`) |
| `ratings.jsonl` | JSONL, append | `RatingLog.record` (`rating_log.py:62`, запись `:73`); `bot.py:1226` | `RatingLog.all` (`:78`); вызовов вне тестов в коде нет (пробел) | `config.BASE_DIR / "ratings.jsonl"` (`bot.py:1226`) |
| `sandbox_talk/sessions.jsonl` | JSONL, байтовая запись с чтением назад | `sandbox_talk._journal` (`sandbox_talk.py:2684`); путь передаёт `bot.py:1433` | читателя в коде нет (пробел) | константа `TALK_JOURNAL` (`bot.py:148`) |
| `logs/sigma_shadow.jsonl` (+ `.1`) | JSONL, ротация в `.1` | `shadow_write` → `_shadow_append` (`tv_bot_handler.py:738`, `:725`) | `tools/sigma_shadow_stats.py`, `tools/sigma_patterns.py`, `tools/check_sigma_2e.py` (только чтение); `sigma_gate.journal_max_seq` (`sigma_gate.py:126`, `:503`) | `OKO_SIGMA_SHADOW_PATH` или `SHADOW_DEFAULT_PATH` (`tv_bot_handler.py:573`, `:651`) |
| `sigma_state.json` | JSON, атомарная замена | `Gate` (`sigma_gate.py:475-480`) | `Gate._load_state` (`:355`) | рядом с журналом, имя `STATE_NAME` (`:70`, `:824-833`) |
| `sigma_latch.jsonl` | JSONL, append, цепочка хэшей | `Gate` (`sigma_gate.py`, `LATCH_NAME` `:105`; открытие `ab` в блоке защёлки) | `Gate` при старте: отсутствие защёлки при наличии состояния или журнала → останов `SIGMA_LATCH_MISSING` | рядом с `sigma_state.json` (`state_path.with_name(LATCH_NAME)`) |
| `consent_pending/` (`consent_sig_pending_<блок>.txt`) | текст, append | `consent_sig.pending_path` (`consent_sig.py`), вызов из `consent_bot.telegram_command` (`consent_bot.py:30`) | `consent_handler` (`consent_handler.py`) | `config.BASE_DIR / "consent_pending"` (`bot.py:2015`) |
| `net/journal.jsonl`, `net/rate.json` | JSONL / JSON | `Gateway._journal`, `_rate_take` (`net_gateway.py:89-94`, `:116`) | читателя в коде нет (пробел); `rate.json` — `Gateway._rate_state` (`:96`) | `<data>/net` (`default_data_dir`, `net_gateway.py:53`) |
| `state/consent.db` | SQLite, цепочка хэшей | `consent.add` / `add_many` (`consent.py:171`, `:136`); CLI `tools/consent.py`; из бота — `consent_handler.py:37`, `consent_bot.py:62` | `list_entries`, `verify`, `require` (`consent.py:183`, `:208`, `:234`); `tools/consent.py`, `tools/consent_lines.py` | `OKO_CONSENT_DB` или `data/state/consent.db` (`consent.py:54-58`) |
| `state/layer_events.db` | SQLite | `layer_events.record` (`layer_events.py:171`, запись `:155`); вызовы по `bot.py` (L2, L3, L6 …) | `digest` (`:297`), `tools/layer_digest.py` (`:66`); итог → таблица в `quarantine_state.db` (`store_digest`, `:322`) | `default_db` (`layer_events.py:81`, `:85`) |
| `state/quarantine_state.db` | SQLite | `quarantine_state.snapshot`, `record_run` (`:313`, `:477`); `block_finish.py:129`; CLI `tools/quarantine_state_cli.py` | `weekly`, `zoom`, `ghost` (`:847`, `:917`, `:669`) | `default_db` (`quarantine_state.py:129-133`) |
| `ops.db` | SQLite | `OpsDB.commit_digest` (`ops_db.py:121`) из `sleep_digest.run_once` (`sleep_digest.py:561`) | `OpsDB.last_digest` (`:145`); `hud_state.read_sleep` (`hud_state.py:225`, только чтение) | `config.OPS_DB_PATH` (`config.py:292`) |
| `memory/memory.db`, `memory/g6.db` | SQLite | `MemoryCore.record` / `record_exchange` (`memory_core.py:144`, `:153`); `bind_layer.py:351` (g6) | `MemoryCore` (контекст диалога), `bind_layer` | `config.MEMORY_DB_PATH` (`config.py:254`) |
| `knowledge_base.db`, `registry_state.json` | SQLite / JSON | `knowledge_indexer.py`, `registry.py` | они же, `forget_document.py:84` | `config.DB_PATH`, `config.REGISTRY_FILEPATH` (`config.py:129-130`) |
| Лог бота (stderr службы) | текст | стандартный `logging` в stderr (`logger.py`); файл создаёт обёртка службы (`setup_service.ps1:24-25`) | `hud_state.LogWatcher` (`hud_state.py:106`), `sleep_digest`, `process_watchdog.py:119-127` | `config.OKO_LOG_FILE` (из `OKO_LOG_FILE`, `config.py:295-296`); `tools/oko_selfcheck.py:20` берёт `logs/…` от корня репозитория |
| `amb_music.log` | текст | дочерний процесс моста (`amb_music.py:904`, `:1101`) | читателя в коде нет (пробел) | рядом с `amb_music.json` в `BASE_DIR` (`amb_music.py:248-251`) |

Режим сбора (`OKO_COLLECTOR=1`, `config.py:258-291`): `memory.db`, `g6.db` и `events.jsonl` копируются во временную папку,
бот пишет только туда, при остановке папка удаляется; путь теневого журнала Σ режим сбора не перенаправляет
(`tv_bot_handler.shadow_path`, `:651-661`).

## 9. Голос Despina (офлайн-конвейер)

Голос готовится вручную вне бота; в самом боте клипы не проигрываются: потребителя `data/voice/despina/` среди модулей
запуска (`bot.py`, `audio*.py`, `robo_say.py`) в коде нет — это пробел, не утверждение. Звук от Despina создаётся
в Google AI Studio оператором (`voice_kit.HOWTO`, `voice_kit.py:418`).

```mermaid
flowchart LR
    V4["VOICE_phrases_v4.jsonl (вне репозитория)"] --> VP["tools/voice_prep.py"]
    SRC["src/tv_commands.py, tv_nav.py, menu_syntax.py (чтение AST)"] --> VK["src/voice_kit.py"]
    VK --> VP
    VP --> MAN["data/voice/despina/manifest.json, catalogs.json"]
    VP --> V5["data/voice/VOICE_phrases_v5.jsonl"]
    VP --> BT["пачки batch_NN.txt, 00_STYLE_PROMPT.txt, 00_HOWTO.txt"]
    BT --> AI["ручная генерация, голос Despina"]
    AI --> WAV["batch_NN.wav"]
    WAV --> VC["tools/voice_cut.py → src/voice_clips.py + voice_dsp.py"]
    MAN --> VC
    VC --> CLIPS["клипы WAV PCM 16 бит, 24 кГц, моно"]
    CLIPS --> CHK["tools/voice_check.py → voice_clips.check_set"]
    MAN --> CHK
```

- `tools/voice_prep.py` читает утверждённый файл v4 (счётчики сверяются с `voice_kit.EXPECTED_V4`, расхождение — выход 2),
  строит v5, словарь `{summary}`, каталог `{cmd}` и `manifest.json` (`voice_kit.build_manifest`, `voice_kit.py:340`:
  `"voice": "Despina"`, формат WAV PCM 16 бит, 24 000 Гц, моно). Каждый файл после записи читается обратно
  (`write_back`, `voice_prep.py:24`). Пути `--v4`, `--data`, `--batches` задаются аргументами, в коде не зашиты;
  значение `--incoming` по умолчанию — текстовая подсказка `<data>/voice/despina/_incoming` (`voice_prep.py:42`), а не путь.
- Каталог `{cmd}` читает имена команд из кода маршрутов через AST (`voice_kit.cmd_catalog`, `:263`); команда без
  формулировки → `ValueError`.
- `tools/voice_cut.py --manifest <…> --incoming <…> --out <…>` режет пачки по паузам (`voice_clips.cut_batch`, `:37`),
  нормализует громкость (−18 LUFS, пик −1,5 dBTP; `voice_dsp`), пишет журнал пачки `_cut_batch_NN.json`
  (`voice_clips.py:67`). `tools/voice_check.py --manifest <…> --clips <…>` проверяет комплект: нет / лишние / формат /
  длительность / клиппинг / пик.
- Тесты: `src/test_voice_kit.py`, `src/test_voice_clips.py`. Модуль `src/shell_voice.py` к Despina не относится: он
  принимает голос оператора (распознавание), файлы — во временной папке `oko_voice`.

## 10. Что остаётся локальным, а что входит в релиз

- `.gitignore` исключает: `.env` и `*.env`, `data/` (включая `data/voice/`, `data/state/`, `data/net/`), `logs/`,
  `memory/` (кроме `src/oko/memory/`), `knowledge_base.db*`, `registry_state.json`, `staging/`, `snapshots/`, `*.jsonl`,
  `sigma_state.json`, `oko_rag/chroma_db/`, `*.bak`, `*.bak_*`, `*.before_*`, `*.patch`, `.env.*` (кроме `.env.example`).
- В индексе git ветки `oko-live` нет файлов `*.db`, `*.jsonl`, `*.wav`, `*.log`, `*.bak`; в релизный контур входят код
  (`src/`, `oko_rag/`, `tools/`), конфигурация без секретов (`config/*.json`, `.env.example`), `docs/`, `deploy/`,
  скрипты `*.ps1`, `.github/`, `security_tools/manifest.sha256`.
- Копия кода для песочницы не берёт данные: `sandbox_environment.EXCLUDED_NAMES`, `EXCLUDED_FILE_PATTERNS` (базы, логи),
  `SECRET_FILE_PATTERNS` (`sandbox_environment.py:49-58`). Запись через `guard_path` (`path_guard.py`) ограничена
  разрешённым корнем и чёрным списком системных каталогов (`path_guard.py:33-37`).
- Зашитые в коде абсолютные пути Windows: системные каталоги в чёрном списке `path_guard.py:33-37`; шрифты
  `office_render.py:27-28`, `ipp_print_test.py:90`; служебный профиль `forget_document.py:27`; пример в комментарии
  `oko_rag/rag_config.py:54`. Каталоги локальных данных вне репозитория строятся от переменной `LOCALAPPDATA` либо
  домашней папки (например `midea_heater.py:30`, `robo_local_status.py:23`, `doc_print.py:32`). Unit-файлы `deploy/*.service`
  содержат `/opt/oko/...` как шаблон развёртывания под Linux.
