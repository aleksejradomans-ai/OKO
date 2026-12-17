# Архитектура «Око»

Инженерная карта: процессы, модули, потоки данных и границы контуров. Каждое утверждение опирается на файл или
символ в репозитории. Правила, которые обязан сохранять любой код, — `docs/INVARIANTS.md`; внешние контуры и
хранилища данных — `docs/SECURITY_AND_DATA.md`; правила безопасности и пробелы — `docs/SECURITY.md`.

Сверено с кодом на `81fa3e9` (B43). Ссылки даны как `файл::символ` (номера строк съезжают с каждым блоком). Пометка «по коду,
без теста» означает: утверждение подтверждено чтением кода, теста на этот случай в репозитории нет.

## 1. Процессы и точки входа

| процесс | точка входа | что делает | как запускается |
|---|---|---|---|
| Бот | `src/bot.py` | Telegram-бот: маршрутизация, вызов модели, память, кнопки карантина документов | фоновый процесс; способ установки в Windows — `setup_service.ps1`; Linux — юнит в `deploy/` |
| Наблюдатель | `src/run_system.py` | следит за `data/knowledge/`, ставит файлы в карантин (staging); раз в 15 с разбирает очередь уведомлений `<data>/notify_outbox` (раздел 13) | фоновый процесс; Linux — юнит в `deploy/` |
| Сторож здоровья | `src/process_watchdog.py` | heartbeat, доля строк ERROR/CRITICAL в логе, потолок памяти целевого процесса | Linux — юниты сторожей в `deploy/` |
| Игровой режим | `game_watcher.ps1` | пока идёт игра из `games.txt`, пишет `game_mode.flag` и выгружает модели из VRAM | способ запуска в репозитории не описан |
| Управление службами | `oko-ctl.ps1` | `start` / `stop` / `restart` / `status` / `logs` (порядок: Ollama, наблюдатель, бот) | вручную |
| Окно на ПК (Oko Shell) | `src/shell_channel.py` | TCP только на loopback-адресе (константа `HOST`, порт `OKO_SHELL_PORT`, по умолчанию 47321), ключ `OKO_SHELL_KEY`; пустой ключ — канал выключен | внутри процесса бота |
| Пульт выпуска (КПП) | `src/kpp_bot.py`, `src/kpp.py` | карточка с кнопкой → запуск шага блока → квитанция (раздел 9) | внутри процесса бота (`src/bot.py`, `kpp_bot.install`) |
| Отчёт за сутки | `src/daily_report.py` | кнопка и ежедневная отправка в 21:00 по зоне Оператора | внутри процесса бота (`bot.install_daily_report`, `daily_check_job`) |
| Служебные скрипты | `tools/*.py`, `tools/*.ps1` | ручные проверки, калибровка Σ, уведомления (`tools/notify.py`, `tools/notify_wait.py`), карта контроля (`tools/verify_control_map.py`, `tools/extract_map_junit.py`) | вручную или в CI |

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
- Без `OKO_SIGMA_SHADOW=1` и без `OKO_SIGMA_LIVE=1` шлюз не вызывается и теневой журнал не создаётся: команда идёт прежним
  путём (`src/tv_bot_handler.py::_execute`, `shadow_enabled`; по коду, без теста на «журнала нет»; тест, что поведение
  для пользователя не меняется: `src/test_b08d.py::test_b08d_P4_live0_behaviour_unchanged`). Вердикт пишется в журнал только при
  `OKO_SIGMA_SHADOW=1`. Локальная команда ТВ (`tv_nav.LOCAL_KIND`) шлюз не проходит ни в одном режиме (по коду, без теста).
- Флаг боевого режима читает одно правило — `sigma_live.live` (ровно `1` в окружении); `sigma_gate.live_enabled` делегирует ему,
  а если модуль `sigma_live` не импортируется — считает режим боевым (тесты: `src/test_b41_sigma_pass.py::test_b41_flag_one_rule`,
  `src/test_b42_smalls.py::test_b42_note16_liar_sigma_module_not_importable_means_live`). Файловый флаг `.env`
  (`sigma_live.file_flag`) перечитывается при каждом вызове, кэш — по `(путь, sha256 байтов)` (тест:
  `src/test_b41_sigma_pass.py::test_b41_c4_liar_same_size_same_mtime_rewrite_is_seen`).
