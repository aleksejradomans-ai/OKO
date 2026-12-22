"""B45 TS-1b (audit 21856aa + B44b HIGH; Operator Q2=[1] 21.12.2026): after the PC sleeps WITHOUT a restart, the bot
must not execute commands queued during the night, including «да» to «выключи телевизор».

Class: freshness taken from an event of the process (its start, the moment of handling) instead of the date of the
message against the wall clock now. Invariant: an update is handled only if
    -FUTURE_SKEW_S <= now_utc - date(update) <= MAX_UPDATE_AGE_S     (120 s / 30 s)
and «да» is accepted only if 0 <= date(«да») - date(question) <= CONFIRM_TTL_S (90 s) by MESSAGE dates.

Liars (each turns red on 2872a74, where only "date < start of the process" was checked and the ticket counted from
the moment of handling):
  t1  process started 7 h ago, update dated 6 h ago (after the start)   -> dropped by the filter (no handler)
  t2  night pair «выключи» + «да» dated 6 h ago, handled now            -> handle() refuses, 0 TV calls
  t3  «да» 91 s after the question (by dates) handled within 1 s        -> ticket refused, 0 TV calls
  t4  update from the future (+31 s)                                    -> dropped
Controls: fresh update (-5 s) passes and sets MSG_TS; fresh «выключи» + «да» 5 s later -> executed once.
Mutations inside the file: the age check removed / the ticket check removed -> the liars turn red.
Standard library + python-telegram-bot only; no network; the TV is a fake.
"""
from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
from types import SimpleNamespace as NS

import pytest
from telegram.ext import ApplicationHandlerStop

import bot
import tv_bot_handler as tvh

OWNER = 424242
NOW = 1797860000.0    # fixed wall clock (21.12.2026 ~13:33 UTC; whole seconds as Telegram dates); clocks are patched


def _msg_update(ts: float):
    d = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    return NS(callback_query=None, message=NS(date=d, edit_date=None))


def _run_filter(update, boot_ts: float, now_ts: float, monkeypatch) -> tuple:
    """-> (dropped, MSG_TS seen after the filter) in a fresh context."""
    monkeypatch.setattr(bot, "_now_utc_ts", lambda: now_ts)
    bot.mark_boot(dt.datetime.fromtimestamp(boot_ts, dt.timezone.utc))

    async def go():                                         # the same task, as PTB awaits blocking handlers
        try:
            await bot.drop_stale_updates(update, None)
        except ApplicationHandlerStop:
            return True, tvh.MSG_TS.get()
        return False, tvh.MSG_TS.get()
    return contextvars.copy_context().run(lambda: asyncio.run(go()))


# ------------------------------------------------------------------------------------------------ thresholds
@pytest.mark.parametrize("age, fresh, why", [
    (0.0, True, ""), (119.0, True, ""), (120.0, True, ""), (121.0, False, "too_old"), (6 * 3600.0, False, "too_old"),
    (-29.0, True, ""), (-30.0, True, ""), (-31.0, False, "from_future"),
])
def test_b45_ts1b_thresholds_are_the_operator_values(age, fresh, why):
    assert (tvh.MAX_MSG_AGE_S, tvh.FUTURE_SKEW_S, tvh.CONFIRM_TTL_S) == (120.0, 30.0, 90.0)
    assert bot.MAX_UPDATE_AGE_S == tvh.MAX_MSG_AGE_S and bot.FUTURE_SKEW_S == tvh.FUTURE_SKEW_S   # one source
    d = dt.datetime.fromtimestamp(NOW - age, dt.timezone.utc)
    assert bot.update_fresh(d, NOW) == (fresh, why)
    assert tvh.msg_fresh(NOW - age, NOW) == (fresh, why)


def test_b45_ts1b_no_date_is_never_fresh():
    assert bot.update_fresh(None, NOW) == (False, "no_date")
    assert tvh.msg_fresh(None, NOW) == (False, "no_date")


