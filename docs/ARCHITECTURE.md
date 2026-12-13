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
| Пульт выпуска (КПП) | `src/kpp_bot.py`, `src/kpp.py` | карточка с кнопкой → запуск шага блока → квитанция (раздел 9) | внутри процесса бота (`src/bot.py`, `kpp_bot.install`) |
| Отчёт за сутки | `src/daily_report.py` | кнопка и ежедневная отправка в 21:00 по зоне Оператора | внутри процесса бота (`bot.install_daily_report`, `daily_check_job`) |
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
- Пути ответа мимо судьи (полный список): (1) текст, целиком равный одному
  известному маркеру (`is_service_marker`). Режим ТОЛК (`/talk`): ответ МОДЕЛИ проходит `role_guard`
  (`stamp_cut`, `health_cut`) и судью «только блокировка» (`bot._talk_judge` → `_judge_block_only`, `where=talk`); не
  PASS или сбой судьи — ответ не выдаётся; запись корпуса — до модели и судьи; ответы кода ТОЛК (парсер) — без модели. Повтор `CJK_GUARD` (новая генерация) с B33 идёт через судью (`_judge_block_only`, `where=cjk_retry`):
  судья не дал PASS — уходит исходный проверенный текст без иероглифов (`cjk_strip`).

## 4. Контур A — команды устройствам

```mermaid
flowchart LR
    R["router: TV"] --> H["tv_bot_handler._execute"]
    H --> M{"модуль sigma_gate загружен?"}
    M -->|нет, OKO_SIGMA_LIVE=1| HALT0["HALT: команда не отправляется"]
    M -->|да или теневой режим| F{"OKO_SIGMA_SHADOW=1 или OKO_SIGMA_LIVE=1?"}
    F -->|нет| EX["_execute_core: отправка ТВ"]
    F -->|да| G["sigma_gate.Gate.before: abstraction_layer.decide"]
    G -->|OKO_SIGMA_LIVE != 1| J["вердикт в журнал, команда прежним путём"] --> EX
    G -->|LIVE=1, не EXECUTE| STOP["команда не отправляется"]
    G -->|LIVE=1, EXECUTE + пропуск| C["sigma_live.carry: пропуск едет с командой"]
    C --> EX
    EX --> W["tv_control.TVClient._request: sigma_live.check_write"]
    W -->|пропуск на ровно эту запись| SEND["запись в ТВ"]
    W -->|иначе| BR["BypassRefused, 0 байт"]
    EX --> A["Gate.after: журнал logs/sigma_shadow.jsonl"]
```

- Ядро решений — `src/abstraction_layer.py` (`decide`, `guarded_decide`, `DissonanceIntegrator`); шлюз —
  `src/sigma_gate.py` (`Gate.before`, `Gate.after`, `Gate.probe`, `live_enabled`).
- Без `OKO_SIGMA_SHADOW=1` и без `OKO_SIGMA_LIVE=1` шлюз не вызывается вовсе (`src/tv_bot_handler.py::_execute`).
- Боевой режим (`OKO_SIGMA_LIVE=1`): шлюз выдаёт пропуск на ровно одну команду — хэш команды, перечень записей, бюджет
  повторов, срок `PASS_TTL_S = 5.0`, подпись HMAC процесса (`sigma_gate.py::_pass_book`, `TVPass`); клиент ТВ перед
  КАЖДЫМ запросом, кроме чтений из списка `sigma_live.READS`, вызывает `sigma_live.check_write` и отказывает при
  отсутствии, подделке, повторе, просрочке пропуска или записи другого вида (`src/tv_control.py`, `sigma_live.py`).
- Единая точка записи: клиент ТВ для путей мимо шлюза создаётся только через `sigma_live.tv_client` (обёртка `Guarded`
  проверяет флаг перед каждым вызовом); модули с сырой записью в ТВ начинают `main()` с `sigma_live.refusal`
  (перечень — докстринг `src/sigma_live.py`; сторож по AST — `src/test_b33v2_sigma_single_point.py`).
