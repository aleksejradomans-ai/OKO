"""B35 fix pass (addendum2 sec 3.2, review Q5 02.12 12:09): owner gate on the general entry and on every admin-only gate.

Rule: a message / command / button press is served only when it comes from the admin's OWN private chat:
from_user.id in ADMIN_USER_IDS AND chat.type == private AND chat.id == from_user.id (bot._owner_chat_ok).
Group / supergroup / channel -> silence: 0 Telegram API calls, 0 side effects (no TOLK switch, no activity mark,
no L0 event, no memory access). A stranger in private keeps the old behaviour (silent ignore + log; /consent refusal
text). The desktop window (shell_channel) is the Operator's own private channel (type private, key-authenticated).

Runs the REAL bot.main() (run_polling captured, Telegram API faked by ExtBot._post, every handler wrapped) like
test_b35_r1.py / test_b35_hygiene.py. In-test mutations show each liar can turn red. No network.
"""
from __future__ import annotations

import ast
import asyncio
import datetime as dt
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot
import shell_channel

OWNER = 7700770077
STRANGER = 5500550055
GROUP = -100123456


# ================================================================================================ harness (real main)
class _Run:
    def __init__(self):
        self.app = None
        self.api = []          # (endpoint, data)
        self.launches = []


@pytest.fixture
def run_main(monkeypatch):
    from telegram.ext import Application, ExtBot

    def build():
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


@pytest.fixture
def side(monkeypatch):
    """Side-effect spies: L0 events, memory access, the brain path; TOLK state starts off."""
    s = SimpleNamespace(events=[], memory=[], brain=[], armed=False)
    monkeypatch.setattr(bot.layer_events, "record", lambda *a, **k: s.events.append(a) if s.armed else None)
    orig = bot._get_memory

    def mem():
        if not s.armed:                       # main() itself logs a memory snapshot at startup
            return orig()
        s.memory.append(1)
        raise AssertionError("memory touched")
    monkeypatch.setattr(bot, "_get_memory", mem)

    async def route(app, uid, text, raw):
        s.brain.append(text)
        return "ответ"
    monkeypatch.setattr(bot, "_route_reply", route)
    monkeypatch.setattr(bot, "_tv_mode_active", lambda uid: False)
    bot._talk.stop(OWNER)
    old = bot._sleep_state["last_activity"]
    s.activity = lambda: bot._sleep_state["last_activity"] != old
    yield s
    bot._talk.stop(OWNER)


def _feed(app, dicts, side=None) -> None:
    from telegram import Update
    if side is not None:
        side.armed = True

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


def _chat(chat_type: str, chat_id: int) -> dict:
    c = {"id": chat_id, "type": chat_type}
    if chat_type == "private":
        c["first_name"] = "op"
    else:
        c["title"] = "g"
    return c


def _text(uid: int, text: str, *, user: int = OWNER, chat_type: str = "private", chat_id=None) -> dict:
    m = {"message_id": uid, "date": _now(), "chat": _chat(chat_type, user if chat_id is None else chat_id),
         "from": {"id": user, "is_bot": False, "first_name": "op"}, "text": text}
    if text.startswith("/"):
        m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split(" ")[0])}]
    return {"update_id": uid, "message": m}


def _press(uid: int, data: str, *, user: int = OWNER, chat_type: str = "private", chat_id=None) -> dict:
    card = {"message_id": 50 + uid, "date": _now(), "chat": _chat(chat_type, user if chat_id is None else chat_id),
            "text": "card", "from": {"id": 999, "is_bot": True, "first_name": "oko"}}
    return {"update_id": uid, "callback_query": {"id": f"cb{uid}", "chat_instance": "ci", "data": data,
                                                 "from": {"id": user, "is_bot": False, "first_name": "op"},
                                                 "message": card}}


COMMANDS = ["/status", "/memory", "/talk", "/lock", "/discuss a.pdf", "/enddiscuss", "/forget", "/newepoch", "/tv home",
            "/consent", "/garmin", "/force_brain on", "/cam", "/amb стоп"]
TEXTS = ["привет", "включи подсветку красная", "что ты обо мне хранишь"]


