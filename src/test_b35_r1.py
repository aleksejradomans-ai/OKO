"""B35 R1 (task_b35 sec 4, B33r R1; task_b35_FINAL sec 2 step 3): the bot never executes what was queued before its start.

The REAL bot.main() builds the Application (run_polling is captured, nothing polls); the Telegram API is a fake
(ExtBot._post records every endpoint); every registered handler callback is wrapped to record a launch.
Liar: 3 button presses + 1 command dated before the start -> 0 launches, 0 Telegram API calls.
Extra liars: a press on an old card (card sent before the start, pressed after), a press without a card (no date),
an old text, an old edit. Control: a fresh command and a press on a fresh card after the start ARE handled.
Mutations (inside the test, so the liar proves it can turn red): the filter not installed / installed after the
handlers (group 1) -> stale updates reach handlers; run_polling without drop_pending_updates=True -> the wiring check
is red. Standard library + python-telegram-bot only; no network; BASE_DIR = the pytest temp dir of conftest.py.
"""
from __future__ import annotations

import ast
import asyncio
import datetime as dt
from pathlib import Path

import pytest

import bot

OWNER = 424242
SRC = Path(__file__).with_name("bot.py")


class _Run:
    def __init__(self):
        self.app = None
        self.polling_kwargs = None
        self.api = []
        self.launches = []


@pytest.fixture
def run_main(monkeypatch):
    """-> function(mutant=None) building the bot through bot.main(); returns the _Run record."""
    from telegram.ext import Application, ExtBot

    def build(mutant=None):
        r = _Run()

        def fake_run_polling(self, *a, **k):
            r.app, r.polling_kwargs = self, dict(k)

        async def fake_post(self, endpoint, *a, **k):
            if endpoint == "getMe":
                return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
            r.api.append(endpoint)
            return True

        monkeypatch.setattr(Application, "run_polling", fake_run_polling)
        monkeypatch.setattr(ExtBot, "_post", fake_post)
        monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
        monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
        monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
        if mutant == "no_filter":
            monkeypatch.setattr(bot, "install_stale_filter", lambda app: None)
        elif mutant == "filter_after_handlers":
            def late(app):
                bot.mark_boot()
                app.add_handler(bot.TypeHandler(bot.Update, bot.drop_stale_updates), group=1)
            monkeypatch.setattr(bot, "install_stale_filter", late)
        bot.main()
        assert r.app is not None, "bot.main() did not reach run_polling"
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


def _boot():
    b = bot._BOOT_UTC["ts"]
    assert b is not None, "boot time not marked"
    return b


def _ts(t: dt.datetime) -> int:
    return int(t.timestamp())


def _user():
    return {"id": OWNER, "is_bot": False, "first_name": "op"}


def _chat():
    return {"id": OWNER, "type": "private", "first_name": "op"}


def _card(mid: int, when: dt.datetime) -> dict:
    return {"message_id": mid, "date": _ts(when), "chat": _chat(), "text": "card",
            "from": {"id": 999, "is_bot": True, "first_name": "oko"}}


def _press(uid: int, card) -> dict:
    cq = {"id": str(uid), "from": _user(), "chat_instance": "ci", "data": "x"}
    if card is not None:
        cq["message"] = card
    return {"update_id": uid, "callback_query": cq}


def _command(uid: int, when: dt.datetime, text: str = "/status") -> dict:
    return {"update_id": uid, "message": {"message_id": uid, "date": _ts(when), "chat": _chat(), "from": _user(),
                                          "text": text, "entities": [{"type": "bot_command", "offset": 0,
                                                                      "length": len(text.split()[0])}]}}


def _text(uid: int, when: dt.datetime, edit_when=None) -> dict:
    m = {"message_id": uid, "date": _ts(when), "chat": _chat(), "from": _user(), "text": "turn on the tv"}
    if edit_when is not None:
        m["edit_date"] = _ts(edit_when)
        return {"update_id": uid, "edited_message": m}
    return {"update_id": uid, "message": m}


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


def _queued_before_start(boot):
    old = boot - dt.timedelta(minutes=3)
    return [_press(11, _card(101, old)), _press(12, _card(102, old)), _press(13, _card(103, old)),
            _command(14, old + dt.timedelta(seconds=30))]


# ------------------------------------------------------------------------------------------------ the liar (sec 4)
def test_b35_r1_queue_before_start_three_presses_one_command_zero_launch_zero_api(run_main):
    r = run_main()
    _feed(r.app, _queued_before_start(_boot()))
    assert r.launches == [], f"stale updates reached handlers: {r.launches}"
    assert r.api == [], f"Telegram API called for stale updates: {r.api}"