- Нет модуля `sigma_gate` при `OKO_SIGMA_LIVE=1`: команда ТВ не уходит (HALT), на старте бота — код `SIGMA_MODULE_MISSING`
  (`tv_bot_handler.py::_execute`, `sigma_module_missing_live`, `bot.py`); в теневом режиме без модуля путь прежний.
- Защёлка тревоги A_t: файл `sigma_latch.jsonl` рядом с `sigma_state.json`, каждая строка несёт `prev` и свой хэш
  (`sigma_gate.py::_latch_append`, `_latch_hash`). При старте (`Gate._load_latch`): нет файла при наличии состояния или
  журнала — останов `SIGMA_LATCH_MISSING`; разрыв цепочки — `SIGMA_LATCH_CORRUPT`; последняя тревога расходится с
  состоянием — `SIGMA_LATCH_MISMATCH`; защёлка короче записанной в состоянии — `SIGMA_LATCH_TRUNCATED`; нет состояния
  при наличии журнала — `SIGMA_STATE_MISSING`. Защёлка пишется раньше состояния (`Gate.save`). Чистый старт — только
  новая установка (нет состояния, журнала и защёлки).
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

## 8. Согласия: ответ Оператора → печать → проверка в CI

```mermaid
flowchart LR
    Q["questions_‹блок›.txt (consent_pending)"] --> CB["/consent: src/consent_bot.py"]
    CB -->|ответ 1/0 в Telegram| CH["src/consent_handler.py: запись журнала + печать Ed25519"]
    CH --> CDB["consent.db (src/consent.py)"]
    CH --> PEND["consent_sig_pending_‹блок›.txt"]
    PEND -->|переносит скрипт блока| REPO[".github/consent_sig.txt + consent_used.txt"]
    REPO --> CI["tools/weakening_guard.py: src/consent_sig.py::check_delta"]
    PUB[".github/consent_pub.txt"] --> CI
    FP["переменная репозитория CONSENT_KEY_FP"] -->|--key-anchor| CI
```

- Подписывает только живой обработчик в момент ответа Оператора в Telegram (`consent_handler.py::answer_live`,
  `answer_live_batch`); ключ подтверждается отдельным ответом по отпечатку (`consent_bot.py`, `/consent key`), без
  подтверждения ответ `1` ничего не подписывает.
- Печать — `<ключ> | <блок> | <issued_at> | <версия 32 hex> | <подпись>`; подписанное сообщение — `oko-consent-v2|…`
  (`consent_sig.py::payload`). Проверка в CI (`check_delta`): строка новая относительно базы, подпись верна ключом БАЗЫ,
  версия файла совпадает, в дельте один блок, блок не использован в базе, `issued_at` не старше `TTL_DAYS = 7` по часам
  проверяющего и не в будущем, `entry_sha16` не использован и записан в `.github/consent_used.txt`.
- Пакеты: обычные строки блока — `/consent all`, строки красной зоны (`consent_bot.py::RED_KINDS`, `RED_PATHS`,
  `.github/`) — `/consent red`; код пакета — sha16 списка строк, любое изменение набора обнуляет подпись; печати пакета
  пишутся одной записью.
- Якорь: отпечаток ключа (sha256 его 32 байт) базы и снимка сверяется с `CONSENT_KEY_FP` шагом сторожа с кодом снимка
  (`consent_sig.py::anchor_problems`, `.github/workflows/pytest.yml`, шаг `test weakening guard (published base)`);
  шаг с кодом опубликованной базы флаг не передаёт (`tools/weakening_guard.py`, вывод `CONSENT_KEY_ANCHOR not_requested`).

## 9. Пульт выпуска (КПП): карточка → запуск → квитанция

