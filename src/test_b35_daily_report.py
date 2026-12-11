"""B35 part 8 (task_b35_FINAL sec 2 step 8; addendum2 R1-R7 sec 4-10; addendum3 sec 2): "Отчёт за сутки" + Garmin
evening misfire. Every requirement = behaviour test (the real bot.main() Application, the real handlers / builder /
helper are called; nothing is grepped from the source) + mutation (in-test where cheap, else the container runner).
Also: [BOOT] / [ERR: PERMISSION_DENIED] / elapsed_ms log codes and the shared fast Ollama check for TOLK."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot
import consent as cs
import daily_report as drp
import ollama_probe
import receipts as rc
import sandbox_talk
from test_b35_hygiene import OWNER, _feed, _msg, _now  # noqa: F401 -- part-4 Telegram update helpers


@pytest.fixture(autouse=True)
def _b36_talk_judge_passthrough(monkeypatch):
    """B36 fix1 (E1-DEFAULT): судья ТОЛК обязателен (нет судьи -> ответ не выдаётся); здесь судья не предмет проверки --
    пропускающий судья (судья ТОЛК проверяется в src/test_b36_honesty.py)."""
    import sandbox_talk as _st_b36

    async def _pass(user_text, body):
        return body, True
    monkeypatch.setattr(_st_b36, "DEFAULT_JUDGE", _pass)

UTC = dt.timezone.utc
SRC = Path(__file__).resolve().parent


def zone(name="Europe/Riga"):
    from zoneinfo import ZoneInfo
    return rc.Zone(ZoneInfo(name), "setting")


def at(y, mo, d, h, mi=0, name="Europe/Riga") -> float:
    from zoneinfo import ZoneInfo
    return dt.datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(name)).timestamp()


# ============================================================================================ app harness
def _ollama_down(path, timeout):
    """fix5: the harness Ollama -- never answers (as on a machine without Ollama); no socket is opened."""
    raise OSError("ollama: isolated by the test harness")


def _machine_free(real_default_sources):
    """fix5: production default_sources() (log / ops paths from config) with the machine probes replaced: Ollama via
    ollama_probe._fetch (patched by the harness), `sc query` = no data, nvidia-smi = no data."""
    import dataclasses

    def sources():
        return dataclasses.replace(real_default_sources(), ollama_fetch=None, sc_run=_sc_isolated, gpu=lambda: None)
    return sources


def _sc_isolated(cmd):
    raise OSError("sc: isolated by the test harness")


class _Run:
    def __init__(self):
        self.app, self.api, self.launches = None, [], []


@pytest.fixture
def app_run(monkeypatch, tmp_path):
    """bot.main() with a fake Telegram API (sendMessage returns a real message dict) + spies on router / brain /
    memory / builder. OKO_HOST_USER_ID = OWNER (owner chat)."""
    from telegram.ext import Application, ExtBot
    spies = {"router": 0, "logic": 0, "memory": 0, "build": [], "broadcast": 0}

    def build(mutant=None, owner=str(OWNER)):
        r = _Run()

        def fake_run_polling(self, *a, **k):
            r.app = self

        async def fake_post(self, endpoint, data=None, *a, **k):
            if endpoint == "getMe":
                return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
            d = dict(data or {})
            r.api.append((endpoint, {k: v for k, v in d.items() if isinstance(v, (str, int, float))}))
            if endpoint == "sendMessage":
                return {"message_id": len(r.api), "date": _now(), "text": str(d.get("text", "")),
                        "chat": {"id": d.get("chat_id"), "type": "private", "first_name": "op"}}
            return True

        monkeypatch.setattr(Application, "run_polling", fake_run_polling)
        monkeypatch.setattr(ExtBot, "_post", fake_post)
        monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
        monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
        monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
        monkeypatch.setattr(bot.config, "OKO_HOST_USER_ID", owner, raising=False)
        monkeypatch.setenv("OKO_CONSENT_DB", str(tmp_path / "state" / "consent.db"))
        monkeypatch.setattr(bot, "_REPORT_GATE", drp.PressGate())
        # fix5 (selfrun on the PC: a live Ollama on 127.0.0.1:11434 changed the report): the harness never reads the
        # machine. Ollama = "does not answer" (a test that needs a model patches ollama_probe._fetch itself), no
        # `sc query`, no nvidia-smi, GPU rule = default (0); log / ops paths stay the production default_sources().
        monkeypatch.setattr(ollama_probe, "_fetch", _ollama_down)
        monkeypatch.delenv("OKO_GPU_EXPECTED", raising=False)
        monkeypatch.setattr(drp, "default_sources", _machine_free(drp.default_sources))

        async def router(*a, **k):
            spies["router"] += 1
            return "ok"

        async def logic(*a, **k):
            spies["logic"] += 1
            return "ok"

        def memory(*a, **k):
            spies["memory"] += 1
            raise RuntimeError("memory must not be reached")

        async def broadcast(*a, **k):
            spies["broadcast"] += 1
        real_build = drp.build_daily_report

        def spy_build(*a, **k):
            spies["build"].append((a, k))
            return real_build(*a, **k)
        monkeypatch.setattr(bot, "_route_reply", router)
        monkeypatch.setattr(bot, "process_logic", logic)
        monkeypatch.setattr(bot, "_broadcast_to_admins", broadcast)
        monkeypatch.setattr(drp, "build_daily_report", spy_build)
        if mutant == "no_intercept":
            monkeypatch.setattr(bot, "install_daily_report", lambda app: None)
        bot.main()
        assert r.app is not None
        monkeypatch.setattr(bot, "_get_memory", memory)       # after start-up (main reads a memory snapshot)
        return r

    build.spies = spies
    return build


def sends(r) -> list:
    return [d.get("text", "") for e, d in r.api if e == "sendMessage"]


def _cb(uid, data, user=OWNER, chat_type="private", chat_id=None):
    chat = {"id": chat_id if chat_id is not None else user, "type": chat_type}
    chat.update({"first_name": "op"} if chat_type == "private" else {"title": "g"})
    return {"update_id": uid, "callback_query": {
        "id": str(uid), "chat_instance": "ci", "data": data, "from": {"id": user, "is_bot": False, "first_name": "op"},
        "message": {"message_id": 77, "date": _now(), "chat": chat, "text": "x",
                    "from": {"id": 999, "is_bot": True, "first_name": "oko"}}}}


def _text(uid, text, **kw):
    return _msg(uid, {"text": text}, **kw)


# ============================================================================================ R1
def test_r1_exact_button_intercepted_before_router_llm_memory(app_run):
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT)])
    s = sends(r)
    assert len(s) == 1 and s[0].startswith("Око · отчёт за сутки")
    sp = app_run.spies
    assert sp["router"] == sp["logic"] == sp["memory"] == 0 and len(sp["build"]) == 1
    (a, k), = sp["build"]
    assert a == () and set(k) <= {"trigger", "labels"} and k["trigger"] == "кнопка"   # no user text reaches it


@pytest.mark.parametrize("text", ["📋 Отчёт за сутки; выключи TV", "📋 Отчёт за сутки 7", "Отчёт за сутки выключи свет",
                                  "отчет за сутки; /tv off"])
def test_r1_button_with_tail_or_command_runs_nothing(app_run, text):
    r = app_run()
    _feed(r.app, [_text(1, text)])
    sp = app_run.spies
    assert sp["router"] == sp["logic"] == sp["memory"] == 0 and sp["build"] == []
    assert sends(r) == [drp.T_TAIL_REFUSED]


@pytest.mark.parametrize("data", ["dr:report;tv_off", "dr:report ", "dr:", "dr:report7", "dr:REPORT"])
def test_r1_forged_callback_refused(app_run, data):
    r = app_run()
    _feed(r.app, [_cb(1, data)])
    sp = app_run.spies
    assert sp["build"] == [] and sp["router"] == sp["logic"] == 0 and sends(r) == []


def test_r1_inline_exact_callback_builds_once(app_run):
    r = app_run()
    _feed(r.app, [_cb(1, drp.CB_REPORT)])
    assert len(app_run.spies["build"]) == 1 and len(sends(r)) == 1


def test_r1_mutation_no_intercept_turns_red(app_run):
    r = app_run(mutant="no_intercept")
    _feed(r.app, [_text(1, "📋 Отчёт за сутки; выключи TV")])
    assert app_run.spies["router"] + app_run.spies["logic"] >= 1        # the liar would catch this


# ============================================================================================ R2
@pytest.mark.parametrize("who", ["stranger", "owner_in_group", "no_owner"])
def test_r2_owner_only_private_chat(app_run, who):
    if who == "no_owner":
        r = app_run(owner="")
        _feed(r.app, [_text(1, drp.BTN_REPORT)])
    elif who == "stranger":
        r = app_run()
        _feed(r.app, [_text(1, drp.BTN_REPORT, user=111)])
    else:
        r = app_run()
        _feed(r.app, [_text(1, drp.BTN_REPORT, chat_type="group", chat_id=-100500)])
    assert sends(r) == [] and app_run.spies["build"] == []


def test_r2_mutation_chat_type_dropped_turns_red(app_run, monkeypatch):
    monkeypatch.setattr(drp.PressGate, "owner_ok",
                        staticmethod(lambda u, c, t, o: type(o) is int and u == o))
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT, chat_type="group", chat_id=-100500)])
    assert len(sends(r)) == 1                                   # without the check the group gets it: the liar is red


def test_r2_timer_only_owner_chat_never_broadcast(app_run, monkeypatch, tmp_path):
    r = app_run()
    monkeypatch.setattr(bot.config, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(bot.garmin_report, "enabled", lambda: False)
    monkeypatch.setattr(drp.time, "time", lambda: at(2026, 12, 2, 21, 1))
    monkeypatch.setattr(bot.time, "time", lambda: at(2026, 12, 2, 21, 1))
    monkeypatch.setenv("OKO_TZ", "Europe/Riga")
    asyncio.run(_job(r.app, bot.daily_check_job))
    s = [d for e, d in r.api if e == "sendMessage"]
    assert len(s) == 1 and s[0]["chat_id"] == OWNER and app_run.spies["broadcast"] == 0
    monkeypatch.setattr(bot.config, "OKO_HOST_USER_ID", "", raising=False)
    (tmp_path / "daily_report_state.json").unlink()
    asyncio.run(_job(r.app, bot.daily_check_job))
    assert len([1 for e, _d in r.api if e == "sendMessage"]) == 1                # empty owner = OFF


async def _job(app, fn):
    await app.initialize()
    try:
        await fn(SimpleNamespace(bot=app.bot, application=app, job=None))
    finally:
        await app.shutdown()


# ============================================================================================ R3
def test_r3_five_identical_presses_one_message(app_run):
    r = app_run()
    _feed(r.app, [_text(i, drp.BTN_REPORT) for i in range(1, 6)])
    assert len(sends(r)) == 1 and len(app_run.spies["build"]) == 1


def test_r3_presses_before_bot_start_zero(app_run):
    r = app_run()
    old = _now() - 3600
    ups = [_text(i, drp.BTN_REPORT) for i in range(1, 4)]
    for u in ups:
        u["message"]["date"] = old
    _feed(r.app, ups)
    assert sends(r) == [] and app_run.spies["build"] == []


class Mono:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _gate_run(gate, msg_date=None, now_wall=None):
    built, sent = [], []

    def build(labels):
        built.append(tuple(labels))
        return drp.Report("Око · отчёт · " + "|".join(labels), "ok", [], 0)

    async def send(text):
        sent.append(text)
        return True
    how = asyncio.run(gate.handle(user_id=OWNER, chat_id=OWNER, chat_type="private", owner=OWNER, msg_date=msg_date,
                                  build=build, send=send, zone=zone(), now_wall=now_wall))
    return how, built, sent


def test_r3_press_15_min_old_gets_label():
    now = at(2026, 12, 2, 21, 30)
    how, built, sent = _gate_run(drp.PressGate(Mono()), msg_date=dt.datetime.fromtimestamp(now - 15 * 60, UTC),
                                 now_wall=now)
    assert built == [("запрос от 21:15 EET",)] and "запрос от 21:15 EET" in sent[0]


def test_r3_repeat_within_5_min_same_report_no_rebuild():
    clk = Mono()
    g = drp.PressGate(clk)
    total_built, total_sent = 0, []
    for step, want in ((0, "built"), (10, "coalesced"), (61, "cached"), (300, "built")):
        clk.t += step
        how, built, sent = _gate_run(g)
        total_built += len(built)
        total_sent += sent
        assert how == want, (step, how)
    assert total_built == 2 and len(total_sent) == 3 and total_sent[0] == total_sent[1]


def test_r3_mutation_no_cache_rebuilds(monkeypatch):
    monkeypatch.setattr(drp, "CACHE_S", 0)
    clk = Mono()
    g = drp.PressGate(clk)
    _gate_run(g)
    clk.t += 61
    _how, built, _s = _gate_run(g)
    assert built                                                  # the R3 test above would turn red


# ============================================================================================ R4 honest zeros
def _line(ts: float, level: str, lg: str, msg: str) -> str:
    t = time.localtime(ts)
    return time.strftime("%Y-%m-%d %H:%M:%S", t) + f",000 [{level}] {lg}: {msg}"


def _src(tmp_path, log_lines=None, ollama=None, sc=None, gpu=None):
    lp = None
    if log_lines is not None:
        lp = tmp_path / "OkoBot.stderr.log"
        lp.write_text("\n".join(log_lines) + "\n", encoding="utf-8")

    def fetch(path, timeout):
        if ollama is None:
            raise OSError("refused")
        return ollama[path]
    # fix5: sc=None used to mean the REAL `sc query` on Windows (the PC's services in the test); now "no data" on
    # every OS, as on Linux. A test that wants services passes its own sc text.
    return drp.Sources(log_path=lp, ops_path=tmp_path / "ops.db", sc_run=sc or _sc_isolated, ollama_fetch=fetch,
                       gpu=(lambda: gpu), repo=tmp_path)


def _rep(src, now):
    return drp.build_daily_report(now=now, src=src, zone=zone())


def _row(text, head):
    return next(x for x in text.splitlines() if x.startswith(head))


def test_r4_full_window_counts_and_zeros_allowed(tmp_path):
    now = at(2026, 12, 2, 21, 0)
    L = [_line(now - 25 * 3600, "INFO", "bot", "start"),
         _line(now - 3600, "WARNING", "governor", "[ERR: LLM_TIMEOUT] x"),
         _line(now - 3500, "WARNING", "governor", "[ERR: LLM_TIMEOUT]"),
         _line(now - 3400, "WARNING", "breaker", "gate CLOSED -> OPEN"),
         _line(now - 3300, "WARNING", "oko.tv_bot", "[ERR: PERMISSION_DENIED] where=active_probing"),
         _line(now - 3200, "INFO", "bot", "[BOOT] pid=12 sha=abc1234"),
         _line(now - 600, "INFO", "bot", "Response routed to 1: len=5 sha16=0123456789abcdef elapsed_ms=4000"),
         _line(now - 500, "INFO", "bot", "Response routed to 1: len=5 sha16=0123456789abcdef elapsed_ms=18000"),
         _line(now - 400, "INFO", "bot", "Response routed to 1: len=5 sha16=0123456789abcdef")]
    t = _rep(_src(tmp_path, L, ollama={"/api/version": {"version": "0.5.7"},
                                       "/api/ps": {"models": [{"name": "qwen2.5:7b", "size_vram": 3 * 1024 ** 3}]}}), now)
    assert _row(t.text, "Сбои 24ч:") == "Сбои 24ч: LLM_TIMEOUT 2 · CB OPEN 1 · PERMISSION 1 · рестарты 1"
    assert _row(t.text, "Запросы:") == "Запросы: 3 · ответ ср. 11.0 s / макс 18 s"
    assert _row(t.text, "Модель:") == "Модель: qwen2.5:7b · Ollama 0.5.7"
    assert "LLM: не участвовал" in t.text and "EET" in t.text


@pytest.mark.parametrize("case", ["deleted", "no_rights", "garbage"])
def test_r4_log_missing_unreadable_corrupt_no_zero(tmp_path, monkeypatch, case):
    now = at(2026, 12, 2, 21, 0)
    src = _src(tmp_path, [_line(now - 25 * 3600, "INFO", "bot", "start")])
    if case == "deleted":
        src.log_path.unlink()
    elif case == "no_rights":
        real = open

        def deny(f, *a, **k):
            if str(f) == str(src.log_path):
                raise PermissionError(13, "denied")
            return real(f, *a, **k)
        monkeypatch.setattr("builtins.open", deny)
    else:
        src.log_path.write_bytes(b"\x00\xff garbage without timestamps\n" * 10)
    t = _rep(src, now).text
    for head in ("Сбои 24ч:", "Запросы:"):
        row = _row(t, head)
        assert row.endswith(drp.NO_DATA) and " 0" not in row


def test_r4_log_starting_18_00_partial_no_zero(tmp_path):
    now = at(2026, 12, 2, 21, 0)
    t = _rep(_src(tmp_path, [_line(at(2026, 12, 2, 18, 0), "INFO", "bot", "start"),
                             _line(now - 60, "WARNING", "g", "[ERR: LLM_TIMEOUT]")]), now).text
    row = _row(t, "Сбои 24ч:")
    assert row.startswith("Сбои 24ч: частично (с 18:00 EET)") and " 0" not in row and "не менее 1" in row
    assert _rep(_src(tmp_path, [_line(at(2026, 12, 2, 18, 0), "INFO", "bot", "x")]), now).code == "partial"


def test_r4_ollama_down_is_no_data_not_unloaded(tmp_path):
    now = at(2026, 12, 2, 21, 0)
    t = _rep(_src(tmp_path, None, ollama=None), now).text
    assert _row(t, "Модель:").startswith("Модель: нет данных") and "выгружена" not in t
    t2 = _rep(_src(tmp_path, None, ollama={"/api/version": {"version": "0.5.7"}, "/api/ps": {"models": []}}), now).text
    assert _row(t2, "Модель:") == "Модель: модель выгружена · Ollama 0.5.7"


def test_r4_sleep_digest_cursor_untouched(tmp_path):
    from ops_db import Cursor, OpsDB
    now = at(2026, 12, 2, 21, 0)
    src = _src(tmp_path, [_line(now - 25 * 3600, "INFO", "bot", "start")])
    ops = OpsDB(src.ops_path)
    ops.save_cursor(str(src.log_path), Cursor(123, "abc", 10))
    before = ops.get_cursor(str(src.log_path))
    _rep(src, now)
    assert OpsDB(src.ops_path).get_cursor(str(src.log_path)) == before


def test_r4_mutation_default_zero_would_show(tmp_path, monkeypatch):
    monkeypatch.setattr(drp, "log_stats", lambda p, n, w=drp.WINDOW_S: drp.LogStats("full"))
    t = _rep(_src(tmp_path, None), at(2026, 12, 2, 21, 0)).text
    assert "LLM_TIMEOUT 0" in _row(t, "Сбои 24ч:")             # a "default 0" mutant prints a zero: the liar sees it


# ============================================================================================ R5 + Garmin evening
def _due_run(job, path, now, sent, ok=True, since=None, z=None):
    async def send(text):
        sent.append(text)
        return ok
    return asyncio.run(drp.run_due(job, drp.Marker(job, path), lambda labels: "|".join(labels) or "report", send,
                                   now=now, since=since, zone=z or zone()))


@pytest.mark.parametrize("job", drp.JOBS)
def test_r5_lid_closed_2050_opened_next_0700_exactly_one_late(tmp_path, job):
    p = tmp_path / "daily_report_state.json"
    sent = []
    assert _due_run(job, p, at(2026, 12, 1, 21, 1), sent) == "sent"                   # day 1 normal
    assert _due_run(job, p, at(2026, 12, 2, 20, 50), sent) is None
    r = _due_run(job, p, at(2026, 12, 3, 7, 0), sent, since=at(2026, 12, 2, 20, 50))   # woke next morning
    assert r == "late" and "опоздала: ПК спал / был выключен с 20:50 EET" in sent[-1]
    assert _due_run(job, p, at(2026, 12, 3, 7, 5), sent) is None and len(sent) == 2


@pytest.mark.parametrize("job", drp.JOBS)
def test_r5_two_wakes_same_evening_one(tmp_path, job):
    p = tmp_path / "s.json"
    sent = []
    _due_run(job, p, at(2026, 12, 1, 21, 1), sent)
    assert _due_run(job, p, at(2026, 12, 2, 22, 0), sent) == "late"
    assert _due_run(job, p, at(2026, 12, 2, 23, 30), sent) is None and len(sent) == 2


@pytest.mark.parametrize("job", drp.JOBS)
def test_r5_three_days_down_one_message_missed_2(tmp_path, job):
    p = tmp_path / "s.json"
    sent = []
    _due_run(job, p, at(2026, 11, 28, 21, 1), sent)
    assert _due_run(job, p, at(2026, 12, 1, 22, 0), sent) == "late"
    assert len(sent) == 2 and "пропущено 2 дн." in sent[-1]
    assert _due_run(job, p, at(2026, 12, 1, 22, 5), sent) is None


@pytest.mark.parametrize("job", drp.JOBS)
def test_r5_send_fails_no_marker_then_retry(tmp_path, job):
    p = tmp_path / "s.json"
    sent = []
    assert _due_run(job, p, at(2026, 12, 2, 21, 1), sent, ok=False) == "send_failed" and not p.exists()
    assert _due_run(job, p, at(2026, 12, 2, 21, 6), sent) == "sent"
    assert json.loads(p.read_text(encoding="utf-8"))[job]["last_sent_date"] == "2026-12-02" and len(sent) == 2


@pytest.mark.parametrize("how", ["replace", "dump"])
def test_r5_kill_during_state_write_old_file_intact(tmp_path, monkeypatch, how):
    p = tmp_path / "s.json"
    sent = []
    _due_run("daily_report", p, at(2026, 12, 1, 21, 1), sent)
    old = p.read_bytes()
    if how == "replace":
        monkeypatch.setattr(drp.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("killed")))
    else:
        monkeypatch.setattr(drp.json, "dump", lambda *a, **k: (_ for _ in ()).throw(OSError("killed")))
    with pytest.raises(OSError):
        drp.Marker("daily_report", p).mark(drp.Due("daily_report", "2026-12-02", False, 0), at(2026, 12, 2, 21, 1))
    assert p.read_bytes() == old


def test_r5_zone_switch_home_to_road_never_twice(tmp_path):
    p = tmp_path / "s.json"
    sent = []
    _due_run("daily_report", p, at(2026, 12, 2, 21, 1), sent, z=zone("Europe/Riga"))        # 19:01 UTC
    for h, m in ((20, 5), (21, 0), (21, 30), (23, 59)):                                     # now in CET
        assert _due_run("daily_report", p, at(2026, 12, 2, h, m, "Europe/Berlin"), sent, z=zone("Europe/Berlin")) is None
    assert _due_run("daily_report", p, at(2026, 12, 3, 21, 1, "Europe/Berlin"), sent, z=zone("Europe/Berlin")) == "sent"
    assert len(sent) == 2


def test_r5_jobs_have_own_markers(tmp_path):
    p = tmp_path / "s.json"
    sent = []
    _due_run("daily_report", p, at(2026, 12, 2, 21, 1), sent)
    assert _due_run("garmin_evening", p, at(2026, 12, 2, 21, 1), sent, ok=False) == "send_failed"
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d["daily_report"]["last_sent_date"] == "2026-12-02" and "garmin_evening" not in d
    assert _due_run("garmin_evening", p, at(2026, 12, 2, 21, 6), sent) == "sent"


def test_r5_first_run_without_marker_no_backfill(tmp_path):
    sent = []
    assert _due_run("daily_report", tmp_path / "s.json", at(2026, 12, 2, 10, 0), sent) is None and sent == []


def test_r5_bot_wiring_disk_marker_job_not_run_daily(app_run, monkeypatch):
    monkeypatch.setattr(bot.garmin_report, "enabled", lambda: True)
    r = app_run()
    jobs = {j.name: j for j in r.app.job_queue.jobs()}
    assert "daily_check" in jobs and jobs["daily_check"].callback is bot.daily_check_job
    assert "garmin_evening" not in jobs and "garmin_morning" in jobs                # evening = disk marker now


def test_r5_bot_job_sends_both_through_one_helper(app_run, monkeypatch, tmp_path):
    r = app_run()
    monkeypatch.setattr(bot.config, "BASE_DIR", tmp_path, raising=False)
    monkeypatch.setattr(bot.garmin_report, "enabled", lambda: True)
    monkeypatch.setattr(bot.garmin_report, "run", lambda kind: f"Garmin {kind}")
    monkeypatch.setattr(bot.time, "time", lambda: at(2026, 12, 2, 21, 1))
    monkeypatch.setenv("OKO_TZ", "Europe/Riga")
    calls = []
    real = drp.run_due

    async def spy(job, *a, **k):
        calls.append(job)
        return await real(job, *a, **k)
    monkeypatch.setattr(drp, "run_due", spy)
    asyncio.run(_job(r.app, bot.daily_check_job))
    asyncio.run(_job(r.app, bot.daily_check_job))
    assert calls == ["daily_report", "garmin_evening"] * 2
    s = sends(r)
    assert len(s) == 2 and s[0].startswith("Око · отчёт за сутки") and s[1] == "Garmin evening"
    st = json.loads((tmp_path / "daily_report_state.json").read_text(encoding="utf-8"))
    assert set(st) == {"daily_report", "garmin_evening"}


# ============================================================================================ R6 GPU
# fix3 D-19: one fake nvidia-smi for Windows and POSIX. The fake is a .py file started as ONE real child process
# [sys.executable, "-I", <fake>, <nvidia-smi args>] through gpu_query(launcher=...): the same subprocess.run, the
# same 3 s timeout with kill, the same parser as production. No skipif: 0 extra skips on windows-latest.
_LAUNCH = (sys.executable, "-I")


def _fake_smi(tmp_path, body):
    d = tmp_path / "bin_b35"
    d.mkdir(exist_ok=True)
    py = d / "nvidia_smi_fake_b35.py"
    py.write_text(body, encoding="utf-8")
    return str(py)


def _gq(exe, **kw):
    return drp.gpu_query(which=lambda n: exe if n == "nvidia-smi" else None, launcher=_LAUNCH, **kw)


def test_r6_nvidia_smi_hangs_report_in_5s_loop_not_blocked(tmp_path):
    exe = _fake_smi(tmp_path, "import time\ntime.sleep(60)\n")
    src = _src(tmp_path, None)
    src.gpu = lambda: _gq(exe)
    src.gpu_expected = True       # fix3: the old contract "GPU: нет данных" = OKO_GPU_EXPECTED=1 (0 is tested below)
    gaps = []

    async def main():
        stop = False

        async def ticker():
            last = time.monotonic()
            while not stop:
                await asyncio.sleep(0.05)
                gaps.append(time.monotonic() - last)
                last = time.monotonic()
        t = asyncio.ensure_future(ticker())
        t0 = time.monotonic()
        rep = await asyncio.to_thread(drp.build_daily_report, now=at(2026, 12, 2, 21, 0), src=src, zone=zone())
        took = time.monotonic() - t0
        stop = True
        await t
        return rep, took
    rep, took = asyncio.run(main())
    assert took <= 5.0 and _row(rep.text, "GPU:") == "GPU: нет данных" and max(gaps) < 0.5


@pytest.mark.parametrize("body", ["print('garbage')\n", "print('')\n", "import sys\nsys.exit(3)\n",
                                  "print('9999999, 10, 50')\n"])
def test_r6_garbage_or_failure_no_data(tmp_path, body):
    exe = _fake_smi(tmp_path, body)
    assert _gq(exe) is None
    assert drp.gpu_query(which=lambda n: None) is None


def test_r6_sampler_numbers_and_peak(tmp_path):
    exe = _fake_smi(tmp_path, "print('3174, 8192, 54')\n")
    g = _gq(exe)
    assert g == {"used_mb": 3174.0, "total_mb": 8192.0, "temp_c": 54.0}
    ops = tmp_path / "ops.db"
    now = at(2026, 12, 2, 21, 0)
    for i, used in enumerate((1000, 6963, 2000)):
        assert drp.record_gpu(ops, {"used_mb": used, "total_mb": 8192, "temp_c": 50}, now - 300 * i)
    drp.record_gpu(ops, {"used_mb": 8000, "total_mb": 8192, "temp_c": 50}, now - 30 * 3600)   # outside the window
    src = _src(tmp_path, None, gpu=g)
    t = _rep(src, now).text
    assert _row(t, "GPU:") == "GPU: сейчас 3.1 GB / 8.0 GB · пик 6.8 GB (по 3 из 288 замеров) · 54 C"


def test_r6_fix3_fake_receives_the_real_nvidia_smi_arguments(tmp_path):
    """The fake sees exactly the production argv tail; the launcher only prefixes the interpreter."""
    exe = _fake_smi(tmp_path, "import sys\n"
                              "ok = sys.argv[1:] == ['--query-gpu=memory.used,memory.total,temperature.gpu',"
                              " '--format=csv,noheader,nounits']\n"
                              "print('1, 2, 3' if ok else 'bad')\n")
    assert _gq(exe) == {"used_mb": 1.0, "total_mb": 2.0, "temp_c": 3.0}


def test_r6_fix3_production_argv_starts_with_the_binary(monkeypatch):
    """Default launcher is empty: production runs the resolved nvidia-smi itself, no shell, no interpreter."""
    seen = []

    def run(cmd, **kw):
        seen.append((list(cmd), kw.get("shell"), kw.get("timeout")))
        raise OSError("stub")
    monkeypatch.setattr(drp.subprocess, "run", run)
    assert drp.gpu_query(which=lambda n: r"C:\Windows\System32\nvidia-smi.exe") is None
    assert seen == [([r"C:\Windows\System32\nvidia-smi.exe",
                      "--query-gpu=memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                     False, drp.GPU_TIMEOUT_S)]


def test_r6_fix3_no_platform_skip_markers_in_this_file():
    """D-19: R6 must run on windows-latest; a platform skip here would be an UNEXPECTED SKIP in CI."""
    import ast
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    bad = []
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name.startswith("test_r6"):
            for d in n.decorator_list:
                if "skip" in ast.unparse(d):
                    bad.append(n.name)
    assert not bad, bad


# ============================================================================================ R6 fix3: GPU out of the stand
# Operator 02.12 17:03: the laptop's discrete GPU is out of the contour (display on the AMD iGPU). OKO_GPU_EXPECTED=0
# (default): no nvidia-smi / error / "No devices were found" / NVML failure / timeout = the NORMAL state of the stand
# (line says so, "gpu" not in no_data, code not lowered, journal gpu=no_data_expected). OKO_GPU_EXPECTED=1: old rule.
_SC_OK = ("SERVICE_NAME: OkoBot\n        STATE              : 4  RUNNING\n\n"
          "SERVICE_NAME: OkoWatcher\n        STATE              : 4  RUNNING\n\n"
          "SERVICE_NAME: ollama\n        STATE              : 4  RUNNING\n")
_GPU_FAIL = {
    "missing": None,
    "no_devices": "import sys\nprint('No devices were found')\nsys.exit(6)\n",
    "nvml_failed": "import sys\nprint('NVIDIA-SMI has failed because it could not communicate with the NVIDIA driver.')"
                   "\nsys.exit(9)\n",
    "garbage": "print('garbage')\n",
    "timeout": "import time\ntime.sleep(60)\n",
}


def _ok_src(tmp_path, gpu_fn, expected):
    now = at(2026, 12, 2, 21, 0)
    L = [_line(now - 25 * 3600, "INFO", "bot", "start"),
         _line(now - 600, "INFO", "bot", "Response routed to 1: len=5 sha16=0123456789abcdef elapsed_ms=4000")]
    src = _src(tmp_path, L, ollama={"/api/version": {"version": "0.5.7"}, "/api/ps": {"models": []}},
               sc=lambda cmd: _SC_OK)
    src.gpu = gpu_fn
    src.gpu_expected = expected
    return src, now


def _gpu_fn(tmp_path, case):
    if _GPU_FAIL[case] is None:
        return lambda: drp.gpu_query(which=lambda n: None)                     # no nvidia-smi on the PATH
    exe = _fake_smi(tmp_path, _GPU_FAIL[case])
    return lambda: _gq(exe, timeout=1.0)


def test_r6_fix3_control_all_sources_ok_gives_ok(tmp_path):
    """Control for the cases below: with GPU data every source is present -> code ok, no_data empty."""
    src, now = _ok_src(tmp_path, lambda: {"used_mb": 3174.0, "total_mb": 8192.0, "temp_c": 54.0}, True)
    rep = _rep(src, now)
    assert rep.code == "ok" and rep.no_data == [] and rep.gpu == "data"


@pytest.mark.parametrize("case", sorted(_GPU_FAIL))
def test_r6_fix3_gpu_out_of_stand_is_normal(tmp_path, case):
    src, now = _ok_src(tmp_path, _gpu_fn(tmp_path, case), False)
    rep = _rep(src, now)
    assert _row(rep.text, "GPU:") == "GPU: нет данных (штатно: ГП вне контура)"
    assert rep.code == "ok" and rep.no_data == [] and rep.gpu == "no_data_expected"


@pytest.mark.parametrize("case", sorted(_GPU_FAIL))
def test_r6_fix3_gpu_expected_keeps_the_old_rule(tmp_path, case):
    """OKO_GPU_EXPECTED=1: the pre-17:03 contract stays -- no data -> "нет данных", "gpu" in no_data, partial."""
    src, now = _ok_src(tmp_path, _gpu_fn(tmp_path, case), True)
    rep = _rep(src, now)
    assert _row(rep.text, "GPU:") == "GPU: нет данных"
    assert rep.code == "partial" and rep.no_data == ["gpu"] and rep.gpu == "no_data"


@pytest.mark.parametrize("expected", [False, True])
def test_r6_fix3_idle_gpu_is_just_numbers(tmp_path, expected):
    exe = _fake_smi(tmp_path, "print('0, 8192, 35')\n")                         # idle: 0 MiB used
    src, now = _ok_src(tmp_path, lambda: _gq(exe), expected)
    rep = _rep(src, now)
    assert _row(rep.text, "GPU:") == "GPU: сейчас 0.0 GB / 8.0 GB · пик нет данных · 35 C"
    assert rep.code == "ok" and rep.no_data == [] and rep.gpu == "data"


@pytest.mark.parametrize("value,want", [(None, False), ("", False), ("0", False), (" 0 ", False), ("1", True),
                                        ("yes", True), ("2", True)])
def test_r6_fix3_gpu_expected_env(monkeypatch, tmp_path, value, want):
    """Default (unset) = 0 = GPU out of the contour; "1" = expected; any other value -> the stricter rule."""
    if value is None:
        monkeypatch.delenv("OKO_GPU_EXPECTED", raising=False)
    else:
        monkeypatch.setenv("OKO_GPU_EXPECTED", value)
    assert drp.gpu_expected() is want
    src, now = _ok_src(tmp_path, lambda: None, None)                            # None = read the environment
    rep = _rep(src, now)
    assert (rep.code, rep.gpu) == (("partial", "no_data") if want else ("ok", "no_data_expected"))


@pytest.mark.parametrize("expected,gpu,code", [(False, "no_data_expected", "report_ok"), (True, "no_data", "report_partial")])
def test_r6_fix3_journal_records_the_gpu_fact(tmp_path, expected, gpu, code):
    """Honesty: the journal never says "ok by GPU" when there is no GPU data -- it records gpu=no_data_expected."""
    src, now = _ok_src(tmp_path, lambda: None, expected)
    rep = _rep(src, now)
    db = tmp_path / "state" / "consent.db"
    assert drp.journal("кнопка", rep, initiated_by="operator", consent_db=db)
    j = [json.loads(x) for x in rc.journal_for(db).read_text(encoding="utf-8").splitlines()]
    assert j[-1]["fields"]["gpu"] == gpu and j[-1]["fields"]["no_data"] == ("-" if not expected else "gpu")
    assert [r["question_code"] for r in cs.list_entries(db)] == [code]


# ============================================================================================ R7
def test_r7_module_loads_without_tv_camera_lamps_garmin():
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import daily_report; "
            "bad = sorted(m for m in sys.modules if m.split('.')[0].startswith(('tv_', 'camera', 'lamp', 'garmin', "
            "'amb_', 'cam_', 'smartthings', 'midea'))); print(repr(bad))")
    out = subprocess.run([sys.executable, "-c", code, str(SRC)], capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=60,
                         env={**os.environ, "AI_BASE_DIR": os.environ.get("AI_BASE_DIR", "")})
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout.strip().splitlines()[-1] == "[]"


def test_r7_network_only_local_ollama(tmp_path, monkeypatch):
    seen = []

    def spy(self, addr):
        # fix5: record the address the REAL ollama_probe dials, then refuse -- the test never reaches a live Ollama
        # on this machine (selfrun on the PC: 127.0.0.1:11434 is open there) and the result cannot depend on it.
        seen.append(addr)
        raise ConnectionRefusedError("isolated by the test")
    monkeypatch.setattr(socket.socket, "connect", spy)
    src = drp.Sources(log_path=None, ops_path=tmp_path / "ops.db", repo=tmp_path,     # REAL ollama_probe
                      sc_run=_sc_isolated, gpu=lambda: None)                          # fix5: no sc / nvidia-smi
    rep = drp.build_daily_report(now=at(2026, 12, 2, 21, 0), src=src, zone=zone())    # fix2 D-08: fixed time
    assert seen and all(a[:2] == ("127.0.0.1", 11434) for a in seen)
    assert "model" in rep.no_data                                  # refused = "no answer", never "model unloaded"


# ============================================================================================ whitelist + services
@pytest.mark.parametrize("bad", ["192.168.1.20", r"C:\app\logs", "Traceback (most recent call last)", "chat 123456789",
                                 "21:00"])
def test_whitelist_bad_value_assembly_fails_internal(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(drp, "services", lambda run=None: {"OkoBot": bad})
    rep = _rep(_src(tmp_path, None), at(2026, 12, 2, 21, 0))
    assert rep.code == "internal" and f"OkoBot {bad}" not in rep.text and "не собран" in rep.text


def test_services_enumerated_new_and_missing(tmp_path):
    sc = ("SERVICE_NAME: OkoBot\n        STATE              : 4  RUNNING\n\n"
          "SERVICE_NAME: OkoGuard\n        STATE              : 1  STOPPED\n\n"
          "SERVICE_NAME: ollama\n        STATE              : 4  RUNNING\n\n"
          "SERVICE_NAME: Spooler\n        STATE              : 4  RUNNING\n")
    t = _rep(_src(tmp_path, None, sc=lambda cmd: sc), at(2026, 12, 2, 21, 0)).text
    assert _row(t, "Службы:") == "Службы: OkoBot ok · OkoGuard stopped · OkoWatcher нет службы · ollama ok"


# ============================================================================================ journal sec 8
def test_report_journal_line_signed_llm_none(app_run, tmp_path):
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT)])
    db = Path(os.environ["OKO_CONSENT_DB"])
    rows = cs.list_entries(db)
    assert len(rows) == 1 and rows[0]["question_code"] in ("report_partial", "report_ok")
    j = [json.loads(x) for x in rc.journal_for(db).read_text(encoding="utf-8").splitlines()]
    assert j[-1]["initiated_by"] == "operator" and j[-1]["checked_by_model"] == "none"
    assert j[-1]["fields"]["llm"] == "none" and "model" in j[-1]["fields"]["no_data"] and j[-1]["tg_utc"]


_OLLAMA_UP = {"/api/version": {"version": "0.5.7"},
              "/api/ps": {"models": [{"name": "qwen2.5:7b", "size_vram": 5 * 1024 ** 3}]}}


def test_fix5_report_journal_model_loaded_fills_the_model_line(app_run, tmp_path, monkeypatch):
    """fix5: the other side of the line above -- Ollama answers and a model is loaded (fake fetch, no socket):
    'model' is NOT in no_data, the model line names the model and the version, the journal is still llm=none."""
    seen = []
    r = app_run()                                                    # the harness sets "Ollama does not answer" ...
    monkeypatch.setattr(ollama_probe, "_fetch", lambda path, timeout: seen.append(path) or _OLLAMA_UP[path])  # ... up
    _feed(r.app, [_text(1, drp.BTN_REPORT)])
    s = sends(r)
    assert len(s) == 1 and _row(s[0], "Модель:") == "Модель: qwen2.5:7b · Ollama 0.5.7"
    assert "/api/version" in seen and "/api/ps" in seen
    db = Path(os.environ["OKO_CONSENT_DB"])
    j = [json.loads(x) for x in rc.journal_for(db).read_text(encoding="utf-8").splitlines()]
    assert j[-1]["initiated_by"] == "operator" and j[-1]["checked_by_model"] == "none"
    assert j[-1]["fields"]["llm"] == "none" and "model" not in j[-1]["fields"]["no_data"] and j[-1]["tg_utc"]


def test_fix5_report_helper_never_runs_sc_even_on_windows(tmp_path, monkeypatch):
    """fix5: the _src() helper without sc= gives "no data" for services on Windows too (no real `sc query`)."""
    procs = []
    monkeypatch.setattr(drp, "sys", SimpleNamespace(platform="win32", version_info=sys.version_info))
    monkeypatch.setattr(drp.subprocess, "run", lambda *a, **k: procs.append(a) or (_ for _ in ()).throw(OSError()))
    rep = _rep(_src(tmp_path, None), at(2026, 12, 2, 21, 0))
    assert procs == [] and "services" in rep.no_data
    assert drp._sc_all(None) is None and procs and procs[0][0][0] == "sc"     # control: the real path WOULD run sc


def test_fix5_report_harness_never_touches_the_machine(app_run, monkeypatch):
    """fix5: the report pressed through the harness opens no socket to Ollama and starts no process (sc / nvidia-smi),
    whatever runs on this machine -- the journal line test above cannot depend on a live 127.0.0.1:11434."""
    conns, procs = [], []
    real_connect = socket.socket.connect

    def spy_connect(self, addr):
        conns.append(addr)
        return real_connect(self, addr)

    def spy_run(*a, **k):
        procs.append(a[0] if a else k.get("args"))
        raise OSError("no process in this test")
    r = app_run()
    monkeypatch.setattr(socket.socket, "connect", spy_connect)
    monkeypatch.setattr(subprocess, "run", spy_run)
    monkeypatch.setattr(drp, "sys", SimpleNamespace(platform="win32", version_info=sys.version_info))  # Windows sc path
    _feed(r.app, [_text(1, drp.BTN_REPORT)])
    assert len(sends(r)) == 1
    assert not [a for a in conns if isinstance(a, tuple) and a[1:2] == (11434,)]
    assert procs == []
    db = Path(os.environ["OKO_CONSENT_DB"])
    j = [json.loads(x) for x in rc.journal_for(db).read_text(encoding="utf-8").splitlines()]
    assert set(j[-1]["fields"]["no_data"].split(",")) >= {"model", "services"}


# ============================================================================================ log codes
def test_boot_line_logged(app_run, caplog):
    caplog.set_level(logging.INFO)
    app_run()
    assert any(r.getMessage().startswith("[BOOT] pid=") and " sha=" in r.getMessage() for r in caplog.records)


def test_permission_denied_code_logged(caplog):
    import tv_bot_handler
    from oko.execution.command_router import Command, CommandRouter
    caplog.set_level(logging.WARNING)
    with pytest.raises(PermissionError):
        tv_bot_handler._ProbeTV(object()).set_volume
    with pytest.raises(PermissionError):
        CommandRouter.execute(SimpleNamespace(), Command("tv", "off", needs_confirm=True))
    msgs = [r.getMessage() for r in caplog.records if "[ERR: PERMISSION_DENIED]" in r.getMessage()]
    assert len(msgs) == 2


def test_response_routed_has_elapsed_ms(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({7}), raising=False)

    async def none_route(*a, **k):
        return None

    async def logic(*a, **k):
        return "обычный ответ"
    monkeypatch.setattr(bot, "_route_reply", none_route)
    monkeypatch.setattr(bot, "process_logic", logic)
    monkeypatch.setattr(bot, "_safe_last_id", lambda uid: None)
    monkeypatch.setattr(bot, "_tv_mode_active", lambda uid: False)

    class M:
        text = "вопрос"
        from_user = SimpleNamespace(id=7)
        chat = SimpleNamespace(id=7, type="private")

        async def reply_text(self, *a, **k):
            return None
    app = SimpleNamespace(bot_data={"governor": SimpleNamespace(), "dispatcher": None, "input_monitor": None})
    m = M()
    asyncio.run(bot.handle_message(SimpleNamespace(message=m, effective_chat=m.chat), SimpleNamespace(application=app)))
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Response routed"))
    assert drp._ROUTED_RE.match(line).group(1) is not None


# ============================================================================================ shared fast Ollama check
def test_ollama_probe_shapes():
    assert ollama_probe.model_loaded(fetch=lambda p, t: {"models": []}) is False
    assert ollama_probe.model_loaded(fetch=lambda p, t: {"models": [{"name": "m", "size_vram": 1}]}) is True
    assert ollama_probe.model_loaded(fetch=lambda p, t: (_ for _ in ()).throw(OSError())) is None
    with pytest.raises(ValueError):
        ollama_probe._fetch("/api/generate", 1.0)


# fix3 D-20 / D-21: local loopback fake servers (no external host is ever needed); each counts its requests.
class _Hits:
    def __init__(self, handler_body):
        import http.server
        import threading
        hits = self.hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                handler_body(self)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        self.th = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.th.start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _json_ok(body):
    def h(req):
        data = json.dumps(body).encode()
        req.send_response(200)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(data)))
        req.end_headers()
        req.wfile.write(data)
    return h


def _fresh_probe(name):
    """A NEW instance of src/ollama_probe.py imported now (current env), outside sys.modules['ollama_probe']: the
    module-level opener is built under the env set by the test, as on a PC that starts with a proxy configured."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, str(SRC / "ollama_probe.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_fix3_d21_ollama_probe_never_follows_a_redirect(monkeypatch, code):
    other = _Hits(_json_ok({"version": "evil", "models": [{"name": "evil", "size_vram": 1}]}))

    def redirect(req):
        req.send_response(code)
        req.send_header("Location", f"http://127.0.0.1:{other.port}{req.path}")
        req.send_header("Content-Length", "0")
        req.end_headers()
    first = _Hits(redirect)
    try:
        for k in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
            monkeypatch.delenv(k, raising=False)
        probe = _fresh_probe("ollama_probe_fix3_d21")
        monkeypatch.setattr(probe, "BASE", f"http://127.0.0.1:{first.port}")
        assert probe.version() is None                       # 3xx = failed probe ("no answer")
        assert probe.loaded() is None and probe.model_loaded() is None
        assert first.hits == ["/api/version", "/api/ps", "/api/ps"]
        assert other.hits == []                              # the Location host/port was never contacted
        with pytest.raises(urllib.error.HTTPError):
            probe._fetch("/api/version", 1.0)
        assert other.hits == []
    finally:
        first.close()
        other.close()


