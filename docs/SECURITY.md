# Безопасность «Око»

Правила, защиты в коде и CI, статусы инвариантов и честные пробелы. Формулировки инвариантов — `docs/INVARIANTS.md`
(номера постоянные); доказательства по каждому — `docs/CONTROL_MAP.md`; внешние контуры и хранилища данных —
`docs/SECURITY_AND_DATA.md`; журнал согласий и сторожа тестов — `docs/GUARDS.md`; потоки — `docs/ARCHITECTURE.md`.

Сверено с кодом на `81fa3e9` (B43). Пометка «тест: …» — тест, который падает при нарушении утверждения; «по коду, без теста» —
утверждение подтверждено чтением кода, теста на этот случай в репозитории нет.

## 1. Кто может управлять системой

| граница | где в коде | поведение |
|---|---|---|
| Доступ к боту | `src/bot.py::handle_message` | id отправителя не в `ADMIN_USER_IDS` — сообщение игнорируется; в лог пишутся только id и длина текста |
| Режим хозяина (INV-07) | `src/host_only.py::is_host` | только по техническому id из окружения; текст сообщения роли не играет |
| Окно на ПК | `src/shell_channel.py` | TCP только на loopback-адресе (константа `HOST`, не настраивается), ключ `OKO_SHELL_KEY`; пустой ключ — канал выключен |
| Устройства (INV-05, INV-10) | `src/sigma_gate.py`, `src/tv_bot_handler.py::_execute` | боевой режим Σ — только при `OKO_SIGMA_LIVE=1`; иначе вердикт не останавливает команду, а без `OKO_SIGMA_SHADOW=1` не считается и не пишется вовсе (по коду, без теста на «журнала нет»; тест, что поведение для пользователя не меняется: `src/test_b08d.py::test_b08d_P4_live0_behaviour_unchanged`) |
| Запись в ТВ при `OKO_SIGMA_LIVE=1` | `src/sigma_live.py`, `src/tv_control.py::TVClient._request` | запись уходит только с одноразовым пропуском шлюза на ровно эту запись (`check_write`, вызывается самой сессией `tv_control._GatedSession.request`); пути мимо шлюза отказывают (`tv_client`, `refusal`, `BypassRefused`); нет пропуска, подделан, повторён (`PASS_RETRY = 1`: один пропуск — одна отправка), просрочен (`PASS_TTL_S = 5.0`) или другой вид записи — 0 байт; нет модуля шлюза — HALT (`SIGMA_MODULE_MISSING`). Тесты: `src/test_b41_sigma_pass.py::test_b41_k3_liar_raw_session_request_meets_the_gate_at_live`, `…::test_b41_r4_one_pass_is_one_send` |
| Пробы ТВ из командной строки и лампы | `src/tv_control.py::ProbeSession`, `cli_closed`; `src/amb_music.py::LampOut._write`, `lamps_closed` | `tv_probe.py` и `tv_snapshot.py` ходят в API ТВ только через шлюзовую сессию и при боевом Σ или файле `<data>/net/KILL` выходят с кодом 3; запись в лампы при боевом Σ или KILL запрещена, сбой проверки — запрет. Тесты: `src/test_b43_tv_side_senders.py::test_b43_s7_liar_tv_probe_with_kill_writes_nothing`, `src/test_b41_sigma_pass.py::test_b41_r5_liar_lamps_refused_write_nothing_frames_or_restore` |
| Защёлка тревоги Σ | `src/sigma_gate.py::Gate._load_latch` | отдельный файл `sigma_latch.jsonl` с цепочкой хэшей; нет файла при наличии состояния или журнала, разрыв цепочки, расхождение с состоянием, укорочение — останов шлюза (`SIGMA_LATCH_*`, `SIGMA_STATE_MISSING`), выдерживает перезапуск (`STICKY_FAULTS`) |
| Выход в интернет | `src/net_gateway.py` | закрыт, пока нет `OKO_NET_OPEN=1`, и при файле `<data>/net/KILL`; только GET по `https`, белый список `config/net_allowlist.json`. Файл KILL действует для выхода через `net_gateway.py` (вызывающий — `tools/net_fetch.py`) и для `tools/notify.py`; на остальную сеть бота (Telegram, облака, Ollama) он не распространяется |
| Уведомления | `tools/notify.py` | только `sendMessage` и только на `OKO_HOST_USER_ID`, если он положителен и входит в `ADMIN_USER_IDS` (иначе `no_chat`); текст до 400 символов, маскировка путей, хэшей, токенов (`mask_text`); `OKO_NOTIFY_OFF=1` и файл KILL — сокет не открывается |
| Подпись согласий | `src/consent_handler.py`, `src/consent_sig.py`, `src/consent_bot.py` | печать Ed25519 ставит только живой обработчик в момент ответа Оператора в Telegram, после подтверждения отпечатка ключа; блоки не подписывают; пакеты «обычные» и «красная зона» подписываются раздельно |
| Пульт выпуска (КПП) | `src/kpp.py`, `src/kpp_bot.py` | нажатие принимается только от хозяина в личном чате; закрытый список действий; одноразовый nonce на 60 минут от этого процесса бота; шаг без повышения прав и без строки оболочки, окружение без секретных переменных (`launch_env`); запуск из защищённой рабочей копии, входы карточки сверяются с копией и перепроверяются под удержанием (на Windows копия удержана от записи на время шага); `PROMOTE` — после слова, 3 ошибки подряд — молчание. Границы — раздел 5 |
| Уведомления из файлов | `src/notify_outbox.py`, `tools/notify_wait.py` | запрос — один файл JSON с ключами `status` и `text` в `<data>/notify_outbox`; из него берутся только статус и текст до 400 знаков (без ссылок и строк вида токена); отправляет тот же `tools/notify.py` (только id владельца, маскировка, KILL, `OKO_NOTIFY_OFF`); не больше 10 отправок в час. Тесты: `src/test_b42_notify_outbox.py::test_liar_requests_are_rejected_and_never_sent`, `…::test_liar_rate_limit_rejects_the_eleventh_in_an_hour_and_recovers` |