```mermaid
flowchart TD
    REQ["REQUEST_‹ЗАДАЧА›_‹ДЕЙСТВИЕ›.json или «KPP ДЕЙСТВИЕ блок»"] --> SCAN["kpp.Kpp.scan / console: хэш пакета, условие действия"]
    SCAN --> CARD["карточка с nonce (kpp.db), 60 минут"]
    CARD -->|нажатие хозяина, личный чат| PRESS["Kpp.press: nonce, блокировка запуска, перепроверка"]
    PRESS -->|PROMOTE| WORD["слово, 5 минут, 3 ошибки — молчание"]
    WORD --> LAUNCH
    PRESS --> LAUNCH["Kpp.launch: PackageHold, перепроверка хэшей и data_sha16"]
    LAUNCH --> COPY["make_run_copy: защищённая копия, out/"]
    COPY --> RUN["cmd.exe /d /c скрипт, окружение без секретов"]
    RUN --> AFTER["after_step: папка блока, копия, лоток → _kpp_out"]
    AFTER --> RCPT["квитанция: receipts.build, журнал journal_b35.jsonl"]
```

- Действия — закрытый список `kpp.ACTIONS`; путь скрипта строится в коде из действия и имени блока (`script_path`,
  `SCRIPT_NAMES`); имя блока — `BLOCK_RE`. Нет `kpp.db` или неверная схема (`SCHEMA = "kpp-v3"`) — `KppUnavailable`, кнопки закрыты.
- Нажатие: владелец и личный чат (`Kpp.press`), nonce известен, выдан ЭТИМ процессом бота, не использован, не просрочен;
  блокировка запуска и отметка nonce — в одной транзакции (`_take`); `PROMOTE` — только после слова (`word_attempt`).
- Запуск (`Kpp.launch`): файлы пакета и запроса удерживаются закрытыми для записи (`PackageHold`); под удержанием
  заново проверяются хэш пакета, запрос, условие действия и `data_sha16`; шаг не запускается при повышенных правах бота
  и при шаге, который сам просит повышения (`is_elevated`, `needs_uac`).
- Рабочая копия: `<папка kpp.db>/kpp_run`, закрывается для других учётных записей до копирования (`protect_dir`);
  копируются только перечисленные байты (хэш копии сверяется, файлы только для чтения) и файлы данных; пустой `out/`.
- После шага (`after_step`): проверка папки блока, перенос лотка в `<корень КПП>/_kpp_out/<блок>/<действие>_<время>_<8 знаков nonce>`,
  проверка копии; при чистом итоге новые и изменённые файлы данных возвращаются в папку блока. ЗЕЛЁНЫЙ итог — код выхода 0
  и последняя строка `SIGNAL: 1` (`launch`); таймаут шага — `LAUNCH_TIMEOUT_S` (3 часа).
- Квитанция — белый список полей и закрытый список кодов (`receipts.py::KPP_CODES`, `FIELDS`); журнал — цепочка
  `prev → sha16`, строка без инициатора, проверяющей модели и подтверждения человека не пишется (`receipts.py::append_journal`,
  `signers_ok`).

## 10. Журналы и хранилища: кто пишет, кто читает

Пути строятся от `config.BASE_DIR` (`AI_BASE_DIR`, по умолчанию `./data`, `src/config.py:116`) или от корня репозитория
(`logs/…`); у журналов с переменной окружения путь можно переопределить. Ниже — только то, что видно в коде; чего в коде
нет, помечено «нет».