def _all_inputs(start: int, **kw) -> list:
    out = [_text(start + i, t, **kw) for i, t in enumerate(TEXTS + COMMANDS)]
    out.append(_press(start + 90, "approve_x", **kw))
    return out


# ================================================================================================ liars
@pytest.mark.parametrize("chat_type", ["group", "supergroup"])
def test_owner_in_group_gets_zero_answers_zero_side_effects(run_main, side, chat_type):
    r = run_main()
    _feed(r.app, _all_inputs(100, chat_type=chat_type, chat_id=GROUP), side)
    assert r.api == [], r.api                                           # 0 sendMessage / answerCallbackQuery / getFile
    assert not bot._talk.active(OWNER)                                  # /talk from the group did not switch TOLK
    assert side.events == [] and side.memory == [] and side.brain == []
    assert not side.activity()                                          # sleep timer not touched by a group message


def test_owner_channel_post_is_silent(run_main, side):
    r = run_main()
    post = {"message_id": 1, "date": _now(), "chat": {"id": GROUP, "type": "channel", "title": "c"}, "text": "/status",
            "entities": [{"type": "bot_command", "offset": 0, "length": 7}],
            "sender_chat": {"id": GROUP, "type": "channel", "title": "c"}}
    side.armed = True
    _feed(r.app, [{"update_id": 1, "channel_post": post}, {"update_id": 2, "channel_post": dict(post, text="привет",
                                                                                                 entities=[])}])
    assert r.api == [] and side.events == [] and side.brain == []


def test_forged_group_with_owner_chat_id_is_silent_chat_type_is_load_bearing(run_main, side):
    """chat.id == owner but type group (not producible by Telegram, possible for a forged / future update): the type
    check alone must keep it silent -> kills the mutant "drop chat.type"."""
    r = run_main()
    _feed(r.app, _all_inputs(200, chat_type="group", chat_id=OWNER), side)
    assert r.api == [] and side.brain == [] and side.events == [] and not bot._talk.active(OWNER)


def test_forged_private_with_foreign_chat_id_is_silent_chat_id_is_load_bearing(run_main, side):
    r = run_main()
    _feed(r.app, _all_inputs(300, chat_type="private", chat_id=STRANGER), side)
    assert r.api == [] and side.brain == [] and side.events == [] and not bot._talk.active(OWNER)


def test_stranger_in_private_unchanged_refusal_behaviour(run_main, side, caplog):
    caplog.set_level(logging.WARNING)
    r = run_main()
    side.armed = True
    _feed(r.app, [_text(400, "привет", user=STRANGER), _text(401, "/status", user=STRANGER),
                  _text(402, "/talk", user=STRANGER), _press(403, "approve_x", user=STRANGER)])
    logs = "\n".join(x.getMessage() for x in caplog.records)
    assert "Unauthorized message ignored" in logs and "Unauthorized /status attempt" in logs
    assert "Unauthorized /talk attempt" in logs and "Unauthorized staging callback attempt" in logs
    # the only API call is the old "Not authorized." alert of the staging button (unchanged)
    assert [e for e, _d in r.api] == ["answerCallbackQuery"], r.api
    assert r.api[0][1].get("text") == "Not authorized."
    assert side.brain == [] and not bot._talk.active(STRANGER)


def test_stranger_consent_in_private_keeps_refusal_text_group_silent(run_main, side):
    r = run_main()
    _feed(r.app, [_text(410, "/consent", user=STRANGER)], side)
    texts = [d.get("text") for e, d in r.api if e == "sendMessage"]
    assert texts == ["Команда согласий доступна только хозяину."], r.api
    side.armed = False                    # main() reads the memory snapshot at startup
    r2 = run_main()
    _feed(r2.app, [_text(411, "/consent", user=STRANGER, chat_type="group", chat_id=GROUP)], side)
    assert r2.api == []


# ================================================================================================ controls
def test_owner_private_is_served(run_main, side):
    r = run_main()
    _feed(r.app, [_text(500, "/status"), _text(501, "/talk")], side)
    assert [e for e, _d in r.api].count("sendMessage") == 2, r.api
    assert bot._talk.active(OWNER) and side.activity()
    bot._talk.stop(OWNER)
    side.armed = False                    # main() reads the memory snapshot at startup
    r2 = run_main()
    _feed(r2.app, [_text(502, "привет")], side)
    assert side.brain == ["привет"] and ("L0", "input", "TEXT") in side.events
    assert any(e == "sendMessage" and d.get("text") == "ответ" for e, d in r2.api), r2.api


