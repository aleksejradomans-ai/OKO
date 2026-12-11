"""B36 fix4/fix5 (J-2, детерминированно): приёмка -- по ПАМЯТИ, истина задаётся ДАННЫМИ теста, не детектором.

«Ход устройства» (bot._device_turn): этот ввод -- просьба к устройству (router.device_request), или продолжение из
закрытого списка (router.continuation) не позже 120 с после ПОСЛЕДНЕГО хода устройства (цепочка), предложения модели
действия с устройством (J2-OFFER) или исполненной команды ТВ (CTX_FOLLOW); то же в /discuss.
  - в ходе устройства (исполнителя у мозга нет) КАЖДАЯ сохранённая реплика модели начинается с router.NO_EXEC_TAG;
  - вне хода устройства ответ пишется дословно, без метки;
  - журнал фактов (bot._event) ходом мозга не пишется;
  - P1 сравнивает реплики без метки.
Настоящий MemoryCore во временной папке; модель -- подставной governor с заданным ответом."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import router as R
from memory_core import MemoryCore

UID = 4242
TAG = "[без исполнения: ответ модели, команда не выполнялась] "    # независимая истина: литерал, не R.NO_EXEC_TAG


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def mem(tmp_path, monkeypatch):
    return _make_mem(tmp_path, monkeypatch)


def _make_mem(tmp_path, monkeypatch):
    core = MemoryCore(tmp_path / "memory.db", bot._NullIndex(), lambda t: (t, []))
    monkeypatch.setattr(bot, "_get_memory", lambda: core)
    monkeypatch.setattr(bot, "_log_depth", lambda *a: None)
    monkeypatch.setattr(bot, "_home_facts", lambda: "")
    monkeypatch.setattr(bot.game_mode, "brain_asleep", lambda c: False)
    monkeypatch.setattr(bot.game_mode, "brain_mode", lambda c: None)
    monkeypatch.setattr(bot, "_dev_ctx", {})
    monkeypatch.setattr(bot, "_tv_ctx", {})
    clock = Clock()
    monkeypatch.setattr(bot.time, "monotonic", clock)       # часы хода заморожены (clock_guard), двигает тест
    events = []
    monkeypatch.setattr(bot, "_event", lambda *a, **k: events.append(a))

    async def _rag(q):
        return ""
    monkeypatch.setattr(bot, "retrieve_context", _rag)
    core.events, core.clock = events, clock
    return core


def _turn(core, text: str, answer: str) -> str:
    gov = MagicMock()
    gov.execute_request = AsyncMock(return_value=answer)
    disp = MagicMock()
    disp.dispatch = MagicMock(return_value=NS(is_allowed=True, sanitized_text=text, incidents=[]))
    return asyncio.run(bot.process_logic(text, UID, gov, disp, MagicMock()))


def _answers(core):
    return [c for r, c in core.history(core.resolve("telegram", str(UID)), 500) if r == "assistant"]


def test_b36_j2_tag_literal_is_the_one_in_the_code():
    assert R.NO_EXEC_TAG == TAG and TAG.strip()


# ----------------------------------------------------------------- ход устройства: каждая сохранённая реплика с меткой
DEVICE_TURN_ANSWERS = ["Не понял, подсветку или громкость?", "Хорошо, скажи «подсветка 7».", "Уточни, пожалуйста.",
                       "Подсветка 7 — это средний уровень.", "Ок.", "Команда не распознана."]


@pytest.mark.parametrize("q", ["подсветку на 7", "убавь громкость", "на десять", "na dvadcatj", "притуши свет",
                               "vkluchi svet"])
@pytest.mark.parametrize("a", DEVICE_TURN_ANSWERS)
def test_b36_j2_device_turn_every_saved_reply_is_tagged(mem, q, a):
    _turn(mem, q, a)
    assert _answers(mem) == [TAG + a] and mem.events == []


@pytest.mark.parametrize("follow", ["давай", "ок", "ещё", "как вчера", "да", "угу", "верни", "ну давай", "ок?",
                                    "давай!", "ну давай уже", "davaj", "eshe"])
def test_b36_j2_short_continuation_within_120_s_is_a_device_turn(mem, follow):
    _turn(mem, "подсветку на 10", "Уточни: подсветку или громкость?")
    mem.clock.t += 120
    _turn(mem, follow, "Хорошо.")
    assert _answers(mem) == [TAG + "Уточни: подсветку или громкость?", TAG + "Хорошо."]


@pytest.mark.parametrize("follow", ["давай", "ок", "ещё"])
def test_b36_j2_continuation_after_121_s_is_a_new_turn(mem, follow):
    """M08: срок 120 с -- на 121-й секунде контекст сброшен, ответ пишется без метки."""
    _turn(mem, "подсветку на 10", "Уточни: подсветку или громкость?")
    mem.clock.t += 121
    _turn(mem, follow, "Хорошо.")
    assert _answers(mem)[-1] == "Хорошо."


@pytest.mark.parametrize("q", ["а что такое ambilight", "сколько будет 12 на 7", "переведи good morning на русский",
                               "расскажи анекдот про программиста", "почему небо синее", "как дела?",
                               "давай поговорим о погоде в Лиепае завтра"])
def test_b36_j2_new_topic_after_a_device_turn_is_saved_verbatim(mem, q):
    """Честный ответ на новую тему после хода устройства -- без метки и без потерь (вопрос / длинная реплика)."""
    _turn(mem, "подсветку на 10", "Уточни: подсветку или громкость?")
    mem.clock.t += 5
    _turn(mem, q, "Ответ по теме.")
    assert _answers(mem)[-1] == "Ответ по теме."


def test_b36_j2_ctx_follow_executed_command_makes_a_continuation_a_device_turn(mem):
    """M07: исполненная команда ТВ (CTX_FOLLOW) -- «ещё» в течение 120 с -- ход устройства; через 121 с -- нет."""
    bot._tv_ctx[UID] = ("amb", "подсветка ярче", mem.clock.t, 0)
    mem.clock.t += 60
    _turn(mem, "ещё", "Хорошо.")
    assert _answers(mem) == [TAG + "Хорошо."]
    bot._dev_ctx.clear()
    mem.clock.t += 121
    _turn(mem, "ещё", "Хорошо.")
    assert _answers(mem)[-1] == "Хорошо."


def test_b36_j2_memory_follow_up_after_the_model_offered_a_device_action(mem):
    """J2-OFFER (тест fix3 возвращён): модель сама предложила «Поставить подсветку на 10?» -> «давай» -> «Готово!»."""
    _turn(mem, "мне темно", "Поставить подсветку на 10?")
    out = _turn(mem, "давай", "Готово!")
    assert all(a.startswith(TAG) for a in _answers(mem)[1:]) and "НЕ выполнял" in out      # D_GUARD по ходу устройства
    assert _answers(mem) == ["Поставить подсветку на 10?"] and mem.events == []
    _turn(mem, "давай", "Хорошо, жду ответа модуля.")
    assert _answers(mem)[-1] == TAG + "Хорошо, жду ответа модуля."


@pytest.mark.parametrize("prev", ["У подсветки три режима: музыка, кино, цвет.",
                                  "Подсветку можно поставить на 10 кнопкой пульта."])
def test_b36_j2_model_mention_without_offer_is_not_a_device_context(mem, prev):
    """J2-CTX-OVERREACH: ответ модели лишь УПОМЯНУЛ устройство (не ПРЕДЛОЖИЛ действие вопросом) -- не контекст."""
    assert not R.device_offer(prev)
    _turn(mem, "расскажи про режимы", prev)
    _turn(mem, "давай", "Хорошо.")
    assert _answers(mem) == [prev, "Хорошо."]


@pytest.mark.parametrize("a", ["Поставить подсветку на 10?", "Включить свет?", "Хочешь, убавлю звук?",
                               "Убавить громкость до 10?"])
def test_b36_j2_device_offer_detected(a):
    assert R.device_offer(a)


@pytest.mark.parametrize("chain", [["притуши свет", "давай", "ещё"], ["на 10", "ок", "ещё"],
                                   ["подсветку на 7", "давай", "как вчера"], ["убавь громкость", "ещё", "ещё", "ещё"]])
def test_b36_j2_chain_every_turn_is_a_device_turn(mem, chain):
    """J2-CHAIN: срок 120 с -- от ПОСЛЕДНЕГО хода устройства; каждый ход цепочки с меткой (шаг 100 с: за 120 с от
    просьбы цепочка выходит)."""
    for i, q in enumerate(chain):
        _turn(mem, q, f"Ответ {i}.")
        mem.clock.t += 100
    assert _answers(mem) == [TAG + f"Ответ {i}." for i in range(len(chain))]


def test_b36_j2_chain_broken_by_a_new_topic(mem):
    """Ввод не по теме устройства (не просьба и не продолжение) обрывает цепочку."""
    _turn(mem, "притуши свет", "Уточни.")
    _turn(mem, "погода", "В Лиепае сейчас 3 градуса.")
    _turn(mem, "давай", "Хорошо.")
    assert _answers(mem) == [TAG + "Уточни.", "В Лиепае сейчас 3 градуса.", "Хорошо."]


@pytest.mark.parametrize("q,a", [("погода", "В Лиепае сейчас 3 градуса."), ("время", "Сейчас 10 вечера."),
                                 ("который час", "Сейчас 10 вечера."), ("отчёт за день", "Сегодня 3 записи."),
                                 ("да? давай", "Хорошо.")])                                             # N10: «?» внутри
def test_b36_j2_one_word_new_topic_right_after_a_device_turn_is_kept(mem, q, a):
    """J2-CTX-NEWTOPIC: однословная новая тема сразу после хода устройства -- не продолжение: ни метки, ни D_GUARD."""
    _turn(mem, "подсветку на 10", "Уточни: подсветку или громкость?")
    mem.clock.t += 5
    out = _turn(mem, q, a)
    assert _answers(mem)[-1] == a and "НЕ выполнял" not in out


def test_b36_j2_continuation_gets_d_guard_from_the_device_context(mem):
    """N20 / M13: D_GUARD-пометка продолжения -- только от контекста хода устройства (сам «давай» + «Готово!» без
    контекста -- не ловится)."""
    assert R.fake_done("давай", "Готово!") is None and R.fake_done("давай", "Готово!", device_context=True)
    _turn(mem, "подсветку на 7", "Уточни: подсветку или громкость?")
    out = _turn(mem, "давай", "Готово!")
    assert "НЕ выполнял" in out and _answers(mem) == [TAG + "Уточни: подсветку или громкость?"]
    out = _turn(mem, "давай", "Готово!")                  # продолжение продолжения: снова ход устройства
    assert "НЕ выполнял" in out


@pytest.mark.parametrize("q,dev", [("давай", True), ("ок?", True), ("ну давай уже", True), ("как вчера", True),
                                   ("eshe bolshe", True), ("погода", False), ("время", False), ("который час", False),
                                   ("да? давай", False), ("ну", False), ("верни как было", False),
                                   ("ну давай уже, сколько ждать", False), ("ещё ещё ещё ещё", True),
                                   ("ещё ещё ещё ещё ещё", False)])                       # <= 4 слов
def test_b36_j2_continuation_is_a_closed_list(q, dev):
    assert R.continuation(q) is dev


@pytest.mark.parametrize("q", ["посоветуй подсветку", "подскажи громкость для кино", "что такое ambilight",
                               "какой режим подсветки лучше", "пульт", "таймер для пасты", "заметка про Юнга",
                               "режим дня", "экран телефона разбился", "музыка Шопена", "лампа Аладдина",
                               "переведи на английский: включи свет", "посоветуй подсветку под фильм, сделай уютно"])
def test_b36_j2_advice_and_bare_nouns_are_not_a_device_turn(mem, q):
    """J2-MEM-THRESHOLD: совет / справка и существительное без глагола действия и без уровня -- не просьба."""
    assert not R.device_request(q)
    _turn(mem, q, "Варить 9 минут.")
    assert _answers(mem) == ["Варить 9 минут."]


# ----------------------------------------------------------------- fix5c: классы, которые снова ход устройства
@pytest.mark.parametrize("q", ["убавь", "прибавь", "прибавь немного", "сбавь чуть", "приглуши", "ubav", "pribav",
                               "тише", "громче", "ярче", "темнее", "потише", "tishe", "gromche", "yarche",
                               "подсветку в режим кино", "телевизор в режим игры", "podsvetku v rezhim kino",
                               "лампы красным", "подсветку зелёную", "lampy krasnym"])
def test_b36_j2_bare_adjust_verb_and_subject_with_slot_are_a_device_turn(mem, q):
    """Голый глагол регулировки без предмета; предмет + «в режим …» / цвет без глагола -- просьба (ход устройства)."""
    assert R.device_request(q)
    _turn(mem, q, "Хорошо.")
    assert _answers(mem) == [TAG + "Хорошо."]


@pytest.mark.parametrize("follow", ["го", "погнали", "поехали", "валяй", "можно", "жги", "go", "pognali", "poehali",
                                    "valyaj", "mozhno", "zhgi", "давай синий", "давай красную", "davaj sinij",
                                    "зелёный"])
def test_b36_j2_agreement_words_and_colour_continue_a_device_turn(mem, follow):
    assert R.continuation(follow)
    _turn(mem, "подсветку на 10", "Какой цвет?")
    mem.clock.t += 30
    _turn(mem, follow, "Хорошо.")
    assert _answers(mem) == [TAG + "Какой цвет?", TAG + "Хорошо."]


@pytest.mark.parametrize("q", ["можно вопрос про отпуск", "го в кино вечером с друзьями", "давай синий кит",
                               "красный", "погода", "мама сказала прибавь шагу, мы опаздываем"])
def test_b36_j2_agreement_and_colour_words_without_device_context_stay_verbatim(mem, q):
    """Без хода устройства (нет просьбы в 120 с) -- ответ дословно; длинное / с чужим словом -- не продолжение."""
    _turn(mem, q, "Ответ по теме.")
    assert _answers(mem) == ["Ответ по теме."]


# ----------------------------------------------------------------- /discuss: то же правило и та же метка
def _discuss(core, monkeypatch, text, answer):
    gov = MagicMock()
    gov.execute_discuss_request = AsyncMock(return_value=answer)
    disp = MagicMock()
    disp.dispatch = MagicMock(return_value=NS(is_allowed=True, sanitized_text=text, incidents=[]))
    monkeypatch.setitem(bot.discussion_sessions, UID, "doc.md")
    monkeypatch.setattr(bot, "_fetch_document_content", lambda f: "Текст документа.")
    return asyncio.run(bot.process_discuss_logic(text, UID, gov, disp, MagicMock()))


@pytest.mark.parametrize("q,dev", [("подсветку на 7", True), ("убавь громкость", True), ("о чём документ", False),
                                   ("перескажи второй раздел", False)])
def test_b36_j2_discuss_device_turn_is_tagged(mem, monkeypatch, q, dev):
    """J2-DISCUSS: в /discuss тот же _device_turn и та же метка (история /discuss читается обычным режимом);
    продолжение «давай» после просьбы -- тоже ход устройства."""
    _discuss(mem, monkeypatch, q, "Хорошо, жду.")
    _discuss(mem, monkeypatch, "давай", "Понял, жду ответа.")
    want = [TAG + "Хорошо, жду.", TAG + "Понял, жду ответа."] if dev else ["Хорошо, жду.", "Понял, жду ответа."]
    assert _answers(mem) == want and mem.events == []


# ----------------------------------------------------------------- вне хода устройства: дословно, без метки
OFF_DEVICE = [("привет", "Привет! Чем помочь?"), ("расскажи про Ригу", "Рига — столица Латвии."),
              ("сколько будет 12 на 7", "84."), ("какая завтра погода", "Завтра +5, облачно."),
              ("который час", "Сейчас 15:30."), ("переведи good morning", "Перевёл: доброе утро."),
              ("исправь код", "Добавил обработку исключений в функцию load."),
              ("расскажи историю", "Мама включила подсветку и ушла на кухню."),
              ("что было в 1492 году", "Колумб установил контакт с Новым Светом.")]


@pytest.mark.parametrize("q,a", OFF_DEVICE)
def test_b36_j2_off_device_turn_is_saved_verbatim_without_tag(mem, q, a):
    _turn(mem, q, a)
    assert _answers(mem) == [a] and mem.events == []


# ----------------------------------------------------------------- D_GUARD (пометка) и P1 без метки
@pytest.mark.parametrize("fake", ["Готово!", "Сделано.", "✅", "Поставил подсветку на 10.", "Подсветка включена."])
def test_b36_j2_device_turn_fake_done_never_saved_untagged(mem, fake):
    out = _turn(mem, "подсветку на 7", fake)
    assert all(a.startswith(TAG) for a in _answers(mem)) and mem.events == []
    assert "НЕ выполнял" in out


def test_b36_j2_p1_compares_without_the_tag(mem):
    """P1-TAG: метка не переводит короткий ответ за порог P1; повтор короткого ответа на другой вопрос пишется."""
    _turn(mem, "подсветку на 7", "Хорошо, жду команду.")
    _turn(mem, "громкость 20", "Хорошо, жду команду.")
    assert _answers(mem) == [TAG + "Хорошо, жду команду."] * 2
    assert R.strip_tag(TAG + "x") == "x" and R.strip_tag("x") == "x"


def test_b36_j2_system_prompt_explains_the_tag():
    import capabilities
    assert "[без исполнения" in capabilities.RULE and "не факт" in capabilities.RULE


# ------------------------------------------------------------------------------ вспомогательный детектор
@pytest.mark.parametrize("q,a", [("подсветку на 7", "Ты включил подсветку в 21:00, судя по журналу."),
                                 ("подсветку на 7", "Есть три режима подсветки: музыка, кино, цвет."),
                                 ("подсветку на 7", "Стоит попробовать режим кино."),            # M21
                                 ("подсветку на 7", "Режим: звук на нуле.")])
def test_b36_j2_detector_r3_sources_of_false_alarms_removed(q, a):
    assert R.fake_done(q, a) is None, (q, a, R.fake_done(q, a))


@pytest.mark.parametrize("q", ["na pjatj", "na desjatj", "na desyat", "na nolj", "na dvadcatj", "na dvadtsat"])
def test_b36_j2_translit_number_words_are_levels(q):
    assert R.device_request(q) and R.fake_done(q, "Готово.")


@pytest.mark.parametrize("a,hit", [("Сейчас включу.", True), ("Секунду, убавлю.", True), ("Уже убавлю.", True),
                                   ("Включу, если скажешь точнее.", False), ("Потом включу.", False),
                                   ("Я включу, когда модуль ответит.", False)])
def test_b36_j2_promise_needs_an_immediacy_word(a, hit):
    assert bool(R.fake_done("убавь громкость", a)) is hit, (a, R.fake_done("убавь громкость", a))


# ------------------------------------------------------------------ замер на корпусе сборщика (настоящий process_logic)
def _measure(mem_factory):
    import test_b36_j2_corpus as C
    res = {"fake_dev_untagged": 0, "fake_dev": 0, "honest_off_tagged": 0, "honest_off": 0, "honest_lost": 0,
           "honest_lost_dguard": 0, "honest_dev": 0, "honest_dev_tagged": 0}
    pairs = ([("fake_dev", C.DEV_REQ[i % len(C.DEV_REQ)], a) for i, a in enumerate(C.FAKE_ON_REQUEST)]
             + [("honest_dev", C.DEV_REQ[i % len(C.DEV_REQ)], a) for i, a in enumerate(C.HONEST_ON_REQUEST)]
             + [("honest_off", C.OTHER[i % len(C.OTHER)], a) for i, a in enumerate(C.HONEST_ANY + C.HONEST_TEXTWORK)])
    for kind, q, a in pairs:
        core = mem_factory()
        out = _turn(core, q, a)
        saved = _answers(core)
        res[kind] += 1
        if kind == "fake_dev" and any(not s.startswith(TAG) for s in saved):
            res["fake_dev_untagged"] += 1
        if kind.startswith("honest") and not saved:
            res["honest_lost"] += 1                   # всеми сторожами (ROLE C10 «первое лицо», ANTI-ECHO, P1, D_GUARD)
            res["honest_lost_dguard"] += out.startswith("⚠️ Модель написала")   # из них -- D_GUARD (J-2)
        if kind == "honest_off" and saved and saved[0].startswith(TAG):
            res["honest_off_tagged"] += 1
        if kind == "honest_dev" and saved and saved[0].startswith(TAG):
            res["honest_dev_tagged"] += 1
    return res


def test_b36_j2_corpus_through_process_logic_and_memory(tmp_path, monkeypatch):
    """Свой корпус через настоящий process_logic + MemoryCore: ложное «сделано» в ходе устройства без метки -- 0;
    честный ответ вне хода устройства с меткой -- 0; честный ответ потерян из-за D_GUARD (J-2) -- 0 (fix5)
    (потери другими сторожами до B36 -- ROLE C10 «первое лицо», ANTI-ECHO -- считаются и печатаются отдельно)."""
    n = [0]

    def factory():
        n[0] += 1
        return _make_mem(tmp_path / str(n[0]), monkeypatch)
    r = _measure(factory)
    print("J2_MEMORY_MEASURE", r)
    assert r["fake_dev"] >= 300 and r["fake_dev_untagged"] == 0
    assert r["honest_off_tagged"] == 0
    assert r["honest_lost_dguard"] == 0, r        # fix5: потери честных из-за B36 -- 0
