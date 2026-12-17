# Предохранители: журнал согласий, подписи согласий, сторожа тестов, карты и workflow, сторож живых часов

Сверено с кодом на `81fa3e9` (B43). Пометка «тест: …» — тест, который падает при нарушении утверждения; «по коду, без теста» —
утверждение подтверждено чтением кода, теста на этот случай в репозитории нет.

## Журнал согласий (`src/consent.py`, `tools/consent.py`)
- Решения владельца ([1] / [0]) — машинные строки в отдельной базе `data/state/consent.db` (переменная
  `OKO_CONSENT_DB`): время ответа, источник (`telegram` / `chat` / `window`), id вопроса, ответ, sha16 формулировки
  вопроса (сам текст не хранится), короткий код вопроса, связь с задачей (`B30`), происхождение (`live` / `retro_summary`).
- Отдельная база, а не таблица метрик: разрешение на действие — не метрика; только дописывание, своя копия и права.
- Цепочка `prev_sha16 → entry_sha16`: правка или удаление строки задним числом видны в `verify`.
- `verify --require-task T --require-code C`: GO (код 0) только при целой цепочке и последней записи (T, C) с ответом 1;
  иначе ASK (код 3) — блок не действует.

## Сторож ослабления тестов (`tools/weakening_guard.py`, шаг CI)
- Снимок сравнивается с опубликованной базой (`--base auto` = `git merge-base HEAD origin/oko-live`, checkout с
  `fetch-depth: 0`; базы нет — красный, без молчаливого `HEAD~1`) по AST тестовых файлов: удалённый файл,
  удалённая функция `test_*`, меньше проверок в функции, новый skip / xfail / importorskip, шире допуск
  (`pytest.approx` rel / abs, `math.isclose`, `timeout`), исчезнувшее значение `@pytest.mark.parametrize`
  (`changed_param`); с `--collect` — исчезнувший собранный node ID. `assert` с константой (`assert True`, `assert 1`,
  `assert "x"`, `assert x or True`) проверкой не считается.
- Охраняемая зона (`src/weakening_guard.py::GUARDED_FILES`, `GUARDED_PREFIXES`, `is_guarded_path`): любой `conftest.py`,
  файлы конфигурации pytest и зависимостей, `docs/control_map.csv`, `docs/INVARIANTS.md`, `config/net_direct_registry.json`,
  весь `.github/workflows/`, весь `tools/` и `security_tools/`, модули сторожей, согласий и шлюза Σ, `src/integrity_manifest.py`,
  `config/sigma_params.json` (пороги шлюза Σ; тест: `src/test_b41_sigma_pass.py::test_b41_k4_liar_weaker_threshold_is_a_red_finding`),
  `.github/consent_pub.txt`, `.github/workflow_baseline.txt` — любая правка = находка `guarded_change`; в карте ещё
  `map_test_removed`, `map_new_known_gap`, `map_pass_drop`. Ключ находки зоны несёт blob файла (`...@<blob32>`): разрешение
  действует только на эту версию.
- Разрешение находки — только строка в `.github/consent_allow.txt` с печатью (см. следующий раздел). Строка:
  `<ключ> | <причина> | <дата> | <код согласия> | <entry_sha16>`. Нет опубликованной базы, плохая строка, повтор ключа или
  `entry_sha16` — красный. Прежние файлы `.github/test_weakening_allow.txt` и `.github/guarded_change_allow.txt` сторож
  не читает (`tools/weakening_guard.py`, `WEAKENING_LEGACY_ALLOW`).
- Сторож в CI запускается дважды: кодом снимка и кодом опубликованной базы (`git show <merge-base>:...` во временную папку) —
  правка сторожа не разрешает сама себя и действует со следующего снимка.
- Мутационные проверки: `tools/guard_mutation_smoke.py` — известные порчи красной зоны обязаны дать находку;
  `tools/impl_mutation_smoke.py` — мутации реализации (потолок громкости, срок подтверждения, флаги Σ, проверка хозяина)
  обязаны уронить подтверждающие тесты, контроль без мутации — зелёный.

## Подписи согласий (`src/consent_sig.py`, `src/consent_handler.py`, `tools/weakening_guard.py --key-anchor`)
- Строка разрешения, НОВАЯ относительно базы (не байт-в-байт равная строке базы), требует печать в `.github/consent_sig.txt`:
  `<ключ> | <блок> | <issued_at> | <версия 32 hex> | <подпись 128 hex>`. Подписанное сообщение —
  `oko-consent-v2|<блок>|<issued_at>|<question_sha16>|<entry_sha16>|<версия>` (`consent_sig.py::payload`); Ed25519 по RFC 8032,
  только стандартная библиотека (`consent_sig.py::sign`, `verify`).
- Проверка (`consent_sig.py::check_delta`): подпись верна открытым ключом БАЗЫ (`.github/consent_pub.txt`; если в базе ключа нет —
  ключом снимка, это выводится как `key=snapshot_bootstrap`); версия файла в снимке совпала; в дельте один блок и он не использован
  в базе; `issued_at` не старше `TTL_DAYS = 7` по часам проверяющего и не в будущем (допуск `FUTURE_SKEW_S = 600`); `entry_sha16` не
  использован в базе и записан в `.github/consent_used.txt` (только дописывание: удаление строки — находка). Слабый ключ
  малого порядка отвергается (`small_order`).
