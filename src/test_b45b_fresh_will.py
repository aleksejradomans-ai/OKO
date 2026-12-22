"""B45b (audit 6c08297: B45-1, B45-2 MEDIUM; B45-3 .. B45-6 LOW; mutants F9, F12).

Class: the freshness filter stopped the FRESH will of the owner, silently. Invariants:
  p  a press on a card older than 120 s runs only if Telegram accepts the answer to the press now; a queued press never
  n  a refused update of the owner always gets an answer (rate-limited); a stranger / a group / pre-start: 0 calls
  e  the age is checked again right before the command is sent (a sleep inside the handling)
  x  an error inside the filter stops the update
  c  a broken delivery of a card in parts says so
Standard library + python-telegram-bot only; no network; Telegram and the TV are fakes."""
from __future__ import annotations

import asyncio
import contextvars
import datetime as dt
from types import SimpleNamespace as NS

import pytest
from telegram.error import BadRequest, NetworkError
from telegram.ext import ApplicationHandlerStop

import bot
import tv_bot_handler as tvh

OWNER = 424242
NOW = 1797940000.0


def _d(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


class _Bot:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    async def send_message(self, chat_id, text, **kw):
        if self.fail:
            raise NetworkError("down")
        self.sent.append((chat_id, text))


class _Query:
    def __init__(self, card_ts, outcome=True, user=OWNER):
        self.message, self.from_user = NS(date=_d(card_ts)), NS(id=user)
        self.outcome, self.answers = outcome, 0

    async def answer(self, *a, **kw):
        self.answers += 1
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def _press(age, outcome=True, user=OWNER, chat_type="private", chat=None):
    q = _Query(NOW - age, outcome, user)
    return NS(callback_query=q, effective_user=q.from_user,
              effective_chat=NS(type=chat_type, id=user if chat is None else chat))


def _message(age, user=OWNER, chat_type="private"):
    return NS(callback_query=None, message=NS(date=_d(NOW - age), edit_date=None), effective_user=NS(id=user),
              effective_chat=NS(type=chat_type, id=user))


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}))
    monkeypatch.setattr(bot, "_now_utc_ts", lambda: NOW)
    monkeypatch.setattr(bot, "_STALE_NOTICE_AT", {})
    monkeypatch.setitem(bot._BOOT_UTC, "ts", _d(NOW - 86400))


def _run(update, tg=None):
    """-> (passed, MSG_TS after the filter, fake bot)"""
    tg = tg or _Bot()

    async def go():
        try:
            await bot.drop_stale_updates(update, NS(bot=tg))
        except ApplicationHandlerStop:
            return False, tvh.MSG_TS.get()
        return True, tvh.MSG_TS.get()
    ok, ts = contextvars.copy_context().run(lambda: asyncio.run(go()))
    return ok, ts, tg


# ------------------------------------------------------------------------------------------------ p: presses
@pytest.mark.parametrize("age", [121, 300, 3000, 59 * 60])
def test_b45b_p1_live_press_on_an_old_card_passes_with_the_time_of_the_press(age):
    up = _press(age)
    ok, ts, tg = _run(up)
    assert ok and ts == NOW and up.callback_query.answers == 1 and tg.sent == []


@pytest.mark.parametrize("outcome", [BadRequest("Query is too old and response timeout expired or query id is invalid"),
                                     NetworkError("down"), RuntimeError("x"), False, None],
                         ids=["too_old", "network", "other", "false", "none"])
def test_b45b_p2_press_not_proved_live_is_refused_and_answered(outcome):
    ok, ts, tg = _run(_press(300, outcome))
    assert not ok and ts is None
    assert len(tg.sent) == 1 and tg.sent[0][0] == OWNER and "Кнопка не сработала" in tg.sent[0][1]


def test_b45b_p3_fresh_card_is_not_probed():
    up = _press(60)
    ok, ts, _ = _run(up)
    assert ok and ts == NOW - 60 and up.callback_query.answers == 0


@pytest.mark.parametrize("kw", [dict(user=7), dict(chat_type="group"), dict(chat=99)], ids=["stranger", "group", "other_chat"])
def test_b45b_p4_foreign_press_on_an_old_card_makes_no_telegram_call(kw):
    up = _press(300, **kw)
    ok, _, tg = _run(up)
    assert not ok and up.callback_query.answers == 0 and tg.sent == []


def test_b45b_p5_card_from_before_the_start_stays_dropped_without_calls(monkeypatch):
    monkeypatch.setitem(bot._BOOT_UTC, "ts", _d(NOW - 100))
    up = _press(300)
    ok, _, tg = _run(up)
    assert not ok and up.callback_query.answers == 0 and tg.sent == []