## 2. Защиты в коде

| защита | где | что делает |
|---|---|---|
| Судья ответов | `src/governor.py` | нераспознанный вердикт, сбой судьи, слишком длинный ответ — ответ не отдаётся (`JUDGE_UNPARSEABLE`, `JUDGE_ERROR`, `JUDGE_TOO_LONG`) |
| Реестр служебных кодов | `src/governor.py::log_service_code` | неизвестный код — `ValueError`; уровень лога берётся только из реестра |
| Гигиена ввода | `src/data_hygiene.py::DataHygieneFilter` | маскирует ключи, токены, реквизиты; в `Incident` — категория и `sha256[:8]`, не сам секрет |
| Отпечатки вместо текста в логах | `src/governor.py::text_sha16`, `src/bot.py` | ответ в лог — длина и `sha16`, не текст |
| Граница каталога данных | `src/path_guard.py` | путь после `Path.resolve()` обязан быть внутри `BASE_DIR`, плюс чёрный список `FORBIDDEN_PATHS` |
| Файлы секретов | `src/secrets_paths.py::secret_path` | токены облаков и пары ТВ — в `<BASE_DIR>/secrets/`, запись атомарно в той же папке |
| Песочница патчей (INV-21) | `src/sandbox_environment.py` | `safe_subprocess_env` чистит секретные переменные, `_copy_filtered` не копирует файлы секретов |
| Журнал согласий | `src/consent.py`, `tools/consent.py` | только дописывание, цепочка `prev_sha16 → entry_sha16`, проверка `verify` |
| Журнал квитанций | `src/receipts.py::append_journal`, `verify_journal` | только дописывание, цепочка `prev → sha16`, `fsync`; строка без инициатора, проверяющей модели и подтверждения человека не пишется (`JournalError`) |
| Квитанции и отчёты | `src/receipts.py::build`, `src/kpp.py::build_receipt`, `src/daily_report.py` | поля из белого списка, коды из закрытого списка; путь, URL, IP/MAC, id чата, токен, текст исключения в тексте — отказ сборки (`ReceiptError`) |
| Журнал происхождения файлов КПП | `src/kpp.py::read_returned`, `returned_checked`, `data16_of` | `kpp_returned.json` в папке блока записывает только `after_step`; файл вне журнала, названный «как отчёт», хэшируется как вход; шаг не может подложить журнал. Тесты: `src/test_b40_kpp_data.py::test_b40_low10_liar_step_cannot_write_the_journal_of_origin`, `src/test_b42_kpp_p1h.py::test_b42_p1h_liar_h1_no_journal_at_the_card_forged_in_the_copy_is_red` |
| Целостность патчей | `src/integrity_manifest.py`, `src/patch_applier.py` | перед применением патча сверяется `security_tools/manifest.sha256`; файлы манифеста и сам манифест патч не меняет |
| Тесты без секретов и сети | `src/conftest.py` | временный `AI_BASE_DIR`, токен `test-token-not-real`, пустой `ADMIN_USER_IDS` |