- Печать ставит только живой обработчик в момент ответа Оператора в Telegram: запись журнала и подпись (`consent_handler.py::answer_live`,
  `answer_live_batch`); ключ предварительно подтверждается по отпечатку (`/consent key`, `consent_bot.py`). Пакеты `/consent all`
  и `/consent red` подписывают ровно показанный набор; печати пакета пишутся одной записью. В пакет `red` входят только строки,
  для которых `consent_bot.is_red` истинно: вид `guarded_change`, путь под `.github/`, путь из `RED_PATHS` или любой путь охраняемой
  зоны сторожа (`weakening_guard.is_guarded_path`); тесты: `src/test_b40_kpp_data.py::test_b40_low11_every_guarded_path_is_red_for_any_kind`,
  `…::test_b40_low11_unguarded_paths_stay_ordinary`. Находки карты вида `map_test_body_changed`, `early_exit`, `map_import_changed`
  с путём вне охраняемой зоны приходят в `/consent all` с короткой карточкой (`card_line`), карточка `red` показывает строку целиком
  (`card_full`; тест: `src/test_b39_consent_zones.py::test_b39_cb1_red_card_shows_every_line_in_full`).
- Якорь ключа: `--key-anchor <sha256 ключа>` (в CI — `${{ vars.CONSENT_KEY_FP }}`, переменная репозитория вне снимка) сверяется с ключом базы
  и ключом снимка (`consent_sig.py::anchor_problems`, `tools/weakening_guard.py::anchor_problems`); пусто, неверный формат, нет ключа
  или другой отпечаток — красный. Флаг передаёт шаг сторожа с кодом снимка; шаг с кодом опубликованной базы его не передаёт.
- Что проверяется где: CI проверяет печать, свежесть, версию и одноразовость, но журнала согласий в CI нет; соответствие записи
  журнала строке (ответ 1, ключ, `question_sha16`, код, срок) проверяет на ПК `tools/consent_lines.py::entry_problem`
  перед пушем.

## Сторож тел тестов карты (`src/map_body_guard.py`)
- Тесты из колонки `tests` файла `docs/control_map.csv` — охраняемая зона: сторож смотрит на сам подтверждающий тест
  (`map_body_guard.py::compare_map_bodies`). Находки: `map_test_body_changed` (хэш тела последнего определения теста плюс всех
  операторов модуля вне других тестов и цепочки `conftest.py` изменился), `duplicate_test` (имя теста определено на уровне
  больше одного раза), `early_exit` (в тесте строки красной зоны до первой проверки появился ранний выход: `return`, `if`,
  `try`, `with`, `skip`, `xfail`, `exit` и т. п.), `map_import_changed` (изменён, добавлен или удалён файл репозитория из замыкания импортов теста красной строки; сам по себе файл из охраняемой зоны своей находки не даёт, `tools/weakening_guard.py`, `map_body_guard.py::compare_map_imports`).
- Новый тест без базового находки не даёт; удалённый — `removed_test` / `map_test_removed`. Зона красной строки читается
  из `docs/INVARIANTS.md`; не читается — красной считается каждая строка (`map_body_guard.py::red_rows`).
- Находка разрешается только строкой согласия с печатью, как остальные находки зоны.

## Закрепление workflow (`src/workflow_guard.py`, `.github/workflow_baseline.txt`)
- Базовая линия `.github/workflow_baseline.txt`: `<sha256> <путь>` для каждого файла `.github/workflows/`. Файл с другим хэшем, файл
  без строки или строка без файла — проблема; базовая линия не список разрешений, её нельзя «разрешить» строкой согласия
  (`workflow_guard.py::check_baseline`).
- Смысловые правила (`_rules`, `check_semantics`): нет `continue-on-error`; шаг с pytest возвращает его код выхода (`PYTEST_RC`);
  нет проглатывания кода (`exit 0`, `|| true`, `|| :`, `set +e` вне разрешённой формы, `$LASTEXITCODE = 0`, `--now` и др.); между
  первым шагом pytest и шагом `Upload test reports` ни один шаг не пишет `*.xml` и не вызывает `uses:`; каждый `uses:` закреплён
  полным 40-значным SHA.
- Структура (`check_structure`, `PINS`): запуск (`push` на `ci/**`, `workflow_dispatch`), `permissions: contents: read`, набор джобов
  и шагов, `env`, `if:` и sha256 текста критичных шагов (`CRITICAL_STEPS`: pytest, сторожа, мутационные smoke, сверки списков, карта
  контроля); неизвестная разметка — проблема (fail-closed).
- Сторож вызывается из `tools/weakening_guard.py::workflow_problems` (итог — строка `WORKFLOW_GUARD problems=<n>`); реальное изменение workflow
  затрагивает три охраняемых файла (workflow, базовая линия, `workflow_guard.py`) и требует печатей согласий.

## Сторож живых часов (`src/clock_guard.py`, тест `src/test_clock_guard_b30.py`)
- Вызов `datetime.now / today / utcnow`, `date.today`, `time.time / monotonic / perf_counter` в тестовом файле без
  заморозки (monkeypatch / mock.patch целей часов, фикстура заморозки) — красный.
- Исключения — `.github/live_clock_allow.txt`: `<путь>::<функция> | <число вызовов> | <причина> | <дата>`; больше
  вызовов, чем в строке, — красный; строка без нарушения — устаревшая (красный).