# ------------------------------------------------------------------------------------------------ n: notices
def test_b45b_n1_old_message_of_the_owner_is_answered_once_a_minute(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(bot.time, "monotonic", lambda: clock["t"])
    tg = _Bot()
    for step in (0.0, 1.0, 58.0):
        clock["t"] += step
        assert _run(_message(19 * 60), tg)[0] is False
    assert len(tg.sent) == 1 and "19 мин" in tg.sent[0][1]
    clock["t"] += 2.0
    _run(_message(19 * 60), tg)
    assert len(tg.sent) == 2


def test_b45b_n2_clock_behind_telegram_names_the_clock():
    ok, _, tg = _run(_message(-31))
    assert not ok and len(tg.sent) == 1 and "часы ПК отстают" in tg.sent[0][1] and "31 с" in tg.sent[0][1]


@pytest.mark.parametrize("kw", [dict(user=7), dict(chat_type="group")], ids=["stranger", "group"])
def test_b45b_n3_foreign_message_gets_no_answer(kw):
    ok, _, tg = _run(_message(600, **kw))
    assert not ok and tg.sent == []


def test_b45b_n4_failed_notice_does_not_let_the_update_through():
    assert _run(_message(600), _Bot(fail=True))[0] is False


# ------------------------------------------------------------------------------------------------ x, F9, F12
def test_b45b_x1_error_inside_the_filter_stops_the_update(monkeypatch):
    def boom(update):
        raise RuntimeError("x")
    monkeypatch.setattr(bot, "update_date", boom)
    ok, ts, _ = _run(_message(5))
    assert not ok and ts is None


def test_b45b_f9_fresh_by_age_but_written_before_the_start_is_dropped(monkeypatch):
    monkeypatch.setitem(bot._BOOT_UTC, "ts", _d(NOW - 10))
    ok, _, tg = _run(_message(60))
    assert not ok and tg.sent == []


def test_b45b_f12_now_moves_after_the_start(monkeypatch):
    t = {"now": NOW - 3600}
    monkeypatch.undo()
    monkeypatch.setattr(bot.time, "time", lambda: t["now"])
    monkeypatch.setitem(bot._BOOT_UTC, "ts", _d(NOW - 3600))
    first = bot._now_utc_ts()
    t["now"] = NOW
    assert first == NOW - 3600 and bot._now_utc_ts() == NOW
    assert _run(_message(5))[0] is True


# ------------------------------------------------------------------------------------------------ e: right before sending
def _tv(monkeypatch, text, confirm, sleep_at):
    """handle() with a wall clock that jumps 6 h at the given step of the parsing."""
    clock, calls = {"t": NOW}, []
    monkeypatch.setattr(tvh.time, "time", lambda: clock["t"])
    cmd = tvh.Command(kind="blind", name="b45b", run=lambda tv: "x", needs_confirm=confirm)

    def parse(payload):
        if sleep_at == "parse":
            clock["t"] += 6 * 3600
        return cmd
    monkeypatch.setattr(tvh.tv_nav, "parse", parse)
    monkeypatch.setattr(tvh, "_execute", lambda command, factory: calls.append(command.name) or "ok")
    return clock, calls


def _handle(text, ts, store, mono=1000.0):
    def go():
        tvh.MSG_TS.set(ts)
        return tvh.handle(OWNER, text, lambda: None, pending=store, admin_ids=[OWNER], now=mono)
    return contextvars.copy_context().run(go)


@pytest.mark.parametrize("sleep_at, sent", [("parse", 0), ("", 1)], ids=["slept", "control"])
def test_b45b_e1_sleep_while_parsing_sends_nothing(sleep_at, sent, monkeypatch):
    _, calls = _tv(monkeypatch, "/tv громче", False, sleep_at)
    answer = _handle("/tv громче", NOW - 5, tvh.PendingStore())
    assert len(calls) == sent and ("устарела" in answer) is (sent == 0)


@pytest.mark.parametrize("slept, sent", [(True, 0), (False, 1)], ids=["slept", "control"])
def test_b45b_e2_sleep_between_the_ticket_and_the_sending(slept, sent, monkeypatch):
    clock, calls = _tv(monkeypatch, "/tv выключи", True, "")
    store = tvh.PendingStore()
    _handle("/tv выключи", NOW - 10, store)
    take = store.take_ticket

    def take_then_sleep(*a, **kw):
        r = take(*a, **kw)
        clock["t"] += 6 * 3600 if slept else 0
        return r
    monkeypatch.setattr(store, "take_ticket", take_then_sleep)
    _handle("/tv да", NOW - 5, store, 1001.0)
    assert len(calls) == sent


@pytest.mark.parametrize("slept, sent", [(True, 0), (False, 1)], ids=["slept", "control"])
def test_b45b_e3_sleep_while_resolving_a_sign_step(slept, sent, monkeypatch):
    clock, calls = _tv(monkeypatch, "/tv +1", False, "")

    def resolve(user_id, sign, moment, sessions):
        clock["t"] += 6 * 3600 if slept else 0
        return "tv", "", tvh.Command(kind="blind", name="b45b_step", run=lambda tv: "x")
    monkeypatch.setattr(tvh, "_sign_resolve", resolve)
    _handle("/tv +1", NOW - 5, tvh.PendingStore())
    assert len(calls) == sent


# ------------------------------------------------------------------------------------------------ c: parts
class _Msg:
    def __init__(self, fail_from, errors):
        self.sent, self.n, self.fail_from, self.errors = [], 0, fail_from, errors

    async def reply_text(self, text, **kw):
        self.n += 1
        if self.n >= self.fail_from and self.errors > 0:
            self.errors -= 1
            raise NetworkError("down")
        self.sent.append(text)


@pytest.fixture
def no_wait(monkeypatch):
    async def nap(s):
        return None
    monkeypatch.setattr(bot.asyncio, "sleep", nap)


def test_b45b_c1_one_transport_error_is_retried(no_wait):
    text = "\n".join("z" * 50 for _ in range(400))
    msg = _Msg(2, 1)
    assert asyncio.run(bot.reply_in_parts(msg, text)) == len(bot.split_reply(text)) == len(msg.sent)


def test_b45b_c2_broken_delivery_says_do_not_sign(no_wait):
    text = "\n".join("z" * 50 for _ in range(400))
    msg = _Msg(2, len(bot.SEND_RETRY_DELAYS_S) + 1)
    assert asyncio.run(bot.reply_in_parts(msg, text)) == 1
    assert len(msg.sent) == 2 and "Не подписывайте" in msg.sent[-1]