| Журнал / БД | Формат | Кто пишет | Кто читает | Откуда путь |
|---|---|---|---|---|
| `events.jsonl` | JSONL, дописывание | `EventLog.record` (`src/event_log.py:112`, запись `:125`), обёртка `bot.py:936` | `EventLog.recent` (`event_log.py:132`, `:175`), `facts_block` (`:208`); `bot.py:942`, `:950`, `:1100` | `OKO_EVENT_LOG` или `data/events.jsonl` (`event_log.py:35-36`) |
| `proof_registry.jsonl` | JSONL, дописывание | `ProofRegistry.record` (`src/proof_registry.py:142`, запись `:168`); вызов `bot.py:963` | `ProofRegistry.latest` (`:135`) → `capabilities.build_catalog` (`capabilities.py:178`), `bot.py:964`, `:1089` | `OKO_PROOF_REGISTRY` или `data/proof_registry.jsonl` (`proof_registry.py:40`, `:47`) |
| `ratings.jsonl` | JSONL, дописывание | `RatingLog.record` (`src/rating_log.py:62`); `bot.py:1300-1301` | `RatingLog.all` (`rating_log.py:78`); вызовов вне тестов в коде нет (пробел) | `config.BASE_DIR / "ratings.jsonl"` (`bot.py:1300`) |
| `sandbox_talk/sessions.jsonl` | JSONL | `sandbox_talk.corpus_in` (`src/sandbox_talk.py:365`), `_journal` (`:2861`) | `sandbox_talk.read_journal_rows` (`:2128`, вызов `:3025`) | `TALK_JOURNAL` (`bot.py:156`) |
| `logs/sigma_shadow.jsonl` (+ `.1`) | JSONL, ротация в `.1` | `shadow_write` (`src/tv_bot_handler.py:738`) → `_shadow_append` (`:725`) | `tools/sigma_shadow_stats.py`, `tools/sigma_patterns.py`, `tools/check_sigma_2e.py` (только чтение); `sigma_gate.journal_max_seq` (`sigma_gate.py:126`, вызовы `:338`, `:416`, `:503`) | `OKO_SIGMA_SHADOW_PATH` или `SHADOW_DEFAULT_PATH` (`tv_bot_handler.py:570`, `:573`, `:651`) |
| `sigma_state.json` | JSON, замена файла | `Gate.save` (`sigma_gate.py:462`, `os.replace` `:480`) | `Gate._load_state` (`:355`) | рядом с журналом, имя `STATE_NAME` (`:70`), `get_gate` (`:827`) |
| `sigma_latch.jsonl` | JSONL, цепочка хэшей | `Gate._latch_append` (`sigma_gate.py:451`); первая строка существующей установки — `tools/sigma_latch_genesis.py` | `Gate._load_latch` (`sigma_gate.py:397`) при старте | `LATCH_NAME` (`:105`), рядом с `sigma_state.json` (`:331`) |
| `consent_pending/consent_sig_pending_<блок>.txt` | текст, дописывание | `consent_handler._append_seals` (`src/consent_handler.py:47`) | `consent_bot.sealed_keys` (`src/consent_bot.py:61`) | `config.BASE_DIR / "consent_pending"` (`bot.py:2206`) |
| `consent_pending/questions_<блок>.txt` | текст | в `src/` писателя нет; файл приносит первый проход скрипта блока (`consent_bot.py`, докстринг) | `consent_handler.read_questions` (`consent_handler.py:105`) | `bot.py:2206` |
| `state/consent.db` | SQLite, цепочка хэшей | `consent.add` (`src/consent.py:171`), `add_many` (`:136`); `consent_handler.py:36`, `consent_bot.py:181`; CLI `tools/consent.py` | `list_entries` (`consent.py:183`), `verify` (`:208`), `require` (`:234`); `tools/consent.py`, `tools/consent_lines.py` | `OKO_CONSENT_DB` или `data/state/consent.db` (`consent.py:54-58`) |
| `state/journal_b35.jsonl` | JSONL, цепочка хэшей | `receipts.append_journal` (`src/receipts.py:322`); вызовы `kpp.py:895`, `daily_report.py:394`, `beacon.py:173` | `receipts.known_rids` (`:366`) → `bot.py:527`; `verify_journal` (`:339`) | `OKO_JOURNAL_B35` или `data/state/journal_b35.jsonl` (`receipts.py:269`); рядом с `consent.db` (`journal_for`, `:276`) |
| `state/kpp.db` | SQLite | `kpp.init_db` (`src/kpp.py:1411`, вызывает `tools/kpp_admin.py`), далее `Kpp` (nonce, запуски, блокировка, слово) | `Kpp` (`kpp.py:814`) | `OKO_KPP_DB` или `data/state/kpp.db` (`kpp.py:129-134`) |
| `daily_report_state.json` | JSON, замена файла | `daily_report._atomic_write` (`src/daily_report.py:424`), `Marker` (`:443`) | `daily_report._load` (`:416`) | `state_path` (`daily_report.py:409`) |
| `beacon_jobs.json` | JSON, замена файла | `beacon.Jobs` (`src/beacon.py:102`), создаётся `bot.py:3514` | `beacon.beacon_now` (`beacon.py:75`) → `oko_shell.TrayBeacon` | `beacon.jobs_path` (`beacon.py:38`) |
| `net/journal.jsonl`, `net/rate.json` | JSONL / JSON | `Gateway._journal`, `_rate_take` (`src/net_gateway.py:89`, `:103`) | у журнала читателя в коде нет (пробел); `rate.json` — `Gateway._rate_state` (`:96`) | `<data>/net` (`default_data_dir`, `net_gateway.py:53`) |
| `state/layer_events.db` | SQLite | `layer_events.record` (`src/layer_events.py:171`); вызовы по `bot.py` | `layer_events.digest` (`:297`), `tools/layer_digest.py`; итог — `store_digest` (`:322`) в `quarantine_state.db` | `default_db` (`layer_events.py:81`) |
| `state/quarantine_state.db` | SQLite | `quarantine_state.snapshot` (`:313`), `record_run` (`:477`); `block_finish.py`; `tools/quarantine_state_cli.py` | `weekly` (`:847`), `zoom` (`:917`), `ghost` (`:669`) | `default_db` (`quarantine_state.py:129`) |
| `ops.db` | SQLite | `OpsDB.commit_digest` (`src/ops_db.py:121`) из `sleep_digest.run_once` (`sleep_digest.py:561`); `daily_report.record_gpu` (`daily_report.py:205`, вызов `bot.py:3496`) | `OpsDB.last_digest` (`ops_db.py:145`), `hud_state.read_sleep` (`hud_state.py:225`), `daily_report.gpu_peak` (`daily_report.py:225`) | `config.OPS_DB_PATH` (`config.py:292`) |
| `memory/memory.db`, `memory/g6.db` | SQLite | `MemoryCore.record` (`src/memory_core.py:144`), `record_exchange` (`:153`); `g6.db` — `bind_layer.py:349-353` | `MemoryCore` (контекст диалога), `bind_layer` | `config.MEMORY_DB_PATH` (`config.py:254`) |
| `knowledge_base.db`, `registry_state.json` | SQLite / JSON | `knowledge_indexer.py`, `registry.py`; удаление — `forget_document.py:84` | они же | `config.DB_PATH`, `config.REGISTRY_FILEPATH` (`config.py:129-130`) |
| Лог бота | текст | стандартный `logging` (`logger.py`) | `hud_state.LogWatcher` (`hud_state.py:106`), `daily_report.log_stats` (`daily_report.py:129`), `process_watchdog.py:111`, `sleep_digest.py` | `config.OKO_LOG_FILE` (`config.py:295-296`) |
| `amb_music.log` | текст | процесс моста (`src/amb_music.py:905`, `:1120`) | читателя в коде нет (пробел) | рядом с управляющим файлом моста (`amb_music.py:905`) |