# ------------------------------------------------------------------------------------------------ t1 / t4: the filter
@pytest.mark.parametrize("kind", ["message", "edited_message", "callback_query"])
def test_b45_ts1b_t1_night_queue_after_start_is_dropped(kind, monkeypatch):
    boot, dated = NOW - 7 * 3600, NOW - 6 * 3600          # dated AFTER the start: the old filter let it through
    d = dt.datetime.fromtimestamp(dated, dt.timezone.utc)
    if kind == "message":
        up = NS(callback_query=None, message=NS(date=d, edit_date=None))
    elif kind == "edited_message":
        up = NS(callback_query=None, message=None, edited_message=NS(date=d - dt.timedelta(minutes=1), edit_date=d))
    else:
        up = NS(callback_query=NS(message=NS(date=d)))
    dropped, seen = _run_filter(up, boot, NOW, monkeypatch)
    assert dropped and seen is None


def test_b45_ts1b_t4_update_from_the_future_is_dropped(monkeypatch):
    dropped, seen = _run_filter(_msg_update(NOW + 31), NOW - 60, NOW, monkeypatch)
    assert dropped and seen is None


def test_b45_ts1b_control_fresh_update_passes_and_carries_its_date(monkeypatch):
    dropped, seen = _run_filter(_msg_update(NOW - 5), NOW - 60, NOW, monkeypatch)
    assert not dropped and seen == pytest.approx(NOW - 5, abs=1.0)


# ------------------------------------------------------------------------------------------------ t2 / t3: handle()
class _FakeTV:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def rec(*a, **kw):
            self.calls.append(name)
            return {}
        return rec


def _confirm_cmd():
    return tvh.Command(kind="blind", name="b45_off", run=lambda tv: (tv.standby(), "Отправил: выключение")[1],
                       needs_confirm=True)


@pytest.fixture
def tv_env(monkeypatch):
    cmd = _confirm_cmd()
    monkeypatch.setattr(tvh.tv_nav, "parse", lambda text: None)
    monkeypatch.setattr(tvh.menu_syntax, "parse", lambda text: None)

    def parse(text):
        if "выключи" in (text or ""):
            return cmd
        raise tvh.Unknown("b45 stub")
    monkeypatch.setattr(tvh.tv_commands, "parse", parse)
    monkeypatch.setattr(tvh, "tv_intent", NS(understand=lambda payload: None), raising=False)
    tv = _FakeTV()
    return tv, tvh.PendingStore()


def _handle(text, ts, tv, store, mono):
    def go():
        tvh.MSG_TS.set(ts)
        return tvh.handle(OWNER, text, lambda: tv, pending=store, admin_ids=[OWNER], now=mono)
    return contextvars.copy_context().run(go)


def test_b45_ts1b_t2_night_pair_handled_now_sends_nothing(tv_env, monkeypatch):
    tv, store = tv_env
    night = NOW - 6 * 3600
    monkeypatch.setattr(tvh.time, "time", lambda: NOW)
    _handle("/tv выключи телевизор", night, tv, store, 1000.0)
    _handle("/tv да", night + 5, tv, store, 1000.5)       # handled within 0.5 s of each other: the old TTL passed it
    assert tv.calls == []


def test_b45_ts1b_t3_yes_91s_after_question_by_dates_is_refused(tv_env, monkeypatch):
    tv, store = tv_env
    q = NOW - 95
    monkeypatch.setattr(tvh.time, "time", lambda: NOW)
    monkeypatch.setattr(tvh, "MAX_MSG_AGE_S", 600.0)      # isolate the ticket rule from the age rule
    _handle("/tv выключи телевизор", q, tv, store, 2000.0)
    _handle("/tv да", q + 91, tv, store, 2000.5)
    assert tv.calls == []


def test_b45_ts1b_control_fresh_pair_executes_once(tv_env, monkeypatch):
    tv, store = tv_env
    monkeypatch.setattr(tvh.time, "time", lambda: NOW)
    first = _handle("/tv выключи телевизор", NOW - 10, tv, store, 3000.0)
    assert tv.calls == [], first                           # the question itself never runs the command
    _handle("/tv да", NOW - 5, tv, store, 3005.0)
    assert tv.calls == ["standby"]


