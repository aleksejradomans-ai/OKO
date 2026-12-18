# 4. Хранилища данных

Снимок: `81fa3e91494f`. Реестр составлен обходом кода `src/`, `tools/`, `oko_rag/`, `game_watcher.ps1`. Формат ссылок — `путь::символ`.

## 4.1. Как читать реестр

- **Каталог данных** — `config.BASE_DIR`: переменная окружения `AI_BASE_DIR`, по умолчанию `./data` (относительно текущего каталога процесса — `src/config.py::BASE_DIR`). Запись `<data>/…` в этой главе означает этот каталог.
- **Пишет / читает** — модули, которые в коде открывают хранилище на запись / чтение.
- **Чистка** — механизм удаления или ротации и его правило. Фраза «чистки нет» означает: в коде снимка механизм не найден.
- Имена секретов, ключей и схема их хранения в книгу не входят (публичный срез).

### Два каталога данных (находка)

Часть модулей берёт каталог через `config.BASE_DIR`, а часть — жёстко `<репозиторий>/data/…`. При нестандартном `AI_BASE_DIR` эти хранилища окажутся в разных местах. В жёстком режиме работают: `consent.db`, `layer_events.db`, `kpp.db`, `state/quarantine_state.db`, `journal_b35.jsonl`, `events.jsonl`, `proof_registry.jsonl`. Это зафиксировано в отчёте как находка (не исправлено).

## 4.2. Память и знания (SQLite, Chroma)

| Хранилище | Пишет | Читает | Чистка |
|-----------|-------|--------|--------|
| `memory/memory.db` (`config.MEMORY_DB_PATH`) — `src/memory_core.py::MemoryCore` | бот (память диалога и фактов) | бот, `bind_layer` | `forget` — удаление по запросу; `apply_ttl` по `OKO_MEMORY_TTL_DAYS` (по умолчанию **0 = выключено**), задание раз в 6 ч; физическая зачистка `_physical_wipe` (checkpoint + VACUUM) |
| `memory/backups/memory_*.db` (`config.MEMORY_BACKUP_DIR`) | `MemoryCore` (снимок при каждом старте бота и после `forget`/TTL) | оператор при восстановлении | хранится `keep_backups = 7` копий; **при `forget` старые копии могут содержать забытое до ротации** |
| `memory/g6.db` — `src/bind_layer.py::default_memory` (рядом с `memory.db`) | `bind_layer` | `bind_layer` | лимит записей 500 |
| `knowledge_base.db` (таблица `knowledge`, уникальный `content_hash`; очередь `pending_tasks` через `staging_repository`) | индексатор знаний, приёмка документов | поиск, `oko_rag` | удаление документа — `forget_document`; перед ним делается копия `knowledge_base.db.before_forget_<время>`, **она остаётся** |
| ChromaDB `oko_rag/chroma_db` | `oko_rag` (индексация) | `oko_rag/retriever.py::build_context` | пересборка индекса; отдельного TTL нет |
| `staging/`, `knowledge/archived/(rejected\|duplicates)` | приёмка документа | оператор | чистки нет |
| `incoming/` | `doc_intake` | `doc_intake` | `doc_intake.MAX_AGE_S` = 7 суток; `purge_old` вызывается **только** из `bot._offer_document`, т.е. когда приходит новый документ |
| `backups/` | резервное копирование базы знаний | оператор | не более 50 копий на файл |

Если `OKO_MEMORY_TTL_DAYS` не задан, автоматического устаревания памяти нет.

### Режим сбора (`OKO_COLLECTOR=1`)

При `OKO_COLLECTOR=1` (`src/config.py::COLLECTOR`) при старте `memory.db`, `g6.db` и `events.jsonl` копируются во временный каталог (`COLLECTOR_DIR`, `sqlite3.backup`); бот пишет только туда, при остановке каталог удаляется (`atexit`). Пути `MEMORY_DB_PATH` и `MEMORY_BACKUP_DIR` в этом режиме указывают во временный каталог; по комментарию в `config.py` оценки и приём документов в базу знаний выключены (в `bot.py`).

## 4.3. Служебные базы и журналы