def test_fix3_d21_shared_opener_refuses_redirects():
    """The module the bot really imports (sys.modules['ollama_probe']) has the refusing handler in its opener."""
    assert any(isinstance(h, ollama_probe._NoRedirect) for h in ollama_probe._OPENER.handlers)
    assert not any(type(h) is urllib.request.HTTPRedirectHandler for h in ollama_probe._OPENER.handlers)


@pytest.mark.parametrize("keys", [("http_proxy",), ("HTTP_PROXY",), ("all_proxy",), ("ALL_PROXY",),
                                  ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")])
def test_fix3_d20_ollama_probe_ignores_proxy_env(monkeypatch, keys):
    proxy = _Hits(_json_ok({"version": "via-proxy", "models": [{"name": "proxy", "size_vram": 1}]}))
    target = _Hits(_json_ok({"version": "0.9.0", "models": []}))
    try:
        for k in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
            monkeypatch.delenv(k, raising=False)
        for k in keys:
            monkeypatch.setenv(k, f"http://127.0.0.1:{proxy.port}")
        probe = _fresh_probe("ollama_probe_fix3_d20")        # opener built while the proxy env is set
        monkeypatch.setattr(probe, "BASE", f"http://127.0.0.1:{target.port}")
        assert probe.version() == "0.9.0" and probe.model_loaded() is False
        assert target.hits == ["/api/version", "/api/ps"]
        assert proxy.hits == []                              # never sent through the proxy
    finally:
        proxy.close()
        target.close()


@pytest.mark.parametrize("loaded,calls", [(False, 0), (True, 1), (None, 1)])
def test_tolk_fast_model_not_loaded(tmp_path, monkeypatch, loaded, calls):
    monkeypatch.setattr(sandbox_talk, "MODEL_LOADED", lambda: loaded)
    n = []

    async def llm(prompt, timeout=None, system_prompt=None, options=None):
        n.append(1)
        return "ответ модели"
    st = sandbox_talk.TalkState()
    st.start(5)
    j = tmp_path / "sessions.jsonl"
    t0 = time.monotonic()
    out = asyncio.run(sandbox_talk.answer(st, 5, "мысль вслух про день", llm, journal=j))
    assert len(n) == calls and time.monotonic() - t0 < 5
    if loaded is False:
        assert sandbox_talk.T_SAVED_NO_MODEL in out and "Ollama: модели нет в памяти" in out
        rows = [json.loads(x) for x in j.read_text(encoding="utf-8").splitlines()]
        assert len(rows) == 1 and "мысль вслух про день" in json.dumps(rows[0], ensure_ascii=False)   # corpus kept


def test_tolk_fast_check_wired_by_the_bot_to_the_shared_probe():
    assert bot.sandbox_talk.MODEL_LOADED is ollama_probe.model_loaded       # one helper for the report and TOLK


@pytest.mark.parametrize("models,calls", [([], 0), ([{"name": "qwen2.5:7b", "size_vram": 5 * 1024 ** 3}], 1)])
def test_fix6_tolk_end_to_end_real_probe_fake_ollama_answer(tmp_path, monkeypatch, models, calls):
    """NOTE of the fix5 review: the REAL wiring end to end -- bot.sandbox_talk.MODEL_LOADED (= the real
    ollama_probe.model_loaded) -> ollama_probe.loaded -> the module's _fetch, faked here with Ollama's /api/ps answer.
    Ollama up with no model -> TOLK answers "записано, модель не загружена" without calling the model; with a model
    in memory -> the model is called. No network: _fetch is the only transport of the probe."""
    asked = []

    def fetch(path, timeout):
        asked.append(path)
        return {"models": models}
    monkeypatch.setattr(ollama_probe, "_fetch", fetch)
    probe = bot.sandbox_talk.MODEL_LOADED
    assert probe is ollama_probe.model_loaded                                  # the real helper, not a lambda
    n = []

    async def llm(prompt, timeout=None, system_prompt=None, options=None):
        n.append(1)
        return "ответ модели"
    st = sandbox_talk.TalkState()
    st.start(5)
    out = asyncio.run(sandbox_talk.answer(st, 5, "мысль вслух про вечер", llm, journal=tmp_path / "s.jsonl"))
    assert asked == ["/api/ps"] and len(n) == calls
    assert (sandbox_talk.T_SAVED_NO_MODEL in out) is (calls == 0)


def test_model_name_with_colon_digits_is_not_a_clock_time(tmp_path):
    """llama3:70b must not read as a clock time without a zone label (the report would drop to internal)."""
    rep = _rep(_src(tmp_path, None, ollama={"/api/version": {"version": "0.5.7"},
                                            "/api/ps": {"models": [{"name": "llama3:70b", "size_vram": 1}]}}),
               at(2026, 12, 2, 21, 0))
    assert rep.code != "internal" and _row(rep.text, "Модель:") == "Модель: llama3:70b · Ollama 0.5.7"


# ============================================================================================ fix2 (Revizor D-02 / D-06 / D-07)
@pytest.fixture
def touch_spy(monkeypatch):
    """Counts calls of bot._touch_activity (set BEFORE main(), so main() registers the spy and the report handlers
    call it by name) and starts the sleep timer from 0.0 -- no clock is read by the test."""
    calls = []
    orig = bot._touch_activity

    async def spy(update, context):
        calls.append(getattr(getattr(update, "effective_user", None), "id", None))
        return await orig(update, context)
    monkeypatch.setattr(bot, "_touch_activity", spy)
    monkeypatch.setitem(bot._sleep_state, "last_activity", 0.0)
    return calls


def test_fix2_d02_owner_text_reaches_touch_activity_once_on_real_process_update(app_run, touch_spy):
    """D-02 (M7): the report intercept in group -1 must not swallow ordinary text -- the owner's text in the private
    chat reaches _touch_activity exactly once and moves last_activity (the real Application.process_update)."""
    r = app_run()
    _feed(r.app, [_text(1, "привет, как дела")])
    assert touch_spy == [OWNER]
    assert bot._sleep_state["last_activity"] > 0.0
    assert app_run.spies["build"] == []                                  # not a report


def test_fix2_d02_report_button_is_intercepted_and_counts_as_owner_activity(app_run, touch_spy):
    """The exact button text: intercepted before router / LLM / memory (one report) AND counted as the owner's
    activity once (M7: the Operator pressing the button is live interaction; sleep must not start under it)."""
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT)])
    sp = app_run.spies
    assert len(sends(r)) == 1 and len(sp["build"]) == 1 and sp["router"] == sp["logic"] == sp["memory"] == 0
    assert touch_spy == [OWNER] and bot._sleep_state["last_activity"] > 0.0