## 3. Защиты CI (`.github/workflows/pytest.yml`)

- Токен только на чтение: `permissions: contents: read` на весь файл; `persist-credentials: false` у checkout.
- Все `uses:` закреплены полным SHA с тегом в комментарии; `src/test_ci_gate.py::test_every_uses_is_pinned_to_a_full_sha_with_tag_comment`
  ожидает ровно 11 таких строк (3 × 2 в джобах pytest + 5 в `control-map`).
- Весь workflow закреплён: `.github/workflow_baseline.txt` хранит sha256 каждого файла `.github/workflows/`, а
  `src/workflow_guard.py` проверяет закрепление, структуру джобов и шагов и запрет проглатывания кода выхода
  (`continue-on-error`, `|| true`, `exit 0`, `set +e` и др.); сторож вызывается из `tools/weakening_guard.py` (`WORKFLOW_GUARD`).
- Сторож ослабления тестов `tools/weakening_guard.py --base auto --collect`: база — ОПУБЛИКОВАННЫЙ коммит
  (`git merge-base HEAD origin/oko-live`, checkout с `fetch-depth: 0`), а не `HEAD~1`; нет базы — красный. Находки:
  удалённый тест (и собранный node ID), исчезнувшее значение parametrize, меньше проверок (`assert` с константой
  проверкой не считается), новый skip / xfail, шире допуск. Охраняемая зона (`src/weakening_guard.py::GUARDED_FILES`,
  `GUARDED_PREFIXES`: любой `conftest.py`, файлы конфигурации pytest и зависимостей, `docs/control_map.csv`, `.github/workflows/`,
  весь `tools/`, `security_tools/`, модули сторожей, согласий и шлюза Σ, файл порогов шлюза `config/sigma_params.json`) — любая правка, исчезнувший из карты тест,
  новый `known_gap`, падение PASS в `docs/CONTROL_MAP.md`, изменённое тело теста карты (`src/map_body_guard.py`) — красные.
- Красная находка разрешается только строкой в `.github/consent_allow.txt`
  (`<ключ> | <причина> | <YYYY-MM-DD> | <код согласия> | <entry_sha16>`), которая НОВА относительно базы и имеет печать Ed25519 в
  `.github/consent_sig.txt`: подпись проверяется открытым ключом БАЗЫ (`.github/consent_pub.txt`; нет ключа в базе — ключом
  снимка, первый блок с печатями), печать привязана к версии файла (blob), в дельте один блок, `issued_at` не старше 7 суток по
  часам проверяющего, `entry_sha16` одноразовый (`.github/consent_used.txt`, только дописывание). Старая строка базы ничего не
  разрешает (`stale_allow`). Устаревшие файлы `test_weakening_allow.txt` и `guarded_change_allow.txt` сторож не читает.
  Модули: `src/consent_sig.py::check_delta`, `tools/weakening_guard.py::signature_problems`.
- Якорь ключа: шаг сторожа с кодом снимка получает `--key-anchor "${{ vars.CONSENT_KEY_FP }}"` (переменная репозитория вне
  снимка); отпечаток (sha256 32 байт ключа) базы и снимка обязан совпасть, пусто или другой ключ — красный
  (`consent_sig.py::anchor_problems`, `tools/weakening_guard.py::anchor_problems`). Шаг с кодом опубликованной базы флаг не передаёт.
- Что проверяет CI в строке согласия — честно: подпись, свежесть, версию и одноразовость; журнала согласий в CI нет. Сверка
  записи журнала с самой строкой — на ПК перед пушем (`tools/consent_lines.py::entry_problem`).
- Сторож запускается дважды: кодом снимка и кодом ОПУБЛИКОВАННОЙ БАЗЫ (`git show <merge-base>:...`), поэтому правка сторожа не
  может разрешить сама себя и действует со следующего снимка. Мутационный smoke `tools/guard_mutation_smoke.py` (известные
  порчи красной зоны обязаны дать находку) и `tools/impl_mutation_smoke.py` (порча реализации красной зоны обязана уронить
  подтверждающие тесты) — иначе красный джоб.
- Сторож живых часов в тестах — `src/clock_guard.py`, тест `src/test_clock_guard_b30.py`, исключения —
  `.github/live_clock_allow.txt`.
