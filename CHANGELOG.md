# Changelog

Формат — [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/). Новые блоки сверху. Отсчёт истории — с нулевого
среза документации на `fdbb004`; более ранние изменения в этом файле не описаны.

## [B39] — 4fc448a

### Added
- КПП: лоток вывода `out/` в защищённой рабочей копии; после шага он переносится в `_kpp_out/<блок>/…` вне папок блоков
  (`src/kpp.py::after_step`, `OUT_DIR`, `OUT_ROOT`). Шаг запускается с `PYTHONDONTWRITEBYTECODE=1` (`launch_env`).
- КПП: хэш входных данных `data_sha16` (файлы данных, которые шаг читает) берётся при выпуске карточки и сверяется
  при запуске (`kpp.data_sha16`, `is_report_name`; схема `kpp-v3`).
- `/consent all` (обычные строки) и `/consent red` (строки красной зоны) подписываются раздельными пакетами; все
  печати пакета пишутся одной записью (`src/consent_bot.py::open_batch`, `src/consent_handler.py::answer_live_batch`).

### Changed
- Рабочая копия КПП закрывается для других учётных записей до копирования (`kpp.protect_dir`, `acl_argv`); не вышло —
  запуска нет. Файлы пакета в копии только для чтения.
- Порядок проверки после шага: сначала папка блока, затем копия без лотка; файлы данных возвращаются в папку блока
  только при чистом итоге и только внутрь неё (`after_step`).

### Security
- Охраняемая зона расширена: `src/integrity_manifest.py` и каталог `security_tools/` (`src/weakening_guard.py::GUARDED_FILES`,
  `GUARDED_PREFIXES`); `.gitignore` исключает `exchange/`.

## [B38] — a003faf

### Added
- Пакетная подпись `/consent all <код пакета> 1|0`: одна карточка со списком строк блока и код пакета; ответ подписывает ровно
  этот набор, любое изменение набора — ничего не подписано (`src/consent_bot.py::open_batch`, `_batch`).
- КПП: белый список состава папки блока — файл либо в пакете, либо инертный файл данных (`kpp.DATA_EXT`), всё прочее
  и любая ссылка — `pkg_changed` (`kpp.foreign_exec`, `is_data_name`).
- КПП: шаг запускается из копии проверенных байтов (`kpp.make_run_copy`), после шага перепроверка (`after_step`).

## [B37] — a78ba8f

### Added
- КПП: закрытый периметр папки блока по списку расширений исполняемых файлов и запрет ссылок (заменён в B38 белым списком).

### Security
- Показатели здоровья из сводок Garmin не попадают в контекст модели: в блоке фактов остаются только время и метка
  (`src/event_log.py::fact_line`, `HEALTH_SRC`).
- Окружение шага КПП: `NoDefaultCurrentDirectoryInExePath=1`, в `PATH` только абсолютные каталоги (`kpp.launch_env`).

## [B36] — b9f8fe6

### Added
- `src/integrity_manifest.py`: перед применением патча сверяется `security_tools/manifest.sha256`; файлы манифеста
  и сам манифест патч не меняет.
- Сторож тестов умеет сверять отпечаток ключа согласий с переменной репозитория `CONSENT_KEY_FP` (`--key-anchor`,
  `src/consent_sig.py::anchor_problems`).
- Роутер: исход команды ТВ определяется структурно, по отметкам исполнителя, а не по первому слову ответа
  (`src/router.py`, `src/tv_commands.py::exec_summary`); память помечает ход устройства без исполнения
  (`router.device_request`, `continuation`, `bot._device_turn`).

### Changed
- Режим ТОЛК: ответ модели проходит `role_guard` и судью «только блокировка» (`bot._talk_judge`).
- КПП: файлы пакета и файл запроса удерживаются закрытыми для записи с проверки хэша до конца шага (`kpp.PackageHold`).

## [B35] — 65c6a2f

### Added
- Пульт выпуска (КПП): `src/kpp.py`, `src/kpp_bot.py`, `src/receipts.py`, `tools/kpp_admin.py`; закрытый список действий,
  одноразовый nonce, сроки, слово для PROMOTE, журнал, квитанции из белого списка полей.
- Отчёт за сутки (`src/daily_report.py`, проводка в `src/bot.py`), маячок активности (`src/beacon.py`, значок в
  `src/oko_shell.py`), проба Ollama на локальном адресе (`src/ollama_probe.py`).
- Разовая миграция защёлки Σ для существующей установки (`tools/sigma_latch_genesis.py`); журнал ТОЛК пишет фразу
  до модели (`src/sandbox_talk.py::corpus_in`).

## [B34] — 5ad372a

### Added
- Согласия, подписанные Ed25519: `src/consent_sig.py`, `src/consent_handler.py`, команда `/consent` (`src/consent_bot.py`),
  `tools/consent_sign.py`; проверка в CI (`tools/weakening_guard.py`), срок печати 7 суток, одноразовость строк.
- Сторож тел тестов карты (`src/map_body_guard.py`) и закрепление workflow по sha256 (`src/workflow_guard.py`,
  `.github/workflow_baseline.txt`).
- Шлюз Σ выдаёт одноразовый пропуск на запись в ТВ, клиент ТВ проверяет его перед каждым запросом
  (`src/sigma_gate.py::_pass_book`, `src/sigma_live.py::check_write`).
- Защёлка тревоги Σ — отдельный файл `sigma_latch.jsonl` с цепочкой хэшей; нет файла при наличии состояния или журнала,
  разрыв цепочки — останов (`src/sigma_gate.py::_load_latch`).

### Changed
- Охраняемая зона включает весь каталог `tools/`; ослабления тестов разрешает только `.github/consent_allow.txt`.

## [B33] — ed10936

### Added
- `src/sigma_live.py`: единая точка записи в ТВ при `OKO_SIGMA_LIVE=1`; пути мимо шлюза отказывают (`refusal`, `tv_client`).
- Служебный код `SIGMA_MODULE_MISSING`: боевой режим без модуля шлюза — HALT, команда не уходит
  (`src/tv_bot_handler.py::_execute`, `src/governor.py`).
- Сторож ослабления тестов v2: база — опубликованный коммит (`--base auto`), охраняемая зона, мутационные проверки
  (`tools/guard_mutation_smoke.py`, `tools/impl_mutation_smoke.py`), `tools/build_contour_guard.py`.

### Changed
- Повтор `CJK_GUARD` идёт через судью; `tools/notify.py` маскирует пути, хэши и токены и уважает файл `<data>/net/KILL`.

## [B32h] — fdbb004

### Added
- CI: третья проверка — job `control-map` после `pytest-windows` и `pytest-linux`: `tools/verify_control_map.py` по
  отчётам JUnit обеих платформ и сверка `docs/CONTROL_MAP.md` со свежей копией; итог — аннотация
  `both_platforms=yes|no EXIT=<n>`, отчёты — артефакт `control-map`.
- Фикстура `src/control_map_junit/{windows,linux}.xml`; `src/test_verify_control_map.py` сверяет настоящую карту по
  ней и добавляет тесты-лжецы (испорченная карта, отчёт одной платформы, провал теста красной зоны на одной платформе).
- `src/test_ci_gate.py`: проверка состава job `control-map` и тест-лжец на испорченный job.

### Security
- Шапка `docs/CONTROL_MAP.md` больше не содержит SHA непубличного коммита: SHA снимка — в артефакте `control-map`.