@pytest.mark.parametrize("who", ["stranger", "owner_in_group"])
def test_fix2_d02_foreign_text_does_not_move_activity(app_run, touch_spy, who):
    r = app_run()
    kw = {"user": 111} if who == "stranger" else {"chat_type": "group", "chat_id": -100500}
    _feed(r.app, [_text(1, "привет", **kw), _text(2, drp.BTN_REPORT, **kw)])
    assert bot._sleep_state["last_activity"] == 0.0 and sends(r) == []


def test_fix2_d02_mutation_old_registration_swallows_text(app_run, touch_spy, monkeypatch):
    """In-test mutation: the old group -1 filter (any text) -> the owner's text never reaches _touch_activity."""
    from telegram.ext import filters
    monkeypatch.setattr(bot, "REPORT_TEXT_FILTER", filters.TEXT & ~filters.COMMAND)
    r = app_run()
    _feed(r.app, [_text(1, "привет, как дела")])
    assert touch_spy == [] and bot._sleep_state["last_activity"] == 0.0   # the liar above would be red


@pytest.mark.parametrize("kw", [{"user": 111}, {"chat_type": "group", "chat_id": OWNER},
                                {"chat_type": "group", "chat_id": -100500}, {"chat_type": "private", "chat_id": 111}])
def test_fix2_d06_foreign_report_press_zero_telegram_api(app_run, touch_spy, kw):
    """D-06: a foreign / forged press of the report button -> 0 Telegram API calls (no answerCallbackQuery)."""
    r = app_run()
    _feed(r.app, [_cb(1, drp.CB_REPORT, **kw), _cb(2, "dr:report;tv_off", **kw)])
    assert r.api == [] and app_run.spies["build"] == [] and bot._sleep_state["last_activity"] == 0.0