- Боевой режим (`OKO_SIGMA_LIVE=1`): шлюз выдаёт пропуск на ровно одну команду — хэш команды, перечень записей, бюджет
  повторов, срок `PASS_TTL_S = 5.0`, подпись HMAC процесса (`sigma_gate.py::_pass_book`, `TVPass`); один пропуск — одна
  отправка (`PASS_RETRY = 1`): повтор той же записи — отказ `retry_needs_new_pass`, повтор после повторного поиска ТВ требует
  нового решения шлюза (тесты: `src/test_b41_sigma_pass.py::test_b41_r4_one_pass_is_one_send`,
  `src/test_b42_smalls.py::test_b42_note20_spent_pass_is_refused_under_its_own_name`).
- Проверка пропуска сидит в сессии клиента ТВ: `tv_control._GatedSession.request` вызывает `sigma_live.check_write` до любых
  байтов (чтения из `sigma_live.READS` проходят), поэтому владелец ссылки на сессию встречает тот же шлюз, что и
  `TVClient._request`; пара логин/пароль живёт только внутри этой сессии и добавляется к каждому запросу (тест: `src/test_b41_sigma_pass.py::test_b41_k3_liar_raw_session_request_meets_the_gate_at_live`).
  Тело запроса — только `json=`, URL обязан называть именно этот ТВ (https, его адрес и порт, путь под `/<версия API>/`);
  иначе `WireRefused` до отправки (тесты: `src/test_b42_k3a_wire.py::test_b42_k3a_liar_k1_second_body_or_channel_is_refused_before_any_bytes`,
  `…::test_b42_k3a_liar_k2_url_not_this_tv_is_refused`). Граница объявлена в докстринге `_GatedSession`: изоляция внутри
  процесса Python, а не отдельным процессом.
- Поиск ТВ по MAC (`TVClient`, параметр `home`, `tv_control._at_home`) идёт только в домашней сети; в чужой адрес ТВ не меняется
  (тест: `src/test_b41_sigma_pass.py::test_b41_ts8_liar_foreign_network_never_switches_the_tv_address`). «Домашней» сеть
  объявляет только Оператор (`net_context mark-home`); проверка ТВ `net_context.check_tv` сеть домашней не отмечает (тест:
  `src/test_b42_ts8a_home.py::test_b42_ts8a_liar_t2_full_poll_in_a_foreign_network_marks_nothing_home`).
- Единая точка записи: клиент ТВ для путей мимо шлюза создаётся только через `sigma_live.tv_client` (обёртка `Guarded`
  проверяет флаг перед каждым вызовом); модули с сырой записью в ТВ начинают `main()` с `sigma_live.refusal`
  (перечень — докстринг `src/sigma_live.py`; сторож по AST — `src/test_b33v2_sigma_single_point.py`).
- Пробы из командной строки `src/tv_probe.py` и `src/tv_snapshot.py` с B43 ходят в API ТВ только через `tv_control.ProbeSession`
  (та же сессия с проверкой шлюза) и до начала спрашивают `tv_control.cli_closed()`: боевой Σ (окружение или `.env`) или файл
  `<data>/net/KILL` — выход с кодом 3, ничего не отправлено; сбой самой проверки считается «закрыто». Запуск приложения по DIAL
  (POST на порт 8008) уходит, только пока `cli_closed()` пуст (тесты: `src/test_b43_tv_side_senders.py::test_b43_s7_liar_tv_probe_with_kill_writes_nothing`,
  `…::test_b43_s7_liar_dial_launch_while_closed_sends_nothing`).
- Лампы (`src/amb_music.py::LampOut`): каждая запись в лампу идёт через `LampOut._write`, который сначала спрашивает
  `amb_music.lamps_closed` (боевой Σ в окружении или `.env`, файл `<data>/net/KILL`, сбой проверки — запрет); у ламп пропуска
  шлюза нет, поэтому в боевом режиме они молчат совсем, включая возврат прежнего света (тесты: `src/test_b41_sigma_pass.py::test_b41_r5_liar_lamps_refused_write_nothing_frames_or_restore`,
  `…::test_b41_r5_every_lamp_write_goes_through_the_one_point`).
- Нет модуля `sigma_gate` при `OKO_SIGMA_LIVE=1`: команда ТВ не уходит (HALT), на старте бота — код `SIGMA_MODULE_MISSING`
  (`tv_bot_handler.py::_execute`, `sigma_module_missing_live`, `bot.py`); в теневом режиме без модуля путь прежний.