def test_b35_r1_old_card_pressed_after_start_no_card_old_text_old_edit_dropped(run_main):
    r = run_main()
    boot = _boot()
    old, new = boot - dt.timedelta(hours=2), boot + dt.timedelta(seconds=5)
    ups = [
        _press(21, _card(201, old)),                       # press arrives now, card sent before the start
        _press(22, None),                                  # press without a card message: no date
        _text(23, old),                                    # plain text queued before the start
        _text(24, old - dt.timedelta(minutes=1), edit_when=old),   # edit made before the start
        {"update_id": 25, "callback_query": {"id": "25", "from": _user(), "chat_instance": "ci", "data": "x",
                                             "message": {"message_id": 205, "date": 0, "chat": _chat()}}},  # inaccessible card
    ]
    _feed(r.app, ups)
    assert r.launches == [] and r.api == [], (r.launches, r.api)


# ------------------------------------------------------------------------------------------------ controls
def test_b35_r1_control_fresh_command_and_fresh_card_press_are_handled(run_main):
    r = run_main()
    boot = _boot()
    new = boot + dt.timedelta(seconds=5)
    _feed(r.app, _queued_before_start(boot) + [_command(31, new), _press(32, _card(301, new))])
    assert "handle_status" in r.launches, r.launches
    assert "handle_staging_callback" in r.launches, r.launches
    assert "_touch_activity" in r.launches, r.launches        # group -1 runs for fresh updates
    assert "sendMessage" in r.api, r.api                       # /status answered the Operator
    assert r.launches.count("handle_status") == 1              # only the fresh command, not the queued one


def test_b35_r1_main_polls_with_drop_pending_updates(run_main):
    r = run_main()
    assert r.polling_kwargs.get("drop_pending_updates") is True, r.polling_kwargs


def test_b35_r1_filter_is_the_only_handler_before_touch_activity(run_main):
    r = run_main()
    groups = sorted(r.app.handlers)
    assert groups[0] == -3 and [h.callback for h in r.app.handlers[-3]] == [bot.drop_stale_updates]
    assert all(g > -3 for g in groups[1:])


# ------------------------------------------------------------------------------------------------ wiring by source
def _polling_drop_pending(src: str) -> bool:
    main = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "run_polling"]
    return len(calls) == 1 and any(k.arg == "drop_pending_updates" and isinstance(k.value, ast.Constant)
                                   and k.value.value is True for k in calls[0].keywords)


def _filter_installed_right_after_build(src: str) -> bool:
    main = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "main")
    seq = [ast.unparse(n) for n in main.body]
    i_build = next(i for i, s in enumerate(seq) if "ApplicationBuilder()" in s)
    i_inst = [i for i, s in enumerate(seq) if s.startswith("install_stale_filter(app)")]
    i_add = [i for i, s in enumerate(seq) if ".add_handler(" in s]
    return len(i_inst) == 1 and i_inst[0] == i_build + 1 and all(i > i_inst[0] for i in i_add)


def test_b35_r1_source_wiring():
    src = SRC.read_text(encoding="utf-8-sig")
    assert _polling_drop_pending(src)
    assert _filter_installed_right_after_build(src)


# ------------------------------------------------------------------------------------------------ mutations (must be red)
def test_b35_r1_mutation_without_filter_the_liar_turns_red(run_main):
    r = run_main("no_filter")
    _feed(r.app, _queued_before_start(_boot()))
    assert r.launches and r.api, "without the filter the stale queue must reach handlers (else the liar is blind)"


def test_b35_r1_mutation_filter_after_handlers_the_liar_turns_red(run_main):
    r = run_main("filter_after_handlers")
    _feed(r.app, _queued_before_start(_boot()))
    assert r.launches and r.api, "a filter after the handlers must not pass the liar"


def test_b35_r1_mutation_drop_pending_removed_the_wiring_check_turns_red():
    src = SRC.read_text(encoding="utf-8-sig")
    assert "app.run_polling(drop_pending_updates=True)" in src
    assert not _polling_drop_pending(src.replace("app.run_polling(drop_pending_updates=True)", "app.run_polling()"))
    assert not _polling_drop_pending(src.replace("drop_pending_updates=True", "drop_pending_updates=False"))
    assert not _filter_installed_right_after_build(src.replace("    install_stale_filter(app)   #", "    pass   #"))


def test_b35_r1_update_date_edges():
    boot = bot.mark_boot(dt.datetime(2026, 12, 2, 8, 0, tzinfo=dt.timezone.utc))
    from types import SimpleNamespace as NS
    assert bot.update_date(NS(callback_query=NS(message=None)))[1] is None
    assert bot.update_date(NS(callback_query=None, message=NS(date=dt.datetime(2026, 12, 2, 8, 0, 1))))[1] > boot  # naive = UTC
    k, d = bot.update_date(NS(callback_query=None, message=None, edited_message=NS(date=boot - dt.timedelta(days=1), edit_date=boot + dt.timedelta(seconds=1))))
    assert k == "edited_message" and d > boot
    assert bot.update_date(NS())[1] is None
