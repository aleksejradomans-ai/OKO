"""B35 part 7 (task_b35_FINAL sec 2 step 7; addendum1 sec 4-5): activity beacon. UX only, never a security control.
LED state from the heartbeat AGE (never a remembered state), job counter decremented in finally, push only on a
significant change (coalesced 60 s), heartbeat-lost alert from the OUTSIDE watcher (OkoWatcher = src/run_system.py):
a real child process plays the bot and is killed. The «БОЕВС» label clip is checked on the real Shell (offscreen Qt)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import beacon
import kpp
import kpp_bot
import receipts as rc
from test_b35_kpp import OWNER, card, ctx, env  # noqa: F401 -- part-5 fixture and fakes
from test_b35_kpp import receipts as kpp_receipts
from test_b35_kpp import b35_no_machine_zone  # noqa: F401 -- fix6 D-28: autouse, machine OKO_TZ* removed

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 2, 9, 0, tzinfo=UTC)


def touch(p: Path, age: float):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("", encoding="utf-8")
    t = time.time() - age
    os.utime(p, (t, t))


# ================================================================================ LED state from age
@pytest.mark.parametrize("age,jobs,want", [(5, 0, "steady"), (5, 2, "blinking"), (119, 1, "blinking"),
                                           (121, 0, "alarm"), (121, 3, "alarm"), (None, 0, "alarm"), (None, 4, "alarm")])
def test_led_state_from_age(age, jobs, want):
    assert beacon.led_state(age, jobs, 120) == want


def test_led_stale_heartbeat_with_remembered_on_is_alarm(tmp_path):
    touch(tmp_path / "bot.heartbeat", 10)
    (tmp_path / "beacon_jobs.json").write_text(json.dumps({"active": 2}), encoding="utf-8")
    assert beacon.beacon_now(tmp_path, fresh_s=120) == "blinking"
    touch(tmp_path / "bot.heartbeat", 500)                 # the bot died with a job "on": the file still says 2
    assert beacon.beacon_now(tmp_path, fresh_s=120) == "alarm"
    (tmp_path / "bot.heartbeat").unlink()
    assert beacon.beacon_now(tmp_path, fresh_s=120) == "alarm"


# ================================================================================ counter in finally
def test_job_raises_counter_back_to_zero(tmp_path):
    j = beacon.Jobs(tmp_path / "beacon_jobs.json")
    with pytest.raises(RuntimeError):
        with j.job("selfrun"):
            assert beacon.read_active(tmp_path / "beacon_jobs.json") == 1
            with j.job("daily_report"):
                assert beacon.read_active(tmp_path / "beacon_jobs.json") == 2
                raise RuntimeError("boom")
    assert j.active == 0 and beacon.read_active(tmp_path / "beacon_jobs.json") == 0


def test_jobs_reset_at_start(tmp_path):
    f = tmp_path / "beacon_jobs.json"
    f.write_text(json.dumps({"active": 5}), encoding="utf-8")       # left by a dead process
    beacon.Jobs(f)
    assert beacon.read_active(f) == 0


def test_kpp_launch_counts_as_job_and_decrements_on_failure(env, monkeypatch):
    c = card(env)
    context = ctx(env)
    jobs = beacon.Jobs(env.tmp / "beacon_jobs.json")
    seen = []
    pushed = []

    async def send(text):
        pushed.append(str(text))
        return True
    context.application.bot_data.update(beacon_jobs=jobs, beacon_push=beacon.BotPusher(send))
    real = env.launcher.__call__

    def watching(*a, **k):
        seen.append(beacon.read_active(env.tmp / "beacon_jobs.json"))
        return real(*a, **k)
    env.launcher.__call__ = watching
    monkeypatch.setattr(env.k, "launcher", watching)
    d = env.k.press(f"kp:{c.nonce}", user_id=OWNER, chat_id=OWNER, chat_type="private", owner_id=OWNER)
    asyncio.run(kpp_bot._run(context.application, context.bot, OWNER, env.k, d, None))
    assert seen == [1] and jobs.active == 0
    assert len(pushed) == 1 and "запущено" in pushed[0] and "PUSH-" in pushed[0]
    r = kpp_receipts(context)
    assert len(r) == 1 and "код ok" in r[0] and "KPP-" in r[0]          # finished = the receipt (code + id)
    c2 = card(env, block="b36")
    d2 = env.k.press(f"kp:{c2.nonce}", user_id=OWNER, chat_id=OWNER, chat_type="private", owner_id=OWNER)
    monkeypatch.setattr(env.k, "launch", lambda d: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        asyncio.run(kpp_bot._run(context.application, context.bot, OWNER, env.k, d2, None))
    assert jobs.active == 0 and beacon.read_active(env.tmp / "beacon_jobs.json") == 0


# ================================================================================ push: significant + coalesced
class Clk:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_push_coalesced_within_60s():
    sent = []

    async def send(text):
        sent.append(text)
        return True
    clk = Clk()
    p = beacon.BotPusher(send, beacon.Coalescer(clock=clk))
    for _ in range(5):
        asyncio.run(p.push("selfrun", "started", "started", when=T0, zone=rc.UTC_ZONE))
    assert len(sent) == 1
    clk.t += 59
    asyncio.run(p.push("selfrun", "started", "started", when=T0, zone=rc.UTC_ZONE))
    assert len(sent) == 1
    clk.t += 2
    asyncio.run(p.push("selfrun", "started", "started", when=T0, zone=rc.UTC_ZONE))
    asyncio.run(p.push("run", "started", "started", when=T0, zone=rc.UTC_ZONE))
    assert len(sent) == 3


def test_push_finished_needs_receipt_code_and_zone_label():
    with pytest.raises(rc.ReceiptError):
        beacon.push_text("selfrun", "finished", "started", when=T0, zone=rc.UTC_ZONE)     # not a receipt code
    with pytest.raises(rc.ReceiptError):
        beacon.push_text("selfrun", "failed", "heartbeat_lost", when=T0, zone=rc.UTC_ZONE)  # not a receipt code
    with pytest.raises(rc.ReceiptError):
        beacon.push_text("selfrun", "finished", "script_red", when=T0, zone=rc.UTC_ZONE)  # finished != failed
    from zoneinfo import ZoneInfo
    t = beacon.push_text("selfrun", "failed", "script_red", when=T0, zone=rc.Zone(ZoneInfo("Europe/Berlin"), "setting"))
    assert "10:00:00 CET" in t and t.rid.startswith("PUSH-") and "код script_red" in t


# ================================================================================ outside watcher, real killed process
BOT_SCRIPT = ("import os, sys, time\np = sys.argv[1]\nwhile True:\n    open(p, 'a').close()\n"
              "    os.utime(p, None)\n    time.sleep(0.05)\n")


def test_watcher_alert_when_bot_process_killed(tmp_path):
    hb = tmp_path / "bot.heartbeat"
    script = tmp_path / "fake_bot_b35.py"
    script.write_text(BOT_SCRIPT, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-I", str(script), str(hb)])
    sent = []
    try:
        t0 = time.time()
        while not hb.exists() and time.time() - t0 < 10:
            time.sleep(0.05)
        w = beacon.HeartbeatWatch(hb, lambda status, text: sent.append((status, str(text))) or True, fresh_s=1.0,
                                  zone=rc.UTC_ZONE)
        for _ in range(10):
            assert w.tick() is None                            # fresh: no push
            time.sleep(0.05)
        proc.kill()
        proc.wait(5)
        killed = time.time()
        while not sent and time.time() - killed < 5:
            w.tick()
            time.sleep(0.05)
        assert sent and sent[0][0] == "RED" and "heartbeat потерян" in sent[0][1]
        assert time.time() - killed <= 1.0 + 0.5                # within the freshness timeout (+ tick)
        assert "UTC" in sent[0][1] and "heartbeat_lost" in sent[0][1]
        for _ in range(5):
            w.tick()
        assert len(sent) == 1                                  # one alert, not one per tick
        proc = subprocess.Popen([sys.executable, "-I", str(script), str(hb)])
        t1 = time.time()
        while len(sent) < 2 and time.time() - t1 < 5:
            w.tick()
            time.sleep(0.05)
        assert sent[1][0] == "GREEN" and "heartbeat восстановлен" in sent[1][1]
    finally:
        proc.kill()
        proc.wait(5)


def test_watcher_flapping_lost_coalesced(tmp_path):
    hb = tmp_path / "bot.heartbeat"
    clk = Clk()
    clk.t = time.time()
    sent = []
    w = beacon.HeartbeatWatch(hb, lambda s, t: sent.append(s) or True, fresh_s=10, clock=lambda: clk.t,
                              zone=rc.UTC_ZONE)
    assert w.tick() == "lost"                 # no heartbeat at all at watcher start
    touch(hb, 0)
    clk.t = time.time()
    assert w.tick() == "restored"
    touch(hb, 30)
    clk.t = time.time() + 1
    w.tick()
    assert sent == ["RED", "GREEN"]           # 2nd lost within 60 s: coalesced
    clk.t += 61
    touch(hb, 0)
    clk.t = time.time() + 61
    w.tick()
    assert sent == ["RED", "GREEN"]


def test_okowatcher_main_loop_raises_the_alert_not_the_bot(monkeypatch, tmp_path):
    """run_system.main() (OkoWatcher service) with stubbed file observers: no bot heartbeat -> one RED push."""
    import run_system
    sent = []
    monkeypatch.setattr(beacon, "notify_sender", lambda env_path: (lambda s, t: sent.append((s, str(t))) or True))
    monkeypatch.setattr(run_system.config, "BASE_DIR", tmp_path, raising=False)

    class Obs:
        def schedule(self, *a, **k):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, *a):
            pass
    monkeypatch.setattr(run_system, "Observer", Obs)
    monkeypatch.setattr(run_system, "StagingRepository", lambda: SimpleNamespace(setup_database=lambda: None))
    monkeypatch.setattr(run_system, "StagingManager", lambda *a, **k: object())
    monkeypatch.setattr(run_system, "_schedule_existing", lambda h, p: 0)
    monkeypatch.setattr(run_system, "OKO_RAG_DIR", tmp_path / "rag")
    monkeypatch.setattr(run_system.oko_logger, "setup_logging", lambda *a, **k: None)
    n = {"i": 0}

    def sleep(_s):
        n["i"] += 1
        if n["i"] > 12:
            raise KeyboardInterrupt
    monkeypatch.setattr(run_system.time, "sleep", sleep)
    run_system.main()
    assert [s for s, _t in sent] == ["RED"] and "heartbeat потерян" in sent[0][1]


# ================================================================================ tray of the Oko window
class FakeTray:
    def __init__(self):
        self.icons, self.tips = [], []

    def setIcon(self, i):
        self.icons.append(i)

    def setToolTip(self, t):
        self.tips.append(t)


def test_tray_beacon_steady_blinking_alarm(tmp_path):
    pytest.importorskip("PyQt6.QtWidgets")
    import oko_shell
    tray = FakeTray()
    led = oko_shell.TrayBeacon(tray, tmp_path, icon_fn=lambda c: c, fresh_s=120)
    touch(tmp_path / "bot.heartbeat", 1)
    beacon.Jobs(tmp_path / "beacon_jobs.json")
    assert led.tick() == "steady" and tray.icons[-1] == beacon.COLORS["steady"]
    (tmp_path / "beacon_jobs.json").write_text(json.dumps({"active": 1}), encoding="utf-8")
    states = [led.tick() for _ in range(4)]
    assert states == ["blinking"] * 4 and {beacon.COLORS["steady"], beacon.COLORS["dim"]} <= set(tray.icons)
    touch(tmp_path / "bot.heartbeat", 999)                         # remembered "on" in the file, heartbeat stale
    assert led.tick() == "alarm" and tray.icons[-1] == beacon.COLORS["alarm"] and "нет heartbeat" in tray.tips[-1]


@pytest.fixture
def qapp():
    pytest.importorskip("PyQt6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("compact", [True, False])
def test_mode_button_label_fits_after_redraw(qapp, tmp_path, compact):
    """«БОЕВС»: a long status line in the pill squeezed the mode button below its label width."""
    from PyQt6.QtCore import QSettings
    import oko_shell
    import shell_client as sc
    sh = oko_shell.Shell(QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat), None)
    sh.show()
    sh.pill_line.setText("связь OPEN · модель qwen2.5:7b-instruct-q4 · Ollama 0.5.7 · OkoBot ok · OkoWatcher ok · "
                         "запросы 37 · 4.2 s · VRAM 3.1 GB")
    sh.set_compact(compact)
    for mode_reply in (None, "talk", "combat", "talk"):
        if mode_reply == "talk":
            sh.mode.update("/talk", [sandbox_talk_on()])
        elif mode_reply == "combat":
            sh.mode.update("/lock", ["🔒 Режим БОЕВОЙ"])
        sh._render_mode()
        for _ in range(3):
            qapp.processEvents()
        b = sh.pill_mode if compact else sh.b_mode
        fm = b.fontMetrics()
        need = max(fm.horizontalAdvance(t) for t in sc.MODE_TEXT.values()) + 2 * 10
        assert b.width() >= need, (b.text(), b.width(), need)
    sh.close()


def sandbox_talk_on():
    import sandbox_talk
    return sandbox_talk.T_ON
