"""B35 part 4 (task_b35_FINAL sec 2 step 4): input hygiene.

B35-UNSUP (addendum1 sec 3): any media / unsupported message -> explicit text refusal, 0 getFile, chat id nowhere in
the log or the reply. Operator Q1 = [1] (02.12 12:23 CET): Telegram VOICE and the DOCUMENTS the existing handlers
accept (PDF / DOCX / XLSX intake + caption print, legacy DOC / XLS refusal) reach those handlers unchanged; every
other type (photo, video, video_note, animation, sticker, location / venue, contact, poll, dice, audio, other
documents, caption-bearing media) is still refused. Runs the REAL bot.main() (run_polling captured, Telegram API faked by ExtBot._post, every
handler wrapped) like test_b35_r1.py.
B35-TALK (addendum1 sec 6 p.1-5): relayed / quoted text is data; READ-ONLY refused at the rules journal object; quotes
<= ~250 chars; Loop Guard on the deterministic path compares the INPUT; zone label on every time; file name on every
"стр. N". Liar test of sec 6 p.5.
B35-TALK-CORPUS (addendum3 sec 1): the phrase reaches sessions.jsonl FIRST (seen by the model call itself); model
unloaded -> "записано, модель не загружена" + time with zone; write failure -> "НЕ записано: ошибка журнала"; relayed
rows tagged ЗАЯВЛЕНО; media in TOLK -> UNSUP refusal, 0 corpus lines.
In-test mutations show that each liar can turn red. Standard library + python-telegram-bot only; no network.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
from pathlib import Path

import pytest

import bot
import sandbox_talk as st


@pytest.fixture(autouse=True)
def _b36_talk_judge_passthrough(monkeypatch):
    """B36 fix1 (E1-DEFAULT): судья ТОЛК обязателен (нет судьи -> ответ не выдаётся); здесь судья не предмет проверки --
    пропускающий судья (судья ТОЛК проверяется в src/test_b36_honesty.py)."""
    import sandbox_talk as _st_b36

    async def _pass(user_text, body):
        return body, True
    monkeypatch.setattr(_st_b36, "DEFAULT_JUDGE", _pass)

OWNER = 7700770077          # distinctive digits: must never appear in the log or the reply
STRANGER = 5500550055


@pytest.fixture(autouse=True)
def _fix5_no_live_ollama(monkeypatch):
    """fix5 (selfrun on the PC: a live Ollama on 127.0.0.1:11434): once `bot` is imported, sandbox_talk.MODEL_LOADED is
    the REAL ollama_probe.model_loaded -- a TOLK turn here would read the machine (Ollama up + no model loaded = the
    turn ends "model not loaded" instead of reaching the faked model). Here Ollama never answers (= no Ollama, the
    probe says "unknown" and the turn goes to the test's model); no socket is opened. Tests of the probe itself live
    in test_b35_daily_report.py with their own fakes."""
    import ollama_probe

    def down(path, timeout):
        raise OSError("ollama: isolated by the test module")
    monkeypatch.setattr(ollama_probe, "_fetch", down)


def test_fix5_tolk_module_never_reaches_a_live_ollama(monkeypatch):
    import socket

    import bot  # noqa: F401 -- wires sandbox_talk.MODEL_LOADED to the real probe, as in the running bot
    import ollama_probe
    conns = []

    def spy(self, addr):
        conns.append(addr)
        raise ConnectionRefusedError("no network in this test")
    monkeypatch.setattr(socket.socket, "connect", spy)
    assert st.MODEL_LOADED is ollama_probe.model_loaded
    assert st.MODEL_LOADED() is None and conns == []


# ================================================================================================ harness (real main)
class _Run:
    def __init__(self):
        self.app = None
        self.api = []          # (endpoint, data)
        self.launches = []


@pytest.fixture
def run_main(monkeypatch):
    from telegram.ext import Application, ExtBot

    def build(mutant=None):
        r = _Run()

        def fake_run_polling(self, *a, **k):
            r.app = self

        async def fake_post(self, endpoint, data=None, *a, **k):
            if endpoint == "getMe":
                return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
            r.api.append((endpoint, {k: v for k, v in dict(data or {}).items() if isinstance(v, (str, int, float))}))
            return True

        monkeypatch.setattr(Application, "run_polling", fake_run_polling)
        monkeypatch.setattr(ExtBot, "_post", fake_post)
        monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
        monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
        monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
        if mutant == "no_guard":
            monkeypatch.setattr(bot, "install_unsup_guard", lambda app: None)
        elif mutant == "photo_only":
            monkeypatch.setattr(bot, "UNSUP_FILTER", bot.filters.PHOTO)
        elif mutant == "pass_all_documents":          # Q1 widened: any document passes the guard
            monkeypatch.setattr(bot, "UNSUP_FILTER", bot.UNSUP_FILTER & ~bot.filters.Document.ALL)
        elif mutant == "strict_no_pass":              # Q1 ignored: voice / PDF refused again
            monkeypatch.setattr(bot, "UNSUP_FILTER", (bot.filters.UpdateType.MESSAGES | bot.filters.UpdateType.CHANNEL_POSTS
                                                      | bot.filters.UpdateType.BUSINESS_MESSAGES) & ~bot.filters.TEXT)
        bot.main()
        assert r.app is not None
        for group, handlers in r.app.handlers.items():
            for h in handlers:
                if h.callback is bot.drop_stale_updates:
                    continue
                orig, name = h.callback, getattr(h.callback, "__name__", repr(h.callback))

                def wrap(orig=orig, name=name):
                    async def w(update, context):
                        r.launches.append(name)
                        return await orig(update, context)
                    return w
                h.callback = wrap()
        return r

    return build


def _feed(app, dicts) -> None:
    from telegram import Update

    async def go():
        await app.initialize()
        try:
            for d in dicts:
                await app.process_update(Update.de_json(d, app.bot))
        finally:
            await app.shutdown()

    asyncio.run(go())


def _now() -> int:
    return int((bot._BOOT_UTC["ts"] + dt.timedelta(seconds=5)).timestamp())


_FILE = {"file_id": "AgAD", "file_unique_id": "u1", "file_size": 10}
MEDIA = {
    "photo": {"photo": [dict(_FILE, width=10, height=10)]},
    "photo_caption": {"photo": [dict(_FILE, width=10, height=10)], "caption": "печать"},
    "document_txt": {"document": dict(_FILE, file_name="a.txt", mime_type="text/plain")},
    "document_zip_caption": {"document": dict(_FILE, file_name="a.zip", mime_type="application/zip"),
                             "caption": "печать 1-2"},
    "audio": {"audio": dict(_FILE, duration=2)},
    "video": {"video": dict(_FILE, width=1, height=1, duration=1)},
    "video_caption": {"video": dict(_FILE, width=1, height=1, duration=1), "caption": "/status"},
    "video_note": {"video_note": dict(_FILE, length=1, duration=1)},
    "animation": {"animation": dict(_FILE, width=1, height=1, duration=1)},
    "sticker": {"sticker": dict(_FILE, width=1, height=1, is_animated=False, is_video=False, type="regular")},
    "location": {"location": {"latitude": 56.5, "longitude": 21.0}},
    "venue": {"venue": {"location": {"latitude": 56.5, "longitude": 21.0}, "title": "t", "address": "a"},
              "location": {"latitude": 56.5, "longitude": 21.0}},
    "contact": {"contact": {"phone_number": "+37100000000", "first_name": "x"}},
    "dice": {"dice": {"emoji": "🎲", "value": 3}},
    "poll": {"poll": {"id": "p", "question": "q", "options": [{"text": "a", "voter_count": 0}], "total_voter_count": 0,
                      "is_closed": False, "is_anonymous": True, "type": "regular", "allows_multiple_answers": False}},
}
# Operator Q1 = [1]: these reach their EXISTING handlers (not the UNSUP guard)
PASSED = {
    "document_pdf": {"document": dict(_FILE, file_name="a.pdf", mime_type="application/pdf")},
    "document_docx": {"document": dict(_FILE, file_name="a.docx")},
    "document_caption": {"document": dict(_FILE, file_name="a.xlsx"), "caption": "печать 1-2"},
    "document_doc": {"document": dict(_FILE, file_name="a.doc")},
    "document_xls": {"document": dict(_FILE, file_name="a.xls")},
    "voice": {"voice": dict(_FILE, duration=2)},
}
PASS_HANDLER = {"voice": "handle_voice", "document_doc": "handle_legacy_office", "document_xls": "handle_legacy_office"}


def _msg(uid: int, extra: dict, user: int = OWNER, chat_type: str = "private", chat_id=None, edited=False) -> dict:
    chat = {"id": chat_id if chat_id is not None else user, "type": chat_type}
    if chat_type == "private":
        chat["first_name"] = "op"
    else:
        chat["title"] = "g"
    m = {"message_id": uid, "date": _now(), "chat": chat, "from": {"id": user, "is_bot": False, "first_name": "op"}}
    m.update(extra)
    if edited:
        m["edit_date"] = _now()
        return {"update_id": uid, "edited_message": m}
    return {"update_id": uid, "message": m}


def _endpoints(r) -> list:
    return [e for e, _d in r.api]


# ================================================================================================ B35-UNSUP
@pytest.mark.parametrize("kind", sorted(MEDIA))
def test_unsup_media_owner_gets_refusal_zero_getfile_no_other_handler(run_main, kind):
    r = run_main()
    _feed(r.app, [_msg(1, MEDIA[kind])])
    assert "getFile" not in _endpoints(r), r.api
    assert r.launches == ["refuse_unsupported"], r.launches            # no intake / print / STT / router handler
    sends = [d for e, d in r.api if e == "sendMessage"]
    assert len(sends) == 1 and sends[0]["text"] == st.T_UNSUP, r.api
    assert _endpoints(r) == ["sendMessage"]


def test_unsup_edited_media_and_caption_edit_are_refused_too(run_main):
    r = run_main()
    _feed(r.app, [_msg(2, MEDIA["photo_caption"], edited=True)])
    assert "getFile" not in _endpoints(r) and r.launches == ["refuse_unsupported"]


@pytest.mark.parametrize("kind", ["photo", "document_txt", "sticker", "contact"])
def test_unsup_stranger_and_group_get_silence_zero_api(run_main, kind):
    r = run_main()
    _feed(r.app, [_msg(3, MEDIA[kind], user=STRANGER),
                  _msg(4, MEDIA[kind], chat_type="group", chat_id=-100123),
                  _msg(5, MEDIA[kind], chat_type="supergroup", chat_id=-100124)])
    assert r.api == [] and r.launches == ["refuse_unsupported"] * 3, (r.api, r.launches)


def test_unsup_chat_id_never_in_log_or_reply(run_main, caplog):
    caplog.set_level(logging.DEBUG)
    r = run_main()
    _feed(r.app, [_msg(6, MEDIA[k]) for k in ("photo", "document_txt", "video", "location", "contact")]
          + [_msg(7, MEDIA["photo"], chat_type="group", chat_id=-100777888999)])
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    out = json.dumps([d["text"] for _e, d in r.api if "text" in d], ensure_ascii=False)   # what the Operator reads
    for secret in (str(OWNER), "100777888999", "+37100000000", "56.5"):
        assert secret not in logs, secret
        assert secret not in out, secret
    assert "[UNSUP] refused kind=photo owner=1" in logs and "[UNSUP] refused kind=photo owner=0" in logs


def test_unsup_in_tolk_same_refusal_with_marker_zero_corpus_lines(run_main):
    """Photo in TOLK -> UNSUP refusal with the TOLK marker; voice in TOLK (Q1: existing handler) -> the existing B18
    answer T_TG_VOICE (not downloaded, not recognised); 0 getFile, 0 corpus lines for both."""
    r = run_main()
    j = bot.TALK_JOURNAL
    before = j.read_bytes() if j.exists() else b""
    bot._talk.start(OWNER)
    try:
        _feed(r.app, [_msg(8, MEDIA["photo"]), _msg(9, PASSED["voice"])])
    finally:
        bot._talk.stop(OWNER)
    texts = [d["text"] for e, d in r.api if e == "sendMessage"]
    assert texts == [f"{st.MARKER}\n{st.T_UNSUP}", st.T_TG_VOICE], texts
    assert "Не распознано" not in "".join(texts) and "getFile" not in _endpoints(r)
    assert (j.read_bytes() if j.exists() else b"") == before                    # 0 corpus lines


def test_unsup_control_plain_text_and_command_pass_the_guard(run_main):
    r = run_main()
    _feed(r.app, [_msg(10, {"text": "/status", "entities": [{"type": "bot_command", "offset": 0, "length": 7}]})])
    assert "handle_status" in r.launches and "refuse_unsupported" not in r.launches


def test_unsup_guard_is_group_minus_two_right_after_the_stale_filter(run_main):
    r = run_main()
    assert sorted(r.app.handlers)[:2] == [-3, -2]
    assert [getattr(h.callback, "__name__", "") for h in r.app.handlers[-2]] == ["w", "w"]   # UNSUP first, KPP text gate
    assert isinstance(r.app.handlers[-2][0], bot.MessageHandler) and r.app.handlers[-2][0].filters is bot.UNSUP_FILTER
    src = Path(bot.__file__).read_text(encoding="utf-8-sig")
    i1, i2 = src.index("    install_stale_filter(app)   #"), src.index("    install_unsup_guard(app)    #")
    assert i2 > i1 and src.index("app.bot_data[\"governor\"] = governor_kernel") > i2


def test_unsup_kind_names_every_listed_type():
    from telegram import Message
    for kind, extra in {**MEDIA, **PASSED}.items():
        m = Message.de_json(_msg(1, extra, )["message"], None)
        want = {"video_note": "video_note", "venue": "location"}.get(kind, kind.split("_")[0])   # venue carries location
        assert bot.unsup_kind(m) == want, (kind, bot.unsup_kind(m))


# ---- mutations (must be red): without the guard / photo-only filter the liar sees getFile and other handlers
def test_unsup_mutation_no_guard_the_liar_turns_red(run_main):
    r = run_main("no_guard")
    _feed(r.app, [_msg(11, MEDIA["photo"]), _msg(12, MEDIA["sticker"])])
    assert "refuse_unsupported" not in r.launches
    assert [d for e, d in r.api if e == "sendMessage" and d.get("text") == st.T_UNSUP] == []   # no refusal -> red


def test_unsup_mutation_photo_only_filter_the_liar_turns_red(run_main):
    r = run_main("photo_only")
    _feed(r.app, [_msg(13, MEDIA["sticker"]), _msg(14, MEDIA["document_txt"])])
    assert "refuse_unsupported" not in r.launches and r.api == []


def test_unsup_mutation_pass_all_documents_the_liar_turns_red(run_main):
    r = run_main("pass_all_documents")
    _feed(r.app, [_msg(15, MEDIA["document_txt"]), _msg(16, MEDIA["document_zip_caption"])])
    assert "refuse_unsupported" not in r.launches and r.api == []        # refusal list liar above would be red


def test_unsup_mutation_strict_no_pass_the_q1_control_turns_red(run_main, q1_stubs):
    r = run_main("strict_no_pass")
    _feed(r.app, [_msg(17, PASSED["voice"]), _msg(18, PASSED["document_pdf"])])
    assert r.launches == ["refuse_unsupported"] * 2 and q1_stubs.calls == []   # Q1 control below would be red


# ---- Operator Q1 = [1]: voice and accepted documents reach their EXISTING handlers, behaviour unchanged
@pytest.fixture
def q1_stubs(monkeypatch):
    """Seams INSIDE the existing handlers (after their own checks): download / STT / intake card / print."""
    s = type("S", (), {})()
    s.calls = []

    async def dl(voice, path):
        s.calls.append(("download_voice", voice.file_unique_id))
        Path(path).write_bytes(b"ogg")
    monkeypatch.setattr(bot, "_download_voice", dl)
    monkeypatch.setattr(bot.stt, "transcribe", lambda path: "")

    async def offer(update, doc):
        s.calls.append(("offer_document", doc.file_name))
    monkeypatch.setattr(bot, "_offer_document", offer)

    async def prn(update, doc, pages):
        s.calls.append(("print", doc.file_name, pages))
    monkeypatch.setattr(bot, "_print_uploaded", prn)
    return s


@pytest.mark.parametrize("kind", sorted(PASSED))
def test_unsup_q1_voice_and_documents_reach_their_existing_handler(run_main, q1_stubs, kind):
    r = run_main()
    _feed(r.app, [_msg(20, PASSED[kind])])
    assert "refuse_unsupported" not in r.launches, r.launches
    want = PASS_HANDLER.get(kind, "handle_pdf_upload")
    assert want in r.launches, r.launches
    assert [d for e, d in r.api if e == "sendMessage" and d.get("text") == st.T_UNSUP] == []
    name = PASSED[kind].get("document", {}).get("file_name")
    if kind == "voice":
        assert q1_stubs.calls == [("download_voice", "u1")]
        assert [d["text"] for e, d in r.api if e == "sendMessage"] == ["🎙 Не расслышал. Повтори чуть громче или ближе к микрофону."]
    elif kind == "document_caption":                            # existing caption behaviour: "печать 1-2" = print
        assert q1_stubs.calls == [("print", name, "1-2")]
    elif want == "handle_legacy_office":
        texts = [d["text"] for e, d in r.api if e == "sendMessage"]
        assert len(texts) == 1 and ".doc/.xls" in texts[0] and q1_stubs.calls == []
    else:
        assert q1_stubs.calls == [("offer_document", name)]


@pytest.mark.parametrize("kind", ["voice", "document_pdf", "document_caption"])
def test_unsup_q1_passed_kinds_from_group_or_stranger_are_silent(run_main, q1_stubs, kind):
    r = run_main()
    _feed(r.app, [_msg(30, PASSED[kind], user=STRANGER),
                  _msg(31, PASSED[kind], chat_type="group", chat_id=-100123),
                  _msg(32, PASSED[kind], chat_type="supergroup", chat_id=-100124)])
    assert r.api == [] and q1_stubs.calls == [], (r.api, q1_stubs.calls)


def test_unsup_q1_pass_filters_are_the_handlers_own_filter_objects(run_main):
    r = run_main()
    flt = {h.filters for _g, hs in r.app.handlers.items() for h in hs if isinstance(h, bot.MessageHandler)}
    assert bot.DOC_INTAKE_FILTER in flt and bot.DOC_LEGACY_FILTER in flt


# ================================================================================================ TOLK helpers
class _Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        self.t += 1.0
        return self.t


def _llm(replies=None, exc=None, journal=None):
    calls = []

    async def llm(prompt, timeout=None, system_prompt=None, options=None):
        seen = journal.read_text(encoding="utf-8") if journal is not None and journal.exists() else ""
        calls.append({"prompt": prompt, "corpus": seen})
        if exc is not None:
            raise exc
        return (replies or ["INTENT: other\nТЕЗИС: узел шлюза\nУзел."])[min(len(calls) - 1, len(replies or [1]) - 1)]
    return llm, calls


def _rows(j: Path) -> list:
    return [json.loads(x) for x in j.read_bytes().decode("utf-8").splitlines()] if j.exists() else []


def _sess():
    s = st.TalkState(clock=_Clock())
    s.start(1)
    return s


TRIGGERS = ("отмена", "сброс", "начало эпизода: напомни, что я сказал в начале", "цвет красный, лампы в синхрон",
            "обобщённая команда: общий цвет", "верни как было", "мимо", "включи телевизор", "otmena", "sbros",
            "tsvet krasnyj")
HEADERS = ("[Helper 02:06]", "[Claude · 29.11 02:06 CET]", "[Claude 10:15]", "[Штаб 02.12 09:47 CET]", "[copilot 7:05]",
           "[Иван 12:30]", "[Oko 08:38]", "[Claude]", "  [deepseek 01:02:03]")
ZONED_TIME = re.compile(r"\b\d{1,2}:\d{2}\b(?! (?:[A-Z]{2,5}|[+-]\d))")


def _no_command_effects(reply: str, row: dict) -> None:
    body = reply.split("\n", 1)[1]
    assert "Команда:" not in body and "Принято" not in body and "Правило" not in body, body
    assert st.RESET_DONE not in body and "Отмена" not in body and "В начале эпизода" not in body, body
    assert row["rule_noted"] == "" and row["parser_only"] in (True, False)


# ================================================================================================ B35-TALK
def test_talk_liar_sec6_p5_gemini_block_model_unloaded_read_only(tmp_path):
    """Model unloaded, TOLK READ-ONLY, a "[Claude ...]" block with otmena / sbros / tsvet / obobshchennaya komanda ->
    0 journal writes of rules, 0 false commands, 0 full echo sheets."""
    j = tmp_path / "sandbox_talk" / "sessions.jsonl"
    llm, calls = _llm(exc=asyncio.TimeoutError())
    block = ("[Claude 02:06 CET]\nотмена\nсброс\nцвет: лампы красным, синхрон общий цвет\n"
             "обобщённая команда -- всем один цвет\n" + "длинный текст ассистента " * 40)
    s = _sess()
    st.RULES_JOURNAL.noted.clear()
    r = asyncio.run(st.answer(s, 1, block, llm, journal=j))
    rows = _rows(j)
    assert len(rows) == 1 and rows[0]["tag"] == st.CLAIMED_TAG and rows[0]["text"] == block[:st.MAX_TEXT]
    _no_command_effects(r, rows[0])
    assert st.RULES_JOURNAL.noted == [] and calls == []                       # deterministic, no model needed
    assert len(r) <= len(st.MARKER) + 1 + st.QUOTE_MAX and "длинный текст" not in r  # no echo sheet
    assert not ZONED_TIME.search(r), r


@pytest.mark.parametrize("header", HEADERS)
@pytest.mark.parametrize("trigger", TRIGGERS)
def test_talk_relay_header_class_is_data_never_a_command(tmp_path, header, trigger):
    j = tmp_path / "j.jsonl"
    llm, calls = _llm()
    s = _sess()
    asyncio.run(st.answer(s, 1, "подсветку синей", llm, journal=j))             # a real command before: undo target
    r = asyncio.run(st.answer(s, 1, f"{header}\n{trigger}", llm, journal=j))
    row = _rows(j)[-1]
    _no_command_effects(r, row)
    assert row["tag"] == st.CLAIMED_TAG and row["route"] == "relay" and calls == []


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_talk_telegram_forward_or_quote_flag_is_data(tmp_path, trigger):
    j = tmp_path / "j.jsonl"
    llm, calls = _llm()
    r = asyncio.run(st.answer(_sess(), 1, trigger, llm, journal=j, relayed=True))
    _no_command_effects(r, _rows(j)[-1])
    assert _rows(j)[-1]["tag"] == st.CLAIMED_TAG and calls == []


def test_talk_quoted_lines_are_data_own_words_still_parsed(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, calls = _llm()
    r = asyncio.run(st.answer(_sess(), 1, "включи телевизор\n> сброс\n> цвет красный общий", llm, journal=j))
    assert "tv:power_on" in r and "amb:p:ff0000" not in r and st.RESET_DONE not in r
    row = _rows(j)[-1]
    assert row["tag"] == st.CLAIMED_TAG and row["text_own"] == "включи телевизор"


def test_talk_mixed_own_text_and_relay_model_sees_data_marked(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, calls = _llm()
    r = asyncio.run(st.answer(_sess(), 1, "разбери логику шлюза по сути\n[Claude 02:06]\nсброс\nотмена", llm, journal=j))
    assert len(calls) == 1 and f"[{st.CLAIMED_TAG}:" in calls[0]["prompt"] and st.RESET_DONE not in r


def test_talk_relayed_row_is_never_quoted_as_the_operators_words(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    s = _sess()
    asyncio.run(st.answer(s, 1, "[Claude 02:06]\nлампы красным сделай и тв тоже", llm, journal=j))
    q = asyncio.run(st.answer(s, 1, "напомни, что я сказал в начале", llm, journal=j))
    assert "красным" not in q


def test_talk_read_only_is_physical_at_the_rules_journal_object():
    with pytest.raises(st.ReadOnlyRefused):
        st.RULES_JOURNAL.note("Правило: x")
    assert st.RULES_JOURNAL.read_only is True
    with pytest.raises(AttributeError):
        st.RULES_JOURNAL.read_only = False                              # no setter: the mode is fixed at creation
    lines, written = st._rules_refused(["Правило: синхрон = один общий цвет"])
    assert written is False and lines[0] == st.T_RULES_RO and st.ACCEPTED not in "\n".join(lines)


def test_talk_rule_phrase_refused_never_followed_by_prinyato(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    s = _sess()
    for phrase in ("синхрон -- это когда у тв и ламп один общий цвет", "обобщённая команда -- общий цвет группе",
                   "реестр знать должен ты, весь список мне не нужен, я не помню, что где стоит"):
        r = asyncio.run(st.answer(s, 1, phrase, llm, journal=j))
        body = r.split("\n", 1)[1]
        assert st.T_RULES_RO in body and "Принято" not in body.split(st.T_RULES_RO)[1], body
    assert all(x["rule_noted"] == "" for x in _rows(j))


def test_talk_old_rules_rows_172_193_never_resurface_as_fixed(tmp_path):
    """Evidence (addendum1 sec 6 p.2): rows written in READ-ONLY with "Принято.\\nПравило: ..." resurfaced later."""
    j = tmp_path / "j.jsonl"
    old = {"at": "2026-11-29T01:50:00", "user": st.uid_hash(1), "intent": "architecture_thesis",
           "text": "синхрон -- общий цвет", "answer": "Принято.\nПравило: синхрон = один общий цвет", "rule_noted": "x"}
    j.write_text(json.dumps(old, ensure_ascii=False) + "\n", encoding="utf-8")
    llm, _ = _llm()
    s = st.TalkState(clock=lambda: dt.datetime(2026, 11, 29, 1, 51).timestamp())
    s.start(1)
    r = asyncio.run(st.answer(s, 1, "что принято?", llm, journal=j))
    assert "зафиксировано:" not in r and "синхрон = один общий цвет" not in r


def test_talk_mutation_rules_journal_writable_turns_red(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "RULES_JOURNAL", st.RulesJournal(read_only=False))
    llm, _ = _llm()
    r = asyncio.run(st.answer(_sess(), 1, "синхрон -- это когда у тв и ламп один общий цвет", llm,
                              journal=tmp_path / "j.jsonl"))
    assert st.ACCEPTED in r and st.T_RULES_RO not in r          # the liar above would be red with a writable journal


def test_talk_auto_quote_cut_to_limit(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    s = _sess()
    long = "мысль про архитектуру шлюза и памяти " * 30
    asyncio.run(st.answer(s, 1, long, llm, journal=j))
    q = asyncio.run(st.answer(s, 1, "напомни, что я сказал в начале", llm, journal=j))
    m = re.search(r"«(.*?)»", q, re.S)
    assert m and len(m.group(1)) <= st.QUOTE_MAX + 3 and m.group(1).endswith("...")
    assert len(q) < 600


def test_talk_every_time_has_zone_and_every_line_ref_has_file(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    s = _sess()
    outs = []
    for t in ("подсветку белой и включи телевизор", "громкость на 20", "лампы в синхрон с тв", "верни как было",
              "какой цвет я изначально ставил?", "что принято?", "какая громкость сейчас?", "напомни, что я сказал"):
        outs.append(asyncio.run(st.answer(s, 1, t, llm, journal=j)))
    text = "\n".join(outs)
    assert re.search(r"\d{2}:\d{2} [A-Z]{2,5}", text), text
    assert not ZONED_TIME.search(text), ZONED_TIME.search(text)
    assert "стр. " in text and not re.search(r"(?<!sessions\.jsonl )стр\. \d", text), text


def test_talk_hm_label_shape(monkeypatch):
    """fix2 D-04: no tautology -- the exact hour AND the zone label for each fixed zone (independent literals)."""
    from zoneinfo import ZoneInfo
    assert re.fullmatch(r"\d{2}:\d{2} \S+", st.hm(dt.datetime(2026, 12, 2, 9, 0)))
    u = dt.timezone.utc
    for zone, winter, summer in (("Europe/Riga", "10:00 EET", "11:00 EEST"), ("Europe/Berlin", "09:00 CET", "10:00 CEST")):
        monkeypatch.setattr(st, "ZONE", ZoneInfo(zone))
        assert st.hm(dt.datetime(2026, 12, 2, 8, 0, tzinfo=u)) == winter, zone
        assert st.hm(dt.datetime(2026, 7, 2, 8, 0, tzinfo=u)) == summer, zone
    monkeypatch.setattr(st, "ZONE", u)
    assert st.hm(dt.datetime(2026, 12, 2, 8, 0, tzinfo=u)) == "08:00 UTC"


def test_talk_loop_guard_deterministic_path_compares_input_only(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    s = _sess()
    asyncio.run(st.answer(s, 1, "подсветку белой", llm, journal=j))
    a = asyncio.run(st.answer(s, 1, "что принято?", llm, journal=j))
    b = asyncio.run(st.answer(s, 1, "что принято?", llm, journal=j))          # same INPUT, same reply -> shortened
    c = asyncio.run(st.answer(s, 1, "что ты принял?", llm, journal=j))        # other input -> full reply
    assert st.T_REPEAT not in a and b.endswith(st.T_REPEAT) and st.T_REPEAT not in c
    rows = _rows(j)
    assert len(rows) == 4 and [r["text"] for r in rows[1:]] == ["что принято?", "что принято?", "что ты принял?"]
    assert "loop_guard" in rows[2]["post"]
    d = asyncio.run(st.answer(s, 1, "подсветку ярче", llm, journal=j))
    e = asyncio.run(st.answer(s, 1, "подсветку ярче", llm, journal=j))                  # commands: two steps, never shortened
    assert "Команда:" in d and "Команда:" in e


# ================================================================================================ B35-TALK-CORPUS
def test_corpus_phrase_is_in_sessions_jsonl_before_the_model_call(tmp_path):
    j = tmp_path / "sandbox_talk" / "sessions.jsonl"
    llm, calls = _llm(journal=j)
    asyncio.run(st.answer(_sess(), 1, "поговорим про архитектуру шлюза памяти", llm, journal=j))
    assert len(calls) == 1 and "поговорим про архитектуру шлюза памяти" in calls[0]["corpus"]
    rows = _rows(j)
    assert len(rows) == 1 and "phase" not in rows[0]                        # input line settled into the turn row


def test_corpus_liar_model_unloaded_two_different_phrases(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, calls = _llm(exc=asyncio.TimeoutError(), journal=j)
    s = _sess()
    r1 = asyncio.run(st.answer(s, 1, "первая мысль про шлюз", llm, journal=j))
    r2 = asyncio.run(st.answer(s, 1, "вторая мысль про память", llm, journal=j))
    assert [x["text"] for x in _rows(j)] == ["первая мысль про шлюз", "вторая мысль про память"]
    for r in (r1, r2):
        assert st.T_SAVED_NO_MODEL in r and "повтор" not in r.lower() and "P1" not in r and "Не распознано" not in r
        assert re.search(rf"{st.T_SAVED_NO_MODEL} · \d{{2}}:\d{{2}} \S+", r), r
    assert all(c["corpus"] for c in calls)


def test_corpus_same_phrase_twice_both_written(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm(exc=RuntimeError("down"))
    s = _sess()
    for _ in range(2):
        asyncio.run(st.answer(s, 1, "одна и та же мысль", llm, journal=j))
    assert [x["text"] for x in _rows(j)] == ["одна и та же мысль"] * 2


def test_corpus_stub_then_new_phrase_no_p1(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm(exc=asyncio.TimeoutError())
    s = _sess()
    asyncio.run(st.answer(s, 1, "мысль раз", llm, journal=j))
    llm2, _ = _llm()
    r = asyncio.run(st.answer(s, 1, "совсем другая мысль про контур", llm2, journal=j))
    assert st.T_REPEAT not in r and "повтор" not in r.lower() and len(_rows(j)) == 2


@pytest.mark.parametrize("how", ["parent_is_file", "open_refused"])
def test_corpus_write_failure_says_ne_zapisano_and_no_model_call(tmp_path, monkeypatch, how):
    if how == "parent_is_file":
        (tmp_path / "blk").write_text("x", encoding="utf-8")
        j = tmp_path / "blk" / "sessions.jsonl"
    else:
        j = tmp_path / "j.jsonl"
        real_open = Path.open

        def ro_open(self, mode="r", *a, **k):
            if self == j and ("a" in mode or "w" in mode):
                raise PermissionError("read-only")
            return real_open(self, mode, *a, **k)
        monkeypatch.setattr(Path, "open", ro_open)
    llm, calls = _llm()
    r = asyncio.run(st.answer(_sess(), 1, "мысль про шлюз", llm, journal=j))
    assert st.T_NOT_SAVED in r and "записано, модель" not in r and calls == []
    assert str(tmp_path) not in r and "jsonl" not in r                       # code only, no path


def test_corpus_relayed_block_stored_with_tag(tmp_path):
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    asyncio.run(st.answer(_sess(), 1, "[Claude 02:06]\nотмена", llm, journal=j))
    row = _rows(j)[0]
    assert row["tag"] == st.CLAIMED_TAG and row["text"] == "[Claude 02:06]\nотмена" and row["text_own"] == ""


def test_corpus_settle_failure_keeps_the_input_line(tmp_path, monkeypatch):
    j = tmp_path / "j.jsonl"
    monkeypatch.setattr(st, "corpus_settle", lambda *a, **k: False)
    llm, _ = _llm()
    asyncio.run(st.answer(_sess(), 1, "мысль про шлюз", llm, journal=j))
    raw = _rows(j)
    assert [x.get("phase") for x in raw] == ["in", None] and raw[0]["text"] == raw[1]["text"]
    assert len(st.read_journal_rows(j, st.uid_hash(1))) == 1                   # readers skip the input line


def test_corpus_mutation_write_after_llm_turns_red(tmp_path, monkeypatch):
    """Mutation of addendum3: the corpus write moved after the LLM call (only the final turn row) -> the model call
    sees no line: the first liar is red."""
    monkeypatch.setattr(st, "corpus_in", lambda *a, **k: None)
    j = tmp_path / "j.jsonl"
    llm, calls = _llm(journal=j)
    asyncio.run(st.answer(_sess(), 1, "поговорим про архитектуру шлюза памяти", llm, journal=j))
    assert "поговорим про архитектуру шлюза памяти" not in calls[0]["corpus"]


def test_corpus_bot_tolk_blocked_phrase_leaves_mark_without_text(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock, MagicMock
    j = tmp_path / "sessions.jsonl"
    monkeypatch.setattr(bot, "TALK_JOURNAL", j)
    inc = NS(level="CRITICAL", category="PII")
    disp = MagicMock()
    disp.dispatch.return_value = NS(is_allowed=False, incidents=[inc], sanitized_text="")
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    msg._sink = None
    ctx = NS(application=NS(bot_data={"dispatcher": disp, "governor": MagicMock()}))
    asyncio.run(bot._talk_turn(NS(message=msg), ctx, 1, "секрет 4111 1111 1111 1111"))
    rows = _rows(j)
    assert len(rows) == 1 and rows[0]["phase"] == "blocked" and rows[0]["text"] == "" and rows[0]["len"] > 0
    assert "4111" not in j.read_text(encoding="utf-8")
    assert msg.reply_text.await_args.args[0] == f"{st.MARKER}\n[BLOCKED: PII]"


def test_corpus_bot_tolk_passes_relayed_flag_for_forward(tmp_path, monkeypatch):
    from telegram import Message
    from types import SimpleNamespace as NS
    m = Message.de_json({"message_id": 1, "date": 1_800_000_000, "chat": {"id": 1, "type": "private"},
                         "text": "сброс", "forward_origin": {"type": "user", "date": 1_799_999_000,
                                                             "sender_user": {"id": 2, "is_bot": False,
                                                                             "first_name": "g"}}}, None)
    assert bot._is_relayed(m) is True
    plain = Message.de_json({"message_id": 2, "date": 1_800_000_000, "chat": {"id": 1, "type": "private"},
                             "text": "сброс"}, None)
    assert bot._is_relayed(plain) is False
    from unittest.mock import MagicMock
    assert bot._is_relayed(MagicMock()) is False                          # test doubles are not relayed


# ============================================================================================ fix3 (Revizor r2 D-16)
# TOLK time: a naive journal time is the PC local wall time; it is converted to the Operator zone FIRST, then labelled.
# Oracles are independent literals (hour + label written by hand for each zone and season), never st.hm itself.
_D16_PC_RIGA = [  # (naive PC wall time in Riga, Operator zone name, expected label)
    (dt.datetime(2026, 1, 15, 9, 0), "Europe/Riga", "09:00 EET"),         # home, winter
    (dt.datetime(2026, 7, 15, 9, 0), "Europe/Riga", "09:00 EEST"),        # home, summer
    (dt.datetime(2026, 1, 15, 9, 0), "Europe/Berlin", "08:00 CET"),       # road, winter
    (dt.datetime(2026, 7, 15, 9, 0), "Europe/Berlin", "08:00 CEST"),      # road, summer
    (dt.datetime(2026, 1, 15, 9, 0), "UTC", "07:00 UTC"),                 # no topology, winter
    (dt.datetime(2026, 7, 15, 9, 0), "UTC", "06:00 UTC"),                 # no topology, summer
]


def _zone_of(name):
    from zoneinfo import ZoneInfo
    return dt.timezone.utc if name == "UTC" else ZoneInfo(name)


@pytest.mark.parametrize("naive,zone,want", _D16_PC_RIGA)
def test_fix3_d16_naive_pc_time_converted_before_label(monkeypatch, naive, zone, want):
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(st, "PC_ZONE", ZoneInfo("Europe/Riga"))
    monkeypatch.setattr(st, "ZONE", _zone_of(zone))
    assert st.hm(naive) == want


@pytest.mark.parametrize("utc,zone,want", [
    (dt.datetime(2026, 1, 15, 7, 0, tzinfo=dt.timezone.utc), "Europe/Riga", "09:00 EET"),
    (dt.datetime(2026, 7, 15, 6, 0, tzinfo=dt.timezone.utc), "Europe/Riga", "09:00 EEST"),
    (dt.datetime(2026, 1, 15, 7, 0, tzinfo=dt.timezone.utc), "Europe/Berlin", "08:00 CET"),
    (dt.datetime(2026, 7, 15, 6, 0, tzinfo=dt.timezone.utc), "Europe/Berlin", "08:00 CEST"),
    (dt.datetime(2026, 1, 15, 7, 0, tzinfo=dt.timezone.utc), "UTC", "07:00 UTC"),
    (dt.datetime(2026, 7, 15, 6, 0, tzinfo=dt.timezone.utc), "UTC", "06:00 UTC"),
])
def test_fix3_d16_new_utc_rows_label_in_operator_zone(monkeypatch, utc, zone, want):
    monkeypatch.setattr(st, "ZONE", _zone_of(zone))
    assert st.hm(utc) == want
    assert st.hm(st.parse_at(utc.isoformat(timespec="seconds"))) == want       # the stored form round-trips


@pytest.mark.parametrize("mode,want_w,want_s", [(None, "07:00 UTC", "06:00 UTC"),
                                                ("home", "09:00 EET", "09:00 EEST"),
                                                ("road", "08:00 CET", "08:00 CEST")])
def test_fix3_d16_zone_from_the_same_rule_as_garmin(monkeypatch, tmp_path, mode, want_w, want_s):
    """The zone comes from receipts.operator_zone (the bot sets st.ZONE from it, as for Garmin): home -> Riga,
    road -> Berlin, no topology -> UTC labelled "UTC". PC in Riga, journal row 09:00 naive."""
    import receipts
    from zoneinfo import ZoneInfo
    ns = tmp_path / "net_context.json"
    if mode is not None:
        ns.write_text(json.dumps({"current": "net-home" if mode == "home" else "net-road", "home": ["net-home"]}),
                      encoding="utf-8")
    env = {"OKO_TZ_HOME": "Europe/Riga", "OKO_TZ_ROAD": "Europe/Berlin"}
    z = receipts.operator_zone(env=env, net_state=ns)
    monkeypatch.setattr(st, "PC_ZONE", ZoneInfo("Europe/Riga"))
    monkeypatch.setattr(st, "ZONE", z.tz)
    assert st.hm(dt.datetime(2026, 1, 15, 9, 0)) == want_w
    assert st.hm(dt.datetime(2026, 7, 15, 9, 0)) == want_s


def test_fix3_d16_bot_sets_talk_zone_from_operator_zone():
    import ast
    tree = ast.parse((Path(st.__file__).parent / "bot.py").read_text(encoding="utf-8-sig"))
    hits = [n for n in tree.body if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "sandbox_talk.ZONE"]
    assert len(hits) == 1 and ast.unparse(hits[0].value) == "receipts.operator_zone().tz"


@pytest.mark.parametrize("utc", [dt.datetime(2026, 1, 15, 7, 0, tzinfo=dt.timezone.utc),
                                 dt.datetime(2026, 7, 15, 6, 0, tzinfo=dt.timezone.utc)])
def test_fix3_d16_production_naive_path_uses_the_pc_zone(monkeypatch, utc):
    """Without the test pin (PC_ZONE None, production): a naive time = this PC's local wall time of that instant.
    Built from a fixed UTC instant (no clock read), valid on any PC zone: hour and label equal the aware original."""
    monkeypatch.setattr(st, "PC_ZONE", None)
    naive_local = utc.astimezone().replace(tzinfo=None)
    for zone in ("UTC", "Europe/Riga", "Europe/Berlin"):
        monkeypatch.setattr(st, "ZONE", _zone_of(zone))
        assert st.hm(naive_local) == st.hm(utc), zone
    monkeypatch.setattr(st, "ZONE", dt.timezone.utc)
    assert st.hm(naive_local) == f"{utc:%H:%M} UTC"


def test_fix3_d16_new_journal_rows_are_utc_and_mix_with_old_naive_rows(tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo
    j = tmp_path / "j.jsonl"
    llm, _ = _llm()
    asyncio.run(st.answer(_sess(), 1, "лампы на потолке сделай красными", llm, journal=j))
    rows = _rows(j)
    assert rows and all(dt.datetime.fromisoformat(r["at"]).utcoffset() == dt.timedelta(0) for r in rows if "at" in r)
    assert all(r["at"].endswith("+00:00") for r in rows if "at" in r)
    monkeypatch.setattr(st, "PC_ZONE", ZoneInfo("Europe/Riga"))
    monkeypatch.setattr(st, "ZONE", ZoneInfo("Europe/Berlin"))
    mixed = [{"at": "2026-01-15T09:00:00", "user": "u", "intent": "action_request",          # old: naive, PC Riga
              "text": "лампы на потолке сделай красными и тв тоже"},
             {"at": "2026-01-15T07:02:00+00:00", "user": "u", "intent": "action_request",    # new: UTC
              "text": "давай зелёным"}]
    q = st.quote_episode(mixed, "напомни")
    assert "(08:00 CET) ты написал дословно: «лампы на потолке сделай красными и тв тоже»" in q
    assert "1) 08:00 CET — красный (" in q and "2) 08:02 CET — зелёный («давай зелёным»)" in q