def test_fix2_d06_owner_press_is_answered_once(app_run, touch_spy):
    r = app_run()
    _feed(r.app, [_cb(1, drp.CB_REPORT)])
    assert [e for e, _d in r.api].count("answerCallbackQuery") == 1 and len(sends(r)) == 1
    assert touch_spy == [OWNER] and bot._sleep_state["last_activity"] > 0.0


def test_fix2_d07_press_gate_forged_group_with_owner_chat_id_refused(app_run):
    """D-07: chat.id == owner but chat.type == group (forged): PressGate.owner_ok refuses -> no report, no API."""
    assert drp.PressGate.owner_ok(OWNER, OWNER, "private", OWNER) is True
    for t in ("group", "supergroup", "channel", "", None):
        assert drp.PressGate.owner_ok(OWNER, OWNER, t, OWNER) is False, t
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT, chat_type="group", chat_id=OWNER), _cb(2, drp.CB_REPORT, chat_type="group",
                                                                                  chat_id=OWNER)])
    assert r.api == [] and app_run.spies["build"] == []


def test_fix2_d07_mutation_chat_type_dropped_forged_group_gets_report(app_run, monkeypatch):
    monkeypatch.setattr(drp.PressGate, "owner_ok",
                        staticmethod(lambda u, c, t, o: type(o) is int and o > 0 and u == o and c == o))
    r = app_run()
    _feed(r.app, [_text(1, drp.BTN_REPORT, chat_type="group", chat_id=OWNER)])
    assert len(sends(r)) == 1                                  # without the type check the liar above would be red


# ============================================================================================ fix3: stand rule (Operator 02.12 17:03)
def test_fix3_b35_new_modules_never_pull_load_or_generate_ollama_models():
    """GPU out of the stand: the B35 modules only PROBE Ollama on loopback (/api/version, /api/ps -- /api/ps lists, it
    loads nothing); no pull / generate / chat / create / keep_alive / "ollama run" anywhere in them."""
    import re
    bad = re.compile(r"/api/(generate|pull|chat|create|embed|embeddings|push|copy)\b|keep_alive|ollama\s+(run|pull|serve)",
                     re.IGNORECASE)
    hits = []
    for name in ("daily_report.py", "ollama_probe.py", "kpp.py", "kpp_bot.py", "beacon.py", "receipts.py",
                 "shell_channel.py"):
        p = SRC / name
        if p.is_file():
            for i, ln in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if bad.search(ln):
                    hits.append(f"{name}:{i}")
    assert hits == []
    assert ollama_probe.BASE == "http://127.0.0.1:11434"
    with pytest.raises(ValueError):
        ollama_probe._fetch("/api/pull", 1.0)
