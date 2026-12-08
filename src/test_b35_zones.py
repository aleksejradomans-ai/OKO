"""B35 fix pass, Operator Q2 = [1] (02.12 12:23 CET): zones by home / road topology.

OKO_TZ_HOME = Europe/Riga, OKO_TZ_ROAD = Europe/Berlin (values come from the run step spec, not from this file),
chosen by the home / road topology of data/net_context.json (receipts.operator_zone). An explicit OKO_TZ overrides.
No topology -> UTC with the label "UTC" (never the PC local zone, never a default city).
Checks the decision function, the default path (AI_BASE_DIR/net_context.json, os.environ) and the shown receipt
time (KPP receipt, report header, TOLK stamp). Standard library + project modules only; no network.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path

import pytest

import kpp
import receipts as rc

UTC = dt.timezone.utc
WINTER = dt.datetime(2026, 12, 2, 11, 0, 0, tzinfo=UTC)     # Riga EET +2, Berlin CET +1
SUMMER = dt.datetime(2026, 7, 1, 11, 0, 0, tzinfo=UTC)      # Riga EEST +3, Berlin CEST +2
RUN_SPEC = {"OKO_TZ_HOME": "Europe/Riga", "OKO_TZ_ROAD": "Europe/Berlin"}   # = part_fix/RUN_SPEC_zones.txt


def _net(tmp_path: Path, *, home: bool, name: str = "net_context.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps({"current": "gwA", "home": ["gwA"] if home else ["gwB"]}), encoding="utf-8")
    return p


@pytest.mark.parametrize("when,label,hhmm", [(WINTER, "EET", "13:00"), (SUMMER, "EEST", "14:00")])
def test_q2_home_topology_gives_riga_label(tmp_path, when, label, hhmm):
    z = rc.operator_zone(dict(RUN_SPEC), _net(tmp_path, home=True))
    assert z.source == "topology_home" and z.label(when) == label
    assert rc.hm(when, z) == f"{hhmm} {label}"


@pytest.mark.parametrize("when,label,hhmm", [(WINTER, "CET", "12:00"), (SUMMER, "CEST", "13:00")])
def test_q2_road_topology_gives_berlin_label(tmp_path, when, label, hhmm):
    z = rc.operator_zone(dict(RUN_SPEC), _net(tmp_path, home=False))
    assert z.source == "topology_road" and z.label(when) == label
    assert rc.hm(when, z) == f"{hhmm} {label}"


@pytest.mark.parametrize("home", [True, False])
def test_q2_explicit_oko_tz_overrides_topology(tmp_path, home):
    z = rc.operator_zone(dict(RUN_SPEC, OKO_TZ="UTC"), _net(tmp_path, home=home))
    assert z.source == "setting" and z.label(WINTER) == "UTC"
    z2 = rc.operator_zone(dict(RUN_SPEC, OKO_TZ="Europe/Berlin"), _net(tmp_path, home=True))
    assert z2.source == "setting" and z2.label(WINTER) == "CET"          # home network, but the setting wins


@pytest.mark.parametrize("content", [None, "", "{}", "not json", json.dumps({"home": ["gwA"]}),
                                     json.dumps({"current": "", "home": ["gwA"]}), json.dumps([1, 2])])
def test_q2_no_topology_gives_labelled_utc_never_a_guess(tmp_path, monkeypatch, content):
    monkeypatch.setenv("TZ", "Asia/Tokyo")                    # the PC local zone must never leak in
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        p = tmp_path / "net_context.json"
        if content is not None:
            p.write_text(content, encoding="utf-8")
        z = rc.operator_zone(dict(RUN_SPEC), p)
        assert z.source == "utc_unset" and z.label(WINTER) == "UTC"
        assert rc.hm(WINTER, z) == "11:00 UTC"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()


def test_q2_topology_without_the_zone_value_is_utc_not_riga(tmp_path):
    """Spec values missing (run step not applied) -> UTC labelled, not the former Riga default."""
    assert rc.operator_zone({}, _net(tmp_path, home=True)).label(WINTER) == "UTC"
    assert rc.operator_zone({"OKO_TZ_HOME": "Europe/Riga"}, _net(tmp_path, home=False)).label(WINTER) == "UTC"


def test_q2_default_path_reads_ai_base_dir_and_process_env(tmp_path, monkeypatch):
    """operator_zone() without arguments = what kpp / daily_report / beacon / bot use: os.environ +
    AI_BASE_DIR/net_context.json (the same data dir as net_context.STATE_PATH)."""
    monkeypatch.setenv("AI_BASE_DIR", str(tmp_path))
    monkeypatch.delenv("OKO_TZ", raising=False)
    for k, v in RUN_SPEC.items():
        monkeypatch.setenv(k, v)
    _net(tmp_path, home=True)
    assert rc.default_net_state() == tmp_path / "net_context.json"
    assert rc.operator_zone().label(WINTER) == "EET"
    _net(tmp_path, home=False)                                 # the PC moved to a road network
    assert rc.operator_zone().label(WINTER) == "CET"
    (tmp_path / "net_context.json").unlink()
    assert rc.operator_zone().label(WINTER) == "UTC"


def test_q2_net_context_module_writes_the_shape_operator_zone_reads(tmp_path):
    """The topology file is written by src/net_context.py (keys current / home); is_home there and the zone choice
    here agree on the same state."""
    import net_context as nc
    state = {"current": "gwA", "home": ["gwA"]}
    assert nc.is_home(state, state["current"])
    p = tmp_path / "n.json"
    p.write_text(json.dumps(state), encoding="utf-8")
    assert rc.operator_zone(dict(RUN_SPEC), p).source == "topology_home"
    state["home"] = []
    assert not nc.is_home(state, state["current"])
    p.write_text(json.dumps(state), encoding="utf-8")
    assert rc.operator_zone(dict(RUN_SPEC), p).source == "topology_road"


@pytest.mark.parametrize("home,label", [(True, "EET"), (False, "CET")])
def test_q2_shown_receipt_time_follows_topology(tmp_path, monkeypatch, home, label):
    monkeypatch.setenv("AI_BASE_DIR", str(tmp_path))
    monkeypatch.delenv("OKO_TZ", raising=False)
    for k, v in RUN_SPEC.items():
        monkeypatch.setenv(k, v)
    _net(tmp_path, home=home)
    assert kpp.fmt_time(WINTER).endswith(f" {label}")          # KPP receipt / card time with the zone label
    txt = rc.build("push", {"job": "selfrun", "state": "started", "code": "started"}, when=WINTER,
                   zone=rc.operator_zone())
    assert f" {label}" in txt, txt



# ============================================================================================ fix2 D-09 (Garmin)
def _garmin_zones(tmp_path, monkeypatch, topology):
    """-> (zone key of the 08:00 morning job built by the REAL bot.main(), zone key of the 21:00 evening run_due of the
    REAL bot.daily_check_job). Telegram API faked, no network; the job queue call is captured, not scheduled."""
    import asyncio
    from types import SimpleNamespace
    from telegram.ext import Application, ExtBot, JobQueue
    import bot
    monkeypatch.delenv("OKO_TZ", raising=False)
    for k, v in RUN_SPEC.items():
        monkeypatch.setenv(k, v)
    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setenv("AI_BASE_DIR", str(base))
    if topology is not None:
        _net(base, home=(topology == "home"))
    monkeypatch.setenv("OKO_CONSENT_DB", str(tmp_path / "state" / "consent.db"))
    monkeypatch.setattr(bot.garmin_report, "enabled", lambda: True)
    monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({7700770077}), raising=False)
    monkeypatch.setattr(Application, "run_polling", lambda self, *a, **k: None)

    async def fake_post(self, endpoint, data=None, *a, **k):
        return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"} if endpoint == "getMe" else True
    monkeypatch.setattr(ExtBot, "_post", fake_post)
    daily = {}
    orig_daily = JobQueue.run_daily

    def run_daily(self, callback, time, *a, **k):
        if k.get("name") == "garmin_morning":
            daily["time"] = time
            return None
        return orig_daily(self, callback, time, *a, **k)
    monkeypatch.setattr(JobQueue, "run_daily", run_daily)
    bot.main()
    monkeypatch.setattr(bot.config, "BASE_DIR", tmp_path, raising=False)      # after start-up (registry root)
    evening = {}

    async def run_due(job, marker, build, send, **kw):
        evening[job] = kw.get("zone")
        return None
    monkeypatch.setattr(bot.daily_report, "run_due", run_due)
    asyncio.run(bot.daily_check_job(SimpleNamespace(bot=None)))
    m = daily["time"]
    assert m.hour == 8 and m.minute == 0 and m.tzinfo is not None
    e = evening["garmin_evening"]
    assert e is not None, "the evening must pass the zone explicitly (one rule), not rely on a default"
    return str(m.tzinfo), str(e.tz)


@pytest.mark.parametrize("topology,expected", [(None, "UTC"), ("home", "Europe/Riga"), ("road", "Europe/Berlin")])
def test_fix2_d09_garmin_morning_and_evening_same_zone_rule(tmp_path, monkeypatch, topology, expected):
    """D-09: the 08:00 morning and the 21:00 evening Garmin summaries use ONE zone rule (receipts.operator_zone):
    home topology -> Riga, road -> Berlin, no topology -> labelled UTC (Operator Q2 / RUN_SPEC rule 3; the old
    morning default "Europe/Riga or the PC zone" of garmin_report.tz() is gone). Mutation (morning back to
    garmin_report.local_time(8)) -> red in the no-topology / road cases."""
    morning, evening = _garmin_zones(tmp_path, monkeypatch, topology)
    assert morning == evening == expected, (morning, evening)
