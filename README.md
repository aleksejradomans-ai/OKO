# Око — локальный ассистент на Ollama с Telegram-интерфейсом

Сверено с кодом на `81fa3e9` (B43). Пометка «тест: …» в документах — тест, который падает при нарушении утверждения;
«по коду, без теста» — утверждение подтверждено чтением кода, теста на этот случай в репозитории нет.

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
- **Боевой шлюз Σ для ТВ.** По умолчанию шлюз Σ не вызывается и журнал вердиктов не пишется: команда ТВ идёт прежним путём
  (`src/tv_bot_handler.py::_execute`; по коду, без теста на «журнала нет»). При `OKO_SIGMA_SHADOW=1` вердикт Σ записывается в
  журнал `logs/sigma_shadow.jsonl`, а команда всё равно идёт прежним путём. При `OKO_SIGMA_LIVE=1` команда ТВ уходит,
  только если шлюз (`src/sigma_gate.py`) дал `EXECUTE`; запись в ТВ возможна лишь через `src/tv_bot_handler.py::_execute`:
  шлюз выдаёт одноразовый пропуск на ровно эту запись (одна отправка на пропуск, `PASS_RETRY = 1`), сессия клиента ТВ проверяет
  его перед каждым запросом (`src/tv_control.py::_GatedSession`, `src/sigma_live.py::check_write`). Пути записи мимо шлюза (повтор
  пробуждения, мосты подсветки и звука, CLI-пробы `tv_probe` и `tv_snapshot`) в боевом режиме отказывают (`sigma_live.tv_client`,
  `refusal`, `tv_control.cli_closed`); лампы в боевом режиме и при файле `<data>/net/KILL` не получают записи вовсе
  (`src/amb_music.py::lamps_closed`). Если боевой режим включён, а модуль шлюза не загрузился, команды ТВ не отправляются (HALT, код
  `SIGMA_MODULE_MISSING`). Пороги шлюза в боевом режиме берутся только из охраняемого `config/sigma_params.json`
  (`OKO_SIGMA_PARAMS_PATH` при `OKO_SIGMA_LIVE=1` игнорируется). Тревога Σ хранится в отдельном файле с цепочкой хэшей: пропажа файла
  или разрыв цепочки останавливают шлюз (`src/sigma_gate.py::Gate._load_latch`).
- **Согласия Оператора с подписью.** Ответ Оператора в Telegram (`/consent`, `src/consent_bot.py`) пишет запись в журнал
  согласий и печать Ed25519 (`src/consent_handler.py`, `src/consent_sig.py`); блоки сами не подписывают. CI принимает новую
  строку разрешения только с печатью, проверенной открытым ключом опубликованной базы; печать действует 7 суток и один блок,
  запись журнала используется один раз. Отпечаток ключа сверяется с переменной репозитория `CONSENT_KEY_FP`
  (`tools/weakening_guard.py --key-anchor`). Подпись пакетная: обычные строки блока (`/consent all`) и строки красной зоны
  (`/consent red`) — раздельные пакеты. В `red` входят строки вида `guarded_change`, пути под `.github/`, из `RED_PATHS` и любые пути
  охраняемой зоны сторожа (`src/consent_bot.py::is_red`); прочие находки карты приходят в `/consent all` с короткой карточкой,
  а карточка красной зоны показывает каждую строку целиком (тест: `src/test_b39_consent_zones.py::test_b39_cb1_red_card_shows_every_line_in_full`).
- **Пульт выпуска (КПП).** Кнопка в Telegram запускает шаг блока только из закрытого списка действий
  (`SELFRUN`, `RUN`, `STAGE`, `PROMOTE`; `MIND_ASK` — только уведомление) для хозяина в личном чате, по одноразовой кнопке
  на 60 минут, после проверки хэша пакета и данных (`src/kpp.py`, `src/kpp_bot.py`). `PROMOTE` дополнительно требует слово.
  Шаг идёт без повышения прав, без строки оболочки (`cmd.exe /d /c <скрипт>`), с окружением без секретных переменных,
  из защищённой рабочей копии проверенных файлов; на Windows файлы пакета и входы карточки в копии на время шага удержаны от
  записи. Отчёты и картинки шага кладутся в лоток вне папки блока (лотки старше 30 суток удаляются). Квитанция
  собирается из белого списка полей (`src/receipts.py`). КПП не создаёт свою базу сам: нет `kpp.db` — кнопки закрыты.
- **Уведомления из файлов.** Помощник без токена Telegram кладёт файл-запрос в `<data>/notify_outbox`; наблюдатель
  (`src/run_system.py`) отправляет владельцу короткое сообщение (статус и до 400 знаков текста, не больше 10 в час) через
  `tools/notify.py` (`src/notify_outbox.py`). `tools/notify_wait.py` повторяет такое уведомление, пока скрипт ждёт человека.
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
  `pytest src` (на Windows — `-n 2`, `pytest-xdist`; на Linux последовательно) плюс `test_data_hygiene.py`, `tools/test_calibrate_sigma.py`, `tools/test_check_sigma_2e.py`. Пропуски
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
  файл. По итогам шага КПП ловит чужой НЕ-файл данных (исполняемый файл, ссылку), а также изменение или удаление файла пакета и
  входа карточки: квитанция RED, код `pkg_changed`, в папку блока ничего не возвращается (`src/kpp.py::after_step`; тесты:
  `src/test_b39_kpp_tray.py::test_b39_p1e_liar_non_data_outside_the_tray_is_still_red`, `src/test_b41_kpp_p1g.py::test_b41_p1g_liar_g5_input_swapped_in_the_copy_after_the_check_is_red_and_not_returned`).
  НОВЫЙ файл данных (`.txt .log .json .jsonl .md .csv .flag .xml`) вне лотка `out/` КПП не проверяет: он принимается как результат
  шага, итог GREEN, файл возвращается в папку блока. Вне Windows копия от записи на время шага не удерживается
  (`src/test_b43_kpp_p1i.py::test_b43_p1i_liar_i1_platform_swap_and_restore_during_the_step`).

## Лицензия

MIT, см. файл `LICENSE`.