| Хранилище | Пишет | Читает | Чистка |
|-----------|-------|--------|--------|
| `ops.db` (таблицы `meta`, `log_cursor`, `sleep_digest`, `drift_baseline`) — `src/ops_db.py::OpsDB` (docstring: сводки сна и индекс дрейфа) | модули, открывающие `ops_db` (среди них `src/daily_report.py`, `src/oko_shell.py`) | они же | механизма чистки не найдено |
| `events.jsonl` — `src/event_log.py` (`DEFAULT_PATH` = `<репозиторий>/data/events.jsonl`) | журнал событий (только добавление) | чтение хвоста `TAIL_BYTES` = 128 КиБ, в памяти последние `KEEP` = 200 | файл не чистится |
| `proof_registry.jsonl` — `src/proof_registry.py` | реестр доказательств (только добавление) | он же | в docstring модуля: `OKO_MEMORY_TTL_DAYS=0`; отдельной чистки не найдено |
| `layer_events.db` — `src/layer_events.py::record` | телеметрия слоёв (fail-open: сбой записи не мешает работе) | `tools/layer_digest.py` | чистки нет |
| `state/quarantine_state.db` — `src/quarantine_state.py` | процесс карантина (таблицы: снимки, метрики, попытки, недельные, сводки слоёв) | `block_finish`, `tools/` | `DEFAULT_TTL_H = 24`; чистит только каталоги карантина; модуль не подключён к службам |
| `ratings.jsonl` — `src/rating_log.py` | оценки ответов (оценка системы, полей об операторе нет — docstring) | выгрузка для внешнего разбора | чистки нет |
| `sandbox_talk/sessions.jsonl` — `src/sandbox_talk.py` | режим «разговор в песочнице» | `sandbox_talk` | чистки нет; срок жизни разговора — задание `talk_expiry_job` в `bot.py` |
| `snapshots/` и `_snapshot_index.json` (`config.SNAPSHOT_DIR`, `snapshot_manager.METADATA_FILENAME`) | `snapshot_manager` (подсистема разработки, не подключена к службам) | `snapshot_manager` | по правилам модуля |

## 4.4. Σ, согласия, КПП

| Хранилище | Пишет | Читает | Чистка / защита |
|-----------|-------|--------|-----------------|
| `sigma_state.json` (`sigma_gate.STATE_NAME`; лежит рядом с журналом Σ, в `logs/`) | `src/sigma_gate.py::Gate` | он же | отсутствие — код `SIGMA_STATE_MISSING` |
| `sigma_latch.jsonl` (`sigma_gate.LATCH_NAME`; цепочка хэшей `_latch_hash`) | `sigma_gate.Gate` | он же при старте | отсутствие/порча/расхождение/усечение → коды `SIGMA_LATCH_MISSING`/`CORRUPT`/`MISMATCH`/`TRUNCATED`; хэш без ключа — **защита частичная** |
| `logs/sigma_shadow.jsonl` | `tv_bot_handler.py::shadow_write` (поля только из белого списка `SHADOW_FIELDS`) | оператор | ротация при 5 МиБ → `.1` |
| `consent.db` — `src/consent.py` | `consent_handler` (журнал только добавления, цепочка) | `consent`, CI-проверки | чистки нет; путь — `OKO_CONSENT_DB` |
| `<BASE_DIR>/consent_pending` | `consent_sig` (ожидающие печати) | `consent_handler` | срок `TTL_DAYS = 7` |
| `kpp.db` (таблицы `meta`, `nonce`, `request`, `launch`, `lock`, `word`) — `src/kpp.py` | `kpp`; файл создаёт команда `init` в `tools/kpp_admin.py` (шаг оператора), бот его не создаёт (docstring `src/kpp.py`); нет файла или схема не та → КПП закрыт, любое нажатие отклоняется с кодом `internal` | `kpp`, `kpp_bot` | одноразовые числа живут `NONCE_TTL_S` = 60 мин |
| `kpp_returned.json`, `kpp_word.json` | `kpp` (слово хранится в виде хэша) | `kpp` | — |
| `journal_b35.jsonl` — `src/receipts.py`, `src/kpp.py` | квитанции запусков | оператор | чистки нет |
| `_kpp_out` в корне обмена КПП (`OKO_KPP_ROOT`, по умолчанию подкаталог `exchange/` репозитория) | `kpp` (выходной лоток) | оператор | `prune_out`, срок `KPP_OUT_KEEP_DAYS` |
| `registry_state.json` (`config.REGISTRY_FILEPATH`) — `src/registry.py::Registry` | бот; допустимые ключи — `registry.ALLOWED_STATE_KEYS` | он же | чистки нет; комментарий в `bot.py` отмечает, что read-merge-write без файлового лока был причиной гонок, поэтому запись идёт через `staging_manager`; `Registry.boot_check` вне тестов не вызывается |