- Пропуски и xfail сверяются со списками: `.github/known_skips.txt` (14), `.github/known_skips_linux.txt` (17),
  `.github/known_xfail.txt` (21); лишний или пропавший — красный джоб.
- Job `control-map`: карта по JUnit обеих платформ и свежесть `docs/CONTROL_MAP.md`; код выхода верификатора — код шага.
  `src/test_ci_gate.py::_control_map_job_problems` сверяет job ЦЕЛИКОМ с эталоном (sha256 нормализованного блока), любое
  `if:` у job и его шагов, кроме `always()`, — находка; `test_liar_control_map_job_spoiled_is_caught` проверяет порчи job.

## 4. Статус инвариантов

По `docs/CONTROL_MAP.md` (карта сгенерирована на `7d867a0`, а не на `81fa3e9`): 23 инварианта, красная зона — 16, рабочая — 7;
доказательства: behavior 17 · integration 5 · manual 1; с `known_gap` — 14. Статус по JUnit обеих платформ: PASS 9 · GAP 13 ·
MANUAL 1 · FAIL 0; коды ядра (`docs/kernel_codes.txt` против реестра `src/governor.py`) — PASS, их 15. Прогон CI на
`81fa3e9` (ветка `ci/81fa3e91494f`, run 50037202407): `pytest-windows`, `pytest-linux` и `control-map` — success;
аннотация `both_platforms=yes EXIT=0`. Тесты B43 в фикстуру карты ещё не входят (`known_gap` INV-22). Карта не сверена
независимо: внешней сверки этой версии не было (шапка `docs/CONTROL_MAP.md`).

## 5. Честные пробелы