# ------------------------------------------------------------------------------------------------ the ticket itself
@pytest.mark.parametrize("q, a, ok", [
    (100.0, 105.0, True), (100.0, 190.0, True), (100.0, 190.5, False), (100.0, 99.0, False),
    (100.0, None, False), (None, 105.0, False),
])
def test_b45_ts1b_ticket_compares_message_dates(q, a, ok):
    store, cmd = tvh.PendingStore(), _confirm_cmd()
    contextvars.copy_context().run(lambda: (tvh.MSG_TS.set(q), store.put(OWNER, cmd, 0.0, "telegram")))
    got, why = contextvars.copy_context().run(lambda: (tvh.MSG_TS.set(a), store.take_ticket(OWNER, 1.0, "telegram"))[1])
    assert (got is cmd) is ok and (why is None) is ok, why
    if not ok:
        assert why == "stale_answer"


def test_b45_ts1b_ticket_without_dates_keeps_the_old_monotonic_rule():
    store, cmd = tvh.PendingStore(), _confirm_cmd()
    store.put(OWNER, cmd, 0.0, "telegram")
    assert store.take_ticket(OWNER, 89.0, "telegram") == (cmd, None)
    store.put(OWNER, cmd, 0.0, "telegram")
    assert store.take_ticket(OWNER, 90.0, "telegram") == (None, "expired")


# ------------------------------------------------------------------------------------------------ mutations
def test_b45_ts1b_mutation_without_age_check_the_filter_liar_turns_red(monkeypatch):
    monkeypatch.setattr(bot, "update_fresh", lambda d, now_ts=None: (True, ""))
    dropped, _ = _run_filter(_msg_update(NOW - 6 * 3600), NOW - 7 * 3600, NOW, monkeypatch)
    assert not dropped, "mutant must let the night update through -- otherwise the liar proves nothing"


def test_b45_ts1b_mutation_without_ticket_dates_the_t3_liar_turns_red(tv_env, monkeypatch):
    tv, store = tv_env
    monkeypatch.setattr(tvh.time, "time", lambda: NOW)
    monkeypatch.setattr(tvh, "MAX_MSG_AGE_S", 600.0)
    monkeypatch.setattr(tvh, "MSG_TS", contextvars.ContextVar("mutant_no_dates", default=None))
    q = NOW - 95
    tvh.handle(OWNER, "/tv выключи телевизор", lambda: tv, pending=store, admin_ids=[OWNER], now=2000.0)
    tvh.handle(OWNER, "/tv да", lambda: tv, pending=store, admin_ids=[OWNER], now=2000.5)
    assert tv.calls == ["standby"], "mutant (no message dates) must execute -- otherwise t3 proves nothing"


# ------------------------------------------------------------------------------------------------ wiring under PTB
def test_b45_ts1b_msg_ts_reaches_a_group0_handler_thread_through_ptb(monkeypatch):
    """The date set by the group -3 filter is visible to a group-0 handler that works in asyncio.to_thread (as
    bot._tv_handle_proved does): PTB awaits blocking handlers in one task, to_thread copies the context."""
    from telegram import Update
    from telegram.ext import Application, ExtBot, TypeHandler

    async def fake_post(self, endpoint, *a, **k):          # no network: getMe answered locally, nothing else is called
        if endpoint == "getMe":
            return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
        raise AssertionError(f"unexpected Telegram call {endpoint}")
    monkeypatch.setattr(ExtBot, "_post", fake_post)
    seen = []
    monkeypatch.setattr(bot, "_now_utc_ts", lambda: NOW)
    bot.mark_boot(dt.datetime.fromtimestamp(NOW - 60, dt.timezone.utc))

    async def group0(update, context):
        seen.append(await asyncio.to_thread(tvh.MSG_TS.get))

    app = Application.builder().token("1:test-token-not-real").build()
    app.add_handler(TypeHandler(Update, bot.drop_stale_updates), group=-3)
    app.add_handler(TypeHandler(Update, group0), group=0)

    def upd(uid, ts):
        return Update.de_json({"update_id": uid, "message": {"message_id": uid, "date": int(ts), "text": "x",
                               "chat": {"id": OWNER, "type": "private"},
                               "from": {"id": OWNER, "is_bot": False, "first_name": "op"}}}, app.bot)

    async def go():
        await app.initialize()
        try:
            await app.process_update(upd(1, NOW - 6 * 3600))   # night: dropped, group 0 never runs
            await app.process_update(upd(2, NOW - 5))           # fresh: group 0 sees its date
        finally:
            await app.shutdown()
    contextvars.copy_context().run(lambda: asyncio.run(go()))
    assert seen == [int(NOW - 5)]