Режим сбора (`OKO_COLLECTOR=1`, `config.py`): `memory.db`, `g6.db` и `events.jsonl` копируются во временную папку, бот
пишет только туда (`config.py:273`, `:286`); путь теневого журнала Σ режим сбора не перенаправляет
(`tv_bot_handler.py:566`, `:651`).

## 11. Голос Despina (офлайн-конвейер)

Голос готовится вручную вне бота; клипы в самом боте не проигрываются: потребителя клипов среди модулей запуска нет
(поиск `despina` в `src/` вне `voice_kit.py`, `voice_clips.py` и тестов пуст) — это пробел, не утверждение.

```mermaid
flowchart LR
    V4["VOICE_phrases_v4.jsonl (вне репозитория)"] --> VP["tools/voice_prep.py"]
    SRC["src/tv_commands.py, tv_nav.py, menu_syntax.py (чтение AST)"] --> VK["src/voice_kit.py"]
    VK --> VP
    VP --> MAN["data/voice/despina/manifest.json, catalogs.json"]
    VP --> V5["data/voice/VOICE_phrases_v5.jsonl"]
    VP --> BT["пачки batch_NN.txt, 00_STYLE_PROMPT.txt, 00_HOWTO.txt"]
    BT --> AI["ручная генерация голосом Despina"]
    AI --> WAV["batch_NN.wav"]
    WAV --> VC["tools/voice_cut.py → src/voice_clips.py + voice_dsp.py"]
    MAN --> VC
    VC --> CLIPS["клипы WAV PCM 16 бит, 24 кГц, моно"]
    CLIPS --> CHK["tools/voice_check.py → voice_clips.check_set"]
    MAN --> CHK
```