| пробел | опора |
|---|---|
| Весь ввод проходит через серверы Telegram раньше любых локальных фильтров. | `docs/SECURITY_AND_DATA.md`, раздел 2 |
| Судья — та же малая модель; противоречие между далёкими кусками длинного ответа не видно. | `src/governor.py`, `docs/SECURITY_AND_DATA.md` |
| Потолок громкости 15 действует только для знаковых команд; «громче» и «громкость 20» им не ограничены. | INV-19, known_gap в `docs/control_map.csv`; `src/tv_commands.py::SIGN_VOLUME_MAX` |
| Без `OKO_SIGMA_SHADOW=1` и `OKO_SIGMA_LIVE=1` вердикт Σ не считается и не пишется вовсе; INV-10 говорит «только считается и пишется в журнал». | `src/tv_bot_handler.py::_execute`, `shadow_enabled` |
| Сбой маршрутизатора отдаёт текст модели (fail-open к модели, не к устройству). | `src/bot.py::_route_reply`, `ROUTE_ERROR` |
| Мимо судьи идёт только служебный маркер целиком. Режим ТОЛК — через `role_guard` и судью «только блокировка» (ответ модели; код ТОЛК — без модели). Повтор `CJK_GUARD` — через судью. | `src/governor.py::AgentGovernor._cjk_guard`, `src/bot.py::_talk_judge`, `src/sandbox_talk.py`, `docs/ARCHITECTURE.md` §3 |
| Ключ согласий (`.github/consent_pub.txt`) лежит в самом срезе; его отпечаток сверяется с переменной репозитория `CONSENT_KEY_FP`, но только в шаге сторожа с кодом снимка, не в шаге с кодом опубликованной базы. Смена ключа при заданном якоре красная: сверяются ключи и базы, и снимка. | `src/consent_sig.py::anchor_problems`, `tools/weakening_guard.py` (`CONSENT_KEY_ANCHOR not_requested`), `.github/workflows/pytest.yml` |
| Печать согласия проверяется в CI, но журнала согласий в CI нет: соответствие записи журнала строке проверяется только на ПК. | `src/consent_sig.py::check_delta`, `tools/consent_lines.py::entry_problem` |
| Печать ставит только живой обработчик (у `tools/consent_sign.py` нет команды подписи), но секретный ключ печати — файл в папке секретов на ПК (`consent_handler.load_secret`, `secrets_paths.secret_path`): папка закрыта для других учётных записей, а процесс под той же учётной записью, что и бот, может прочитать файл (по коду, без теста). | `src/consent_handler.py::load_secret`, `src/secrets_paths.py` |
| Пакет `/consent red` и пакет `/consent all` различаются составом: в `red` попадает `guarded_change`, путь под `.github/`, путь из `RED_PATHS` или из охраняемой зоны сторожа; прочие находки карты (например `map_test_body_changed`, `early_exit`, `map_import_changed` с путём вне зоны) приходят в `/consent all` с короткой карточкой. | `src/consent_bot.py::is_red`; тест: `src/test_b40_kpp_data.py::test_b40_low11_unguarded_paths_stay_ordinary` |
| Память: «ход устройства» определяется словарём просьб по вводу (`router.device_request`) и закрытым списком продолжений (`router.continuation`) в пределах 120 с; в ходе устройства ответ мозга пишется в память с меткой `[без исполнения…]`. Просьбы вне словаря метки не получают. | `src/router.py::device_request`, `continuation`, `device_offer`, `src/bot.py::_device_turn`, `src/test_b36_j2_memory.py` |
| Рабочая копия КПП закрыта для других учётных записей, но процесс под той же учётной записью, что и бот, может добавить в неё файл. КПП обнаруживает по итогам шага чужой НЕ-файл данных, ссылку, а также изменение или удаление файла пакета и входа карточки: RED `pkg_changed`, в папку блока ничего не возвращается (тесты: `src/test_b39_kpp_tray.py::test_b39_p1e_liar_non_data_outside_the_tray_is_still_red`, `src/test_b41_kpp_p1g.py::test_b41_p1g_liar_g5_input_swapped_in_the_copy_after_the_check_is_red_and_not_returned`). Новый файл данных (`kpp.DATA_EXT`: `.txt .log .json .jsonl .md .csv .flag .xml`) вне `out/` КПП не отличает от вывода шага: шаг может его прочитать, итог GREEN, файл возвращается в папку блока и записывается в журнал происхождения (тест, что шаг так возвращает свой отчёт: `src/test_b41_kpp_p1g.py::test_b41_p1g_new_report_still_comes_back_and_is_journaled`; подбрасывание такого файла чужим процессом подтверждено прогоном вне репозитория, теста нет). Отчёт, возвращённый раньше без изменений, шаг может переписать: он не входит ни в хэш данных, ни в удержание (`kpp.copy_hold_paths`). | `src/kpp.py::make_run_copy`, `after_step`, `input_changed`, `copy_hold_paths` |
| Удержание копии от записи на время шага работает только на Windows (`CreateFileW`, `FILE_SHARE_READ`). Вне Windows подмена входа и возврат её обратно во время шага не видны, итог GREEN; в живой системе КПП работает на Windows. | `src/kpp.py::PackageHold`; тест: `src/test_b43_kpp_p1i.py::test_b43_p1i_liar_i1_platform_swap_and_restore_during_the_step` (ветка не-Windows) |
| Хэш входных данных КПП (`data_sha16`) не включает служебные файлы самого КПП (точные формы `REQUEST_B<NN>_<ДЕЙСТВИЕ>.json`, `kpp_*_<n>.log`, `started_*_<n>.flag`, `PROGRESS_b<NN>.md`) и файлы, которые КПП вернул из копии и которые не менялись; остальные файлы данных, в том числе «похожие на отчёт», хэшируются. Отчёты, которые шаги пишут сами под другими именами, возвращаются и попадают в журнал происхождения. | `src/kpp.py::data_sha16`, `data16_of`, `is_report_name`; тест: `src/test_b41_kpp_p1g.py::test_b41_low10a_names_that_only_look_like_service_files_are_inputs` |
| Песочница — не граница безопасности: диск и сеть дочернему процессу доступны; в живых службах не используется. | INV-21, known_gap |
| Порядок «правила раньше модели» в `bot.py` для всех видов сообщений подтверждён только чтением исходника. | INV-02, known_gap |
| SHA снимка, на котором сгенерирована карта, только в артефакте `control-map`; артефакт хранится 7 дней (`retention-days: 7`). | `docs/CONTROL_MAP.md`, `.github/workflows/pytest.yml` |
| Фикстура `src/control_map_junit/` снята инструментом `tools/extract_map_junit.py` с настоящих отчётов прогона CI на `7d867a0` (run 49570516332), не на `81fa3e9`; тестов B43 в ней нет. Сверку по отчётам текущего прогона делает job `control-map`. | `src/control_map_junit/linux.xml`, `tools/extract_map_junit.py`; тест: `src/test_b41_extract_map_junit.py::test_b41_d1_repo_fixture_comes_from_the_extractor_of_one_run` |
| Удаление документа из базы знаний оставляет резервную копию базы. | `docs/SECURITY_AND_DATA.md`, раздел 2 |
| У журналов `ratings.jsonl`, `net/journal.jsonl` и `amb_music.log` читателей в коде нет. | `docs/ARCHITECTURE.md` §10 |