- Защёлка тревоги A_t: файл `sigma_latch.jsonl` рядом с `sigma_state.json`, каждая строка несёт `prev` и свой хэш
  (`sigma_gate.py::Gate._latch_append`, `_latch_hash`). При старте (`Gate._load_latch`): нет файла при наличии состояния или
  журнала — останов `SIGMA_LATCH_MISSING`; разрыв цепочки — `SIGMA_LATCH_CORRUPT`; последняя тревога расходится с
  состоянием — `SIGMA_LATCH_MISMATCH`; защёлка короче записанной в состоянии — `SIGMA_LATCH_TRUNCATED`; нет состояния
  при наличии журнала — `SIGMA_STATE_MISSING`. Защёлка пишется раньше состояния (`Gate.save`). Чистый старт — только
  новая установка (нет состояния, журнала и защёлки).
- Путь журнала — `OKO_SIGMA_SHADOW_PATH` или `logs/sigma_shadow.jsonl` (`SHADOW_DEFAULT_PATH`).
- Пороги шлюза — файл `config/sigma_params.json` (входит в `weakening_guard.GUARDED_FILES`, правка требует подписанного
  согласия; тест: `src/test_b41_sigma_pass.py::test_b41_k4_liar_weaker_threshold_is_a_red_finding`). `OKO_SIGMA_PARAMS_PATH`
  действует только в теневом режиме (тесты, калибровка); при `OKO_SIGMA_LIVE=1` подмена игнорируется с записью в лог
  (`sigma_gate.params_path_now`; тест: `src/test_b42_smalls.py::test_b42_note17_liar_params_override_is_ignored_at_live`).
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
  и реализации, `pytest src` (на `pytest-windows` — с `-n 2`, `pytest-xdist` ставится в оба джоба; на `pytest-linux` последовательно),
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
- Пакеты: обычные строки блока — `/consent all`, строки красной зоны — `/consent red`; код пакета — sha16 списка строк,
  любое изменение набора обнуляет подпись; печати пакета пишутся одной записью. В `red` попадает строка, если её вид входит
  в `consent_bot.RED_KINDS` (`guarded_change`), либо путь лежит под `.github/`, либо входит в `RED_PATHS`, либо входит в
  охраняемую зону сторожа (`weakening_guard.is_guarded_path`, одна общая граница; тесты: `src/test_b40_kpp_data.py::test_b40_low11_every_guarded_path_is_red_for_any_kind`,
  `…::test_b40_low11_liar_sigma_live_was_ordinary_and_is_red_now`). Остальные находки — например `map_test_body_changed`,
  `early_exit`, `map_import_changed` с путём вне охраняемой зоны (тест: `…::test_b40_low11_unguarded_paths_stay_ordinary`) —
  идут в `/consent all` с короткой карточкой (`card_line`); карточка `red` показывает строку целиком (`card_full`; тест:
  `src/test_b39_consent_zones.py::test_b39_cb1_red_card_shows_every_line_in_full`).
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
    LAUNCH --> COPY["make_run_copy: защищённая копия, сверка данных с карточкой, out/"]
    COPY --> HOLD["copy_holder + copy_unchanged: пакет и входы копии удержаны, пересчёт под удержанием"]
    HOLD --> RUN["cmd.exe /d /c скрипт, окружение без секретов"]
    RUN --> AFTER["after_step: папка блока, копия, лоток → _kpp_out, журнал kpp_returned.json"]
    AFTER --> RCPT["квитанция: receipts.build, журнал journal_b35.jsonl"]