- `tools/voice_prep.py` читает файл v4; счётчики сверяются с `voice_kit.EXPECTED_V4` (`voice_kit.py:25`), расхождение —
  выход 2 (`voice_prep.py:47-50`). Строит v5, словарь, каталог команд и `manifest.json` (`voice_kit.build_manifest`,
  `voice_kit.py:340`: голос `Despina`, WAV PCM 16 бит, 24 000 Гц, моно, `:369-370`). Каждый файл читается обратно
  (`write_back`, `voice_prep.py:24`). Пути `--v4`, `--data`, `--batches` — аргументы; `--incoming` по умолчанию — подсказка
  в тексте инструкции, а не путь (`voice_prep.py:39-42`). Инструкция по ручной генерации — `voice_kit.HOWTO` (`voice_kit.py:418`).
- Каталог `{cmd}` берёт имена команд из кода маршрутов через AST (`voice_kit.cmd_catalog`, `voice_kit.py:263`).
- `tools/voice_cut.py` режет пачки по паузам (`voice_clips.cut_batch`, `voice_clips.py:37`), нормализует (−18 LUFS и потолок
  пика −1,5 dBTP: `voice_dsp.py:29`, `:31`), пишет журнал пачки `_cut_batch_NN.json` (`voice_clips.py:67`); паузы короче
  0,25 с — клипы не пишутся. `tools/voice_check.py` проверяет комплект (`voice_clips.check_set`, `voice_clips.py:72`): нет,
  лишние, формат, длительность, клиппинг, пик.
- Тесты: `src/test_voice_kit.py`, `src/test_voice_clips.py`. `src/shell_voice.py` к Despina не относится: он принимает
  голос Оператора для распознавания (`shell_voice.py:12`).

## 12. Что остаётся локальным, а что входит в релиз

- `.gitignore` исключает `.env`, `*.env`, `data/`, `logs/`, `memory/` (кроме `src/oko/memory/`), `knowledge_base.db*`,
  `registry_state.json`, `staging/`, `snapshots/`, `*.jsonl`, `sigma_state.json`, `oko_rag/chroma_db/`, `*.bak`, `*.bak_*`,
  `*.before_*`, `*.patch`, `.env.*` (кроме `.env.example`), `exchange/`.
- В индексе git на `4fc448a` нет файлов `*.db`, `*.jsonl`, `*.wav`, `*.log`, `*.bak`; в релиз входят код (`src/`, `oko_rag/`,
  `tools/`), конфигурация без секретов (`config/*.json`, `.env.example`), `docs/`, `deploy/`, скрипты `*.ps1`, `.github/`,
  `security_tools/manifest.sha256`.
- Копия кода для песочницы данные не берёт: `sandbox_environment.EXCLUDED_NAMES`, `EXCLUDED_FILE_PATTERNS`,
  `SECRET_FILE_PATTERNS` (`src/sandbox_environment.py:49-58`). Запись через `guard_path` ограничена разрешённым корнем и
  чёрным списком системных каталогов (`src/path_guard.py:32-37`).