## 4.5. Устройства и интеграции

| Хранилище | Пишет | Читает | Чистка |
|-----------|-------|--------|--------|
| `tv_creds.json`, `tv_host.json`, `tv_macros.json` | `tv_pair`, `tv_control` (`tv_creds`, `tv_host`), `tv_nav` (`tv_macros`) | `tv_control`, `net_context` (`tv_host`) | схема хранения учётных данных в книгу не входит |
| `cam/tv_quad.json`, `cam/last_tv.png` | `src/camera_watcher.py` | он же | `camera_watcher.KEEP_FILES` = 40 файлов, функция `_cleanup` |
| `amb_music.json`, `amb_music_status.json`, `amb_music.log`, `amb_lamps.json` | `src/amb_music.py` | он же | чистки нет |
| `oko.db` (таблица `garmin_daily`) — `src/garmin_sync.py` | `garmin_sync`; путь `OKO_GARMIN_DB` | отчёты | чистки нет |
| `net/journal.jsonl`, `net/rate.json` | `net_gateway.Gateway` | оператор | журнал не чистится; `rate.json` — счётчик суток |
| `net_context.json` — `src/net_context.py`; `beacon_jobs.json` — `src/beacon.py`; `daily_report_state.json` — `src/daily_report.py`; `room_profile.json` — `src/room_state.py` | эти модули | они же | чистки нет |
| `%LOCALAPPDATA%\oko\` (Windows): `midea.json`, `roborock.json`, результаты зондов `st_*` | модули зондов и интеграций | они же | чистки нет; содержимое в книгу не входит |

## 4.6. Флаги, пиды, очередь уведомлений

| Файл | Кто пишет | Правило |
|------|-----------|---------|
| `bot.pid`, `bot.heartbeat`, `run_system.pid`, `run_system.heartbeat` | бот и наблюдатель | признак жизни; пересоздаются при старте |
| `game_mode.flag` | `game_watcher.ps1` | признак жизни — время изменения; устарел после `OKO_GAME_FLAG_STALE_S` = 120 с |
| `brain_force.flag` | бот | принудительное включение модели в игре |
| `net/KILL` | оператор вручную | наличие файла закрывает шлюз и перечисленные в главе 3 модули |
| `notify_outbox/` (`sent/`, `failed/`, `rejected/`) | внешние писатели | файлы **не удаляются**; чистки нет |
| `games.txt` (корень репозитория) | оператор, `bot.handle_staging_callback` | список игровых процессов; чистки нет |

## 4.7. Журналы служб

Файлы журналов задаются установочными скриптами (`deploy/`, `oko-ctl.ps1`) и параметрами NSSM/systemd; точные имена и расхождения сведены в `02_architecture.md`, §2.1. Ротация — на стороне менеджера службы; в Python-коде отдельной ротации служебного журнала бота не прослежено (`config.OKO_LOG_FILE` — путь файла).

## 4.8. Что не чистится вообще

Сводка по таблицам выше (механизм не найден в коде снимка): `ops.db`, `events.jsonl`, `proof_registry.jsonl`, `layer_events.db`, `ratings.jsonl`, `sandbox_talk/sessions.jsonl`, `consent.db`, `journal_b35.jsonl`, `net/journal.jsonl`, `notify_outbox/*`, копии `knowledge_base.db.before_forget_*`, `amb_music.log`.

## 4.9. Где остаются резервные копии

- `memory/backups/memory_*.db` — до 7 копий; копия до `forget` может содержать забытое.
- `knowledge_base.db.before_forget_<время>` — остаётся после удаления документа.
- `backups/` — не более 50 копий на файл.
- Копии вне каталога данных (например, стороннее резервное копирование диска) в коде не отслеживаются: **NO_DATA**.

## 4.10. Хранилища без читателя и без писателя

- `layer_events.db` — писатель есть (`layer_events.record`), в основной ветке работы бота читатель — отчёты слоёв (см. отчёт, раздел 7: если читателя нет вне тестов, это отмечено там).
- Модули разработки `sandbox_environment`, `patch_applier`, `snapshot_manager`, `static_analyzer`, `integrity_manifest` вызываются только из `src/cli_patch.py` и тестов — их хранилища (`snapshots/`, манифест) не обслуживают работу бота.