def test_desktop_window_is_the_owners_private_channel(monkeypatch):
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
    seen = []

    async def h(upd, _ctx):
        seen.append(bot._owner_chat_ok(upd, upd.message.from_user.id))
    asyncio.run(shell_channel.dispatch(SimpleNamespace(bot_data={}), OWNER, "привет", {"text": h}))
    assert seen == [True]


def test_owner_chat_ok_truth_table(monkeypatch):
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
    U = lambda t, i: SimpleNamespace(effective_chat=None if t is None else SimpleNamespace(type=t, id=i))  # noqa: E731
    assert bot._owner_chat_ok(U("private", OWNER), OWNER)
    for t, i, uid in [("group", GROUP, OWNER), ("supergroup", GROUP, OWNER), ("channel", GROUP, OWNER),
                      ("group", OWNER, OWNER), ("private", STRANGER, OWNER), (None, None, OWNER),
                      ("private", STRANGER, STRANGER), ("private", OWNER, str(OWNER)), ("private", OWNER, True)]:
        assert not bot._owner_chat_ok(U(t, i), uid), (t, i, uid)


# ================================================================================================ static coverage
def _bot_tree():
    return ast.parse(Path(bot.__file__).read_text(encoding="utf-8-sig"))


def test_every_admin_gate_in_bot_is_followed_by_the_owner_chat_gate():
    """Every function of bot.py that checks ADMIN_USER_IDS on a sender also calls _owner_chat_ok (or the /consent
    private-chat check). Exempt with reason: helpers that do not serve an incoming update."""
    exempt = {
        "_owner_chat_ok": "the gate itself",
        "_broadcast_to_admins": "outgoing timer broadcast (recipients list), not an incoming update",
        "main": "startup warning when ADMIN_USER_IDS is empty",
    }
    missing = []
    for node in ast.walk(_bot_tree()):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or node.name in exempt:
            continue
        src = ast.unparse(node)
        if "ADMIN_USER_IDS" not in src:
            continue
        if "_owner_chat_ok(" not in src and "_chat_private_self(" not in src:
            missing.append(node.name)
    assert missing == [], missing


def test_handlers_call_the_gate_right_after_the_admin_check():
    """In each handler the owner-chat gate is the statement right after the ADMIN_USER_IDS stranger branch."""
    found = 0
    for node in ast.walk(_bot_tree()):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        body = list(node.body)
        for i, st in enumerate(body):
            if isinstance(st, ast.If) and "not in config.ADMIN_USER_IDS" in ast.unparse(st.test):
                nxt = ast.unparse(body[i + 1]) if i + 1 < len(body) else ""
                assert nxt.startswith("if not _owner_chat_ok(update,") and nxt.rstrip().endswith("return"), \
                    (node.name, nxt)
                found += 1
    assert found >= 18, found


# ================================================================================================ in-test mutations
def test_mutation_drop_chat_type_check_turns_the_liar_red(run_main, side, monkeypatch):
    def no_type(update, user_id):
        chat = getattr(update, "effective_chat", None)
        return (type(user_id) is int and user_id in bot.config.ADMIN_USER_IDS and chat is not None
                and getattr(chat, "id", None) == user_id)
    monkeypatch.setattr(bot, "_owner_chat_ok", no_type)
    r = run_main()
    _feed(r.app, [_text(600, "/status", chat_type="group", chat_id=OWNER)], side)
    assert r.api != []                    # the forged-group liar above would see this answer -> red


def test_mutation_gate_always_true_owner_in_group_answers(run_main, side, monkeypatch):
    monkeypatch.setattr(bot, "_owner_chat_ok", lambda update, user_id: user_id in bot.config.ADMIN_USER_IDS)
    r = run_main()
    _feed(r.app, [_text(601, "/talk", chat_type="group", chat_id=GROUP)], side)
    assert r.api != [] and bot._talk.active(OWNER)