```

Метки в этом разделе: «тест: …» — тест, который падает при нарушении утверждения; «по коду, без теста» — утверждение
подтверждено чтением кода, теста на этот случай в репозитории нет.

- Действия — закрытый список `kpp.ACTIONS`; путь скрипта строится в коде из действия и имени блока (`script_path`,
  `SCRIPT_NAMES`); имя блока — `BLOCK_RE`. Нет `kpp.db` или неверная схема (`SCHEMA = "kpp-v3"`) — `KppUnavailable`, кнопки
  закрыты.
- Нажатие: владелец и личный чат (`Kpp.press`), nonce известен, выдан ЭТИМ процессом бота, не использован, не просрочен;
  блокировка запуска и отметка nonce — в одной транзакции (`_take`); `PROMOTE` — только после слова (`word_attempt`).
  Карточка, которую КПП не зарегистрировал, отклоняется видимо: текст карточки заменяется на «отказ: internal», при сбое
  правки уходит отдельное сообщение (`kpp_bot._refuse_card`; тест: `src/test_b43_silence.py::test_b43_q3_kpp_bot_refusal_reaches_the_owner_when_edit_fails`).
- Запуск (`Kpp.launch`): файлы пакета и запроса удерживаются закрытыми для записи (`PackageHold`); под удержанием
  заново проверяются хэш пакета, запрос, условие действия и `data_sha16`; шаг не запускается при повышенных правах бота
  и при шаге, который сам просит повышения (`is_elevated`, `needs_uac`).
- Рабочая копия: `<папка kpp.db>/kpp_run`, закрывается для других учётных записей до копирования (`protect_dir`): на
  Windows `whoami` и `icacls` запускаются по полному пути из System32, не из `PATH` (`kpp.sys_tool`, `protect_dir_windows`;
  тест: `src/test_b40_kpp_notes.py::test_b40_note2_liar_tool_not_located_means_no_protection_and_no_icacls`); вне Windows —
  `chmod 0700`. Копируются перечисленные байты пакета (хэш копии сверяется, файлы только для чтения) и файлы данных; входы
  карточки в копии тоже только для чтения (тест: `src/test_b41_kpp_p1g.py::test_b41_p1g_hashed_inputs_of_the_copy_are_read_only_reports_are_not`);
  пустой `out/`.
- Сверка данных со вторым слоем: хэш данных считается уже В копии по правилу карточки (`kpp.data16_of`) и сверяется со
  значением карточки (`make_run_copy(..., want_data16)`); расхождение — копия удаляется, результат REFUSED `pkg_changed`
  (тест: `src/test_b40_kpp_data.py::test_b40_p1f_liar_g3_copy_of_the_data_differs_from_the_card_is_refused`).
- Журнал происхождения: файл `kpp_returned.json` в папке блока (`kpp.RETURNED_JOURNAL`) хранит `{путь: sha16}` файлов,
  которые КПП вернул из копии. `data_sha16` не учитывает служебные файлы КПП (`is_report_name`: точные формы
  `REQUEST_B<NN>_<ДЕЙСТВИЕ>.json`, `kpp_*_<n>.log`, `started_*_<n>.flag`, `PROGRESS_b<NN>.md`; тест:
  `src/test_b41_kpp_p1g.py::test_b41_low10a_names_that_only_look_like_service_files_are_inputs`) и файлы, вернувшиеся без
  изменений; вход, названный «как отчёт», хэшируется (тест: `src/test_b40_kpp_data.py::test_b40_low10_liar_input_named_like_a_report_changed_after_the_card_is_refused`).
  Журнал из копии принимается, только если он входил в проверенные данные карточки и его хэш не изменился
  (`kpp.returned_checked`; тест: `src/test_b42_kpp_p1h.py::test_b42_p1h_liar_h2_journal_at_the_card_rewritten_in_the_copy_lists_old_hashes_is_red`);
  шаг не может записать журнал происхождения (тест: `src/test_b40_kpp_data.py::test_b40_low10_liar_step_cannot_write_the_journal_of_origin`).
- Удержание копии (B43): `copy_hold_paths` — файлы пакета в копии и входы карточки; `copy_holder` (`PackageHold`) открывает
  их без права записи, `copy_unchanged` пересчитывает пакет и весь набор данных ПОД удержанием; расхождение или
  неудержанный файл — REFUSED `pkg_changed`, шаг не запускается (тесты: `src/test_b43_kpp_p1i.py::test_b43_p1i_liar_i1_rehash_input_swapped_before_the_hold_does_not_run`,
  `…::test_b43_p1i_liar_hold_not_taken_does_not_run`). Только на Windows удержание запрещает запись (`CreateFileW` с
  `FILE_SHARE_READ`): подмена входа в ходе шага получает отказ. Вне Windows `PackageHold` держит обычные дескрипторы
  чтения и записи не запрещает: подмену и возврат входа во время шага КПП не видит, итог GREEN (тест:
  `src/test_b43_kpp_p1i.py::test_b43_p1i_liar_i1_platform_swap_and_restore_during_the_step`, ветка не-Windows).
- После шага (`after_step`) порядок такой: папка блока; перенос лотка `out/` в `<корень КПП>/_kpp_out/<блок>/<действие>_<время>_<8 знаков>`
  (8 знаков — первые 8 hex от `ref16`, то есть от `nonce_ref` = sha256 строки «oko-kpp-nonce|» + nonce; сам nonce в имени
  не хранится; по коду, без теста) с квитанцией лотка в `_kpp_out/_receipts/<блок>/` (`write_out_receipt`); проверка копии без
  лотка. Итог RED `pkg_changed`, и в папку блока ничего не возвращается, если: в папке блока или в копии появился чужой
  НЕ-файл данных или ссылка (тесты: `src/test_b38_kpp_whitelist.py::test_b38_p1c_liar_file_dropped_into_the_block_folder_during_the_step_is_red`,
  `src/test_b39_kpp_tray.py::test_b39_p1e_liar_non_data_outside_the_tray_is_still_red`), файл пакета изменён или пропал, либо
  вход карточки изменён или удалён в копии (`kpp.input_changed`; тесты: `src/test_b41_kpp_p1g.py::test_b41_p1g_liar_g5_input_swapped_in_the_copy_after_the_check_is_red_and_not_returned`,
  `…::test_b41_p1g_liar_input_deleted_in_the_copy_is_red`).
- Граница: НОВЫЙ файл данных (расширение из `kpp.DATA_EXT`: `.txt .log .json .jsonl .md .csv .flag .xml`), появившийся в копии вне
  `out/`, не считается ошибкой: при чистом итоге он возвращается в папку блока и записывается в журнал происхождения, его
  содержимое КПП не проверяет (тест, что шаг так возвращает свой отчёт: `src/test_b41_kpp_p1g.py::test_b41_p1g_new_report_still_comes_back_and_is_journaled`;
  то, что чужой процесс той же учётной записи может подложить такой файл во время шага, подтверждено прогоном вне
  репозитория, теста нет). Поэтому «КПП обнаруживает любой подброшенный файл» неверно (раздел 5 `docs/SECURITY.md`).
- Лотки старше `KPP_OUT_KEEP_DAYS = 30` суток удаляются при запуске шага (`kpp.prune_out`), но только лоток с читаемой
  квитанцией, чьё имя и блок совпадают; папка без квитанции и ссылка не удаляются (тесты: `src/test_b40_kpp_notes.py::test_b40_note6_liar_folder_without_receipt_is_never_removed`,
  `…::test_b40_note6_liar_tray_link_is_not_followed`).
- ЗЕЛЁНЫЙ итог — код выхода 0 и последняя строка вида `SIGNAL: <цифра>` равна `SIGNAL: 1` (`_SIGNAL_RE`, `Kpp.launch`; строки вывода,
  не начинающиеся с `SIGNAL:`, не считаются; по коду, без теста на порядок строк); таймаут шага — `LAUNCH_TIMEOUT_S` (3 часа).
- Квитанция — белый список полей и закрытый список кодов (`receipts.py::KPP_CODES`, `FIELDS`); журнал — цепочка
  `prev → sha16`, строка без инициатора, проверяющей модели и подтверждения человека не пишется (`receipts.py::append_journal`,
  `signers_ok`).

## 10. Журналы и хранилища: кто пишет, кто читает

Пути строятся от `config.BASE_DIR` (`AI_BASE_DIR`, по умолчанию `./data`) или от корня репозитория (`logs/…`); у журналов
с переменной окружения путь можно переопределить. Ниже — только то, что видно в коде; чего в коде нет, помечено «нет».
Ссылки даны как `файл::символ`: номера строк в этом разделе не используются.

| Журнал / БД | Формат | Кто пишет | Кто читает | Откуда путь |
|---|---|---|---|---|
| `events.jsonl` | JSONL, дописывание | `event_log.EventLog.record`, обёртка `bot._event` | `EventLog.recent`, `event_log.recent`, `facts_block`; `bot._home_facts`, `bot._devices_answer`, `bot._route_reply` | `OKO_EVENT_LOG` или `event_log.DEFAULT_PATH` (`data/events.jsonl`) |
| `proof_registry.jsonl` | JSONL, дописывание | `proof_registry.ProofRegistry.record`; вызов `bot._proof_record` | `ProofRegistry.latest` → `capabilities.build_catalog`; `bot._proof_record`, `bot._route_reply` | `OKO_PROOF_REGISTRY` или `proof_registry.DEFAULT_PATH`, `default_path` |
| `ratings.jsonl` | JSONL, дописывание | `rating_log.RatingLog.record`; `bot._record_rating` | `RatingLog.all`; вызовов вне тестов в коде нет (пробел) | `config.BASE_DIR / "ratings.jsonl"` (`bot._record_rating`) |
| `sandbox_talk/sessions.jsonl` | JSONL | `sandbox_talk.corpus_in`, `sandbox_talk._journal` | `sandbox_talk.read_journal_rows`, вызов в `sandbox_talk.answer` | `bot.TALK_JOURNAL` |
| `logs/sigma_shadow.jsonl` (+ `.1`) | JSONL, ротация в `.1` | `tv_bot_handler.shadow_write` → `_shadow_append`; только при `OKO_SIGMA_SHADOW=1` или `OKO_SIGMA_LIVE=1` | `tools/sigma_shadow_stats.py`, `tools/sigma_patterns.py`, `tools/check_sigma_2e.py` (только чтение); `sigma_gate.journal_max_seq` (из `Gate.__init__`, `Gate._load_latch`, `Gate.next_seq`) | `OKO_SIGMA_SHADOW_PATH` или `tv_bot_handler.SHADOW_DEFAULT_PATH`, `shadow_path` |
| `sigma_state.json` | JSON, замена файла | `sigma_gate.Gate.save` (`os.replace`) | `Gate._load_state` | рядом с журналом, имя `sigma_gate.STATE_NAME`, `get_gate`; `OKO_SIGMA_STATE_PATH` |
| `sigma_latch.jsonl` | JSONL, цепочка хэшей | `Gate._latch_append`; первая строка существующей установки — `tools/sigma_latch_genesis.py` | `Gate._load_latch` при старте | `sigma_gate.LATCH_NAME`, рядом с `sigma_state.json` (`Gate.__init__`) |
| `consent_pending/consent_sig_pending_<блок>.txt` | текст, дописывание | `consent_handler._append_seals` | `consent_bot.sealed_keys` | `config.BASE_DIR / "consent_pending"` (`bot.handle_consent`) |
| `consent_pending/questions_<блок>.txt` | текст | в `src/` писателя нет; файл приносит первый проход скрипта блока (`consent_bot.py`, докстринг) | `consent_handler.read_questions` | `config.BASE_DIR / "consent_pending"` (`bot.handle_consent`) |
| `state/consent.db` | SQLite, цепочка хэшей | `consent.add`, `consent.add_many`; `consent_handler._entry_and_seal`, `consent_bot.telegram_command`; CLI `tools/consent.py` | `consent.list_entries`, `verify`, `require`; `tools/consent.py`, `tools/consent_lines.py` | `OKO_CONSENT_DB` или `consent.default_db` (`data/state/consent.db`) |
| `state/journal_b35.jsonl` | JSONL, цепочка хэшей | `receipts.append_journal`; вызовы `kpp.Kpp.journal`, `daily_report.journal`, `beacon.BotPusher.push` | `receipts.known_rids` → `bot._anti_echo`; `receipts.verify_journal` | `OKO_JOURNAL_B35` или `receipts.default_journal` (`data/state/journal_b35.jsonl`); рядом с `consent.db` (`receipts.journal_for`) |
| `state/kpp.db` | SQLite | `kpp.init_db` (вызывает `tools/kpp_admin.py`), далее `Kpp` (nonce, запуски, блокировка, слово) | `Kpp._con` и методы `Kpp` | `OKO_KPP_DB` или `kpp.default_db` (`data/state/kpp.db`) |
| `<папка блока>/kpp_returned.json` | JSON, замена файла | `kpp.write_returned` (из `kpp.after_step`): какие файлы КПП вернул в папку блока и их `sha16` | `kpp.read_returned` (`data_sha16`), `kpp.returned_checked` (по копии, с проверкой хэша) | папка блока, имя `kpp.RETURNED_JOURNAL` |
| `<корень КПП>/_kpp_out/<блок>/<действие>_<время>_<8 hex>/` и `_kpp_out/_receipts/<блок>/<лоток>.json` | файлы лотка; JSON-квитанция лотка | `kpp.after_step` (перенос лотка `out/`), `kpp.write_out_receipt`; удаление старых — `kpp.prune_out` (из `Kpp.launch`) | `kpp.prune_out` (только лоток с читаемой квитанцией, чьё имя совпадает) | `kpp.OUT_ROOT`, `kpp.RECEIPTS_DIR`; срок `kpp.KPP_OUT_KEEP_DAYS` |
| `notify_outbox/` (+ `sent/`, `failed/`, `rejected/`) | по файлу `<имя>.json` на запрос | внешний курьер без токена (файл-запрос); обработанный файл переносит `notify_outbox.process` | `notify_outbox.OutboxWatch.tick` из `run_system._outbox_tick` | `notify_outbox.outbox_dir(config.BASE_DIR)`, имя `DIR_NAME`; переменной окружения нет |
| `daily_report_state.json` | JSON, замена файла | `daily_report._atomic_write`, `daily_report.Marker` | `daily_report._load` | `daily_report.state_path` |
| `beacon_jobs.json` | JSON, замена файла | `beacon.Jobs._write`; создаётся `bot.install_beacon` | `beacon.beacon_now` → `oko_shell.TrayBeacon` | `beacon.jobs_path` |
| `net/journal.jsonl`, `net/rate.json` | JSONL / JSON | `net_gateway.Gateway._journal`, `Gateway._rate_take` | у журнала читателя в коде нет (пробел); `rate.json` — `Gateway._rate_state` | `<data>/net` (`net_gateway.default_data_dir`) |
| `state/layer_events.db` | SQLite | `layer_events.record`; вызовы по `bot.py` | `layer_events.digest`, `tools/layer_digest.py`; итог — `layer_events.store_digest` в `quarantine_state.db` | `layer_events.default_db` |
| `state/quarantine_state.db` | SQLite | `quarantine_state.snapshot`, `record_run`; `block_finish.py`; `tools/quarantine_state_cli.py` | `quarantine_state.weekly`, `zoom`, `ghost` | `quarantine_state.default_db` |
| `ops.db` | SQLite | `ops_db.OpsDB.commit_digest` из `sleep_digest.run_once`; `daily_report.record_gpu` (вызов `bot.gpu_sample_job`) | `OpsDB.last_digest`, `hud_state.read_sleep`, `daily_report.gpu_peak` | `config.OPS_DB_PATH` |
| `memory/memory.db`, `memory/g6.db` | SQLite | `memory_core.MemoryCore.record`, `record_exchange`; `g6.db` — `bind_layer.default_memory` | `MemoryCore` (контекст диалога), `bind_layer` | `config.MEMORY_DB_PATH` |
| `knowledge_base.db`, `registry_state.json` | SQLite / JSON | `knowledge_indexer.py`, `registry.py`; удаление — `forget_document.main` | они же | `config.DB_PATH`, `config.REGISTRY_FILEPATH` |
| Лог бота | текст | стандартный `logging` (`logger.py`) | `hud_state.LogWatcher`, `daily_report.log_stats`, `process_watchdog.check_error_rate`, `sleep_digest.py` | `config.OKO_LOG_FILE` |
| `amb_music.log` | текст | процесс моста (`amb_music._spawn_service`, `amb_music.run`) | читателя в коде нет (пробел) | рядом с управляющим файлом моста (`amb_music._spawn_service`) |

Режим сбора (`OKO_COLLECTOR=1`, `config.py`): `memory.db`, `g6.db` и `events.jsonl` копируются во временную папку, бот
пишет только туда (`config.COLLECTOR_DIR`, переменная `OKO_EVENT_LOG`); путь теневого журнала Σ режим сбора не
перенаправляет (`tv_bot_handler.shadow_path`, `SHADOW_DEFAULT_PATH`).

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

- `tools/voice_prep.py` читает файл v4; счётчики сверяются с `voice_kit.EXPECTED_V4`, расхождение —
  выход 2 (`voice_prep.main`). Строит v5, словарь, каталог команд и `manifest.json` (`voice_kit.build_manifest`:
  голос `Despina`, WAV PCM 16 бит, 24 000 Гц, моно). Каждый файл читается обратно
  (`voice_prep.write_back`). Пути `--v4`, `--data`, `--batches` — аргументы; `--incoming` по умолчанию — подсказка
  в тексте инструкции, а не путь (`voice_prep.main`). Инструкция по ручной генерации — `voice_kit.HOWTO`.
- Каталог `{cmd}` берёт имена команд из кода маршрутов через AST (`voice_kit.cmd_catalog`).
- `tools/voice_cut.py` режет пачки по паузам (`voice_clips.cut_batch`), нормализует (−18 LUFS и потолок
  пика −1,5 dBTP: `voice_dsp.BATCH_LUFS`, `voice_dsp.TP_CEIL_DBTP`), пишет журнал пачки `_cut_batch_NN.json` (`voice_clips.cut_batch`); паузы короче
  0,25 с — клипы не пишутся. `tools/voice_check.py` проверяет комплект (`voice_clips.check_set`): нет,
  лишние, формат, длительность, клиппинг, пик.
- Тесты: `src/test_voice_kit.py`, `src/test_voice_clips.py`. `src/shell_voice.py` к Despina не относится: он принимает
  голос Оператора для распознавания (`shell_voice.DIR_NAME`).

## 12. Что остаётся локальным, а что входит в релиз

- `.gitignore` исключает `.env`, `*.env`, `data/`, `logs/`, `memory/` (кроме `src/oko/memory/`), `knowledge_base.db*`,
  `registry_state.json`, `staging/`, `snapshots/`, `*.jsonl`, `sigma_state.json`, `oko_rag/chroma_db/`, `*.bak`, `*.bak_*`,
  `*.before_*`, `*.patch`, `.env.*` (кроме `.env.example`), `exchange/`.
- В индексе git на `81fa3e9` нет файлов `*.db`, `*.jsonl`, `*.wav`, `*.log`, `*.bak`; в релиз входят код (`src/`, `oko_rag/`,
  `tools/`), конфигурация без секретов (`config/*.json`, `.env.example`), `docs/`, `deploy/`, скрипты `*.ps1`, `.github/`,
  `security_tools/manifest.sha256`.
- Копия кода для песочницы данные не берёт: `sandbox_environment.EXCLUDED_NAMES`, `EXCLUDED_FILE_PATTERNS`,
  `SECRET_FILE_PATTERNS` (`src/sandbox_environment.py`). Запись через `guard_path` ограничена разрешённым корнем и
  чёрным списком системных каталогов (`src/path_guard.py::FORBIDDEN_PATHS`).

## 13. Уведомления владельцу из файлов (notify_outbox, notify_wait)

Для отправителей без токена Telegram (скрипт блока, помощник вне ПК). Писарь описывает только то, что видно в коде.

- Очередь `<data>/notify_outbox` (`notify_outbox.outbox_dir`, переменной окружения для пути нет). Запрос — один обычный файл
  `<имя>.json` прямо в папке: имя `[A-Za-z0-9_-]{1,64}`, до `MAX_BYTES = 2048` байт, JSON-объект ровно с ключами `status`
  (из `STATUSES`: `ASK`, `GREEN`, `RED`, `MANUAL`) и `text` (1..`MAX_TEXT = 400` знаков, без управляющих символов, без `://` и
  `www.`, без строк вида токена). Из запроса берутся только статус и текст: команд, путей, кнопок и адресатов нет
  (`notify_outbox.parse_request`; тест: `src/test_b42_notify_outbox.py::test_liar_requests_are_rejected_and_never_sent`).
- Отправляет процесс наблюдателя (`run_system._outbox_watch`, `_outbox_tick` раз в `OUTBOX_EVERY_S = 15` с) тем же отправителем,
  что и тревога сердцебиения (`beacon.notify_sender` → `tools/notify.py`: только id владельца, маскировка, файл `<data>/net/KILL`,
  `OKO_NOTIFY_OFF`; тест: `src/test_b42_notify_outbox.py::test_sender_is_the_owner_only_notify_tool_with_kill_switch`).
- Исходы: `sent/` (Telegram принял), `failed/` (отправитель отказал, повтора нет), `rejected/` с причиной в имени; не больше
  `RATE_MAX = 10` отправок за `RATE_WINDOW_S = 3600` с, не больше `PER_TICK = 3` файлов за проход (тесты: `…::test_liar_rate_limit_rejects_the_eleventh_in_an_hour_and_recovers`,
  `…::test_per_tick_limit_oldest_name_first`). Ссылка вместо файла переносится в `rejected/` без чтения цели (тест:
  `…::test_liar_link_is_moved_aside_target_never_read`). Окно лимита считается по часам процесса: после перезапуска окно новое (по коду, без теста).
- `tools/notify_wait.py` повторяет уведомление, пока скрипт ждёт человека (UAC, вход, подпись): первое сообщение сразу, затем
  каждые `--every` секунд (30..600) до файла остановки или `--max` сообщений (1..10); файл текста читается как UTF-8 (с BOM или без),
  UTF-16 с BOM или cp1251; нечитаемый или пустой — код выхода 2 (тесты: `src/test_b43_notify_wait_enc.py::test_b43_s0a1_liar_any_windows_encoding_gives_the_text`,
  `src/test_b42_notify_wait.py::test_w5_bounds_are_argument_errors`).
