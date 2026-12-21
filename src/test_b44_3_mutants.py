"""B44-3 (audit B44 part 1, LOW): seven mutants of package 1 survived -- the properties of the claims were held by the
code only. One liar with DISTINGUISHING data per property (rule 25: the property, not the reproduced case):
- D3c monitor counts UNCHECKED in the monotonic total -> grace «passes» on judge failures;
- D2e the capture box of registry is process-wide -> a concurrent PASS of another task closes the probe;
- D4b a naive consent time read as LOCAL time -> invisible in CI (TZ=UTC), caught only with TZ != UTC;
- D5c refresh_state lets the disk roll back an unsaved (dirty) key;
- D5e dirty keys are never cleared after a successful write -> stay over the disk forever;
- D6e the shadow journal is written without OKO_SIGMA_SHADOW in LIVE.
D2f -- equivalent (audit §1), no liar.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import time
from types import SimpleNamespace

import pytest


# ------------------------------------------------------------------ D3c
def test_b44_3_d3c_unchecked_after_recovery_neither_counts_nor_ends_grace(monkeypatch):
    import src.circuit_breaker as cbm
    from src.circuit_breaker import BreakerState, CircuitBreaker
    from src.monitor import ComplianceEvent as E, ComplianceMonitor

    clock = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(cbm, "_now", lambda: clock.t)
    m = ComplianceMonitor(window_size=100)
    b = CircuitBreaker(m, error_threshold=0.5, min_sample=10, cooldown_s=60.0)
    for _ in range(100):
        m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == BreakerState.OPEN
    clock.t += 61
    asyncio.run(b.guard())
    b.record_probe_result(True)
    b.record_probe_result(True)
    total = m.get_checked_total()
    for _ in range(10):
        m.record_event(E.UNCHECKED)                       # judge failures, not verdicts
    assert m.get_checked_total() == total                 # the monotonic total counts only checked events
    for _ in range(9):
        m.record_event(E.VIOLATION)                       # 9 fresh verdicts < min_sample: still grace
    assert asyncio.run(b.guard()) == BreakerState.CLOSED


# ------------------------------------------------------------------ D2e
def test_b44_3_d2e_capture_box_is_per_task_a_concurrent_pass_is_not_ours(tmp_path):
    from src.registry import Registry
    Registry._instance = None
    reg = Registry(filepath=str(tmp_path / "registry_state.json"))
    try:
        async def probe(ready, done):
            with reg.capture_writes() as box:
                ready.set()
                await done.wait()                         # the probe request is in flight
                return dict(box)

        async def other(ready, done):                     # /discuss etc.: another task writes a PASS meanwhile
            await ready.wait()
            assert reg.update_state("last_compliance_status", "PASS")
            done.set()

        async def main():
            ready, done = asyncio.Event(), asyncio.Event()
            box, _ = await asyncio.gather(probe(ready, done), other(ready, done))
            return box
        assert asyncio.run(main()) == {}                  # the box of the probe saw nothing of the other task
    finally:
        Registry._instance = None


# ------------------------------------------------------------------ D4b
# The zone is set in a CHILD process through the TZ variable (read by the C runtime at start on POSIX and on Windows),
# so the property runs on both CI platforms with no skip. The child first proves that the zone took effect
# (time.timezone == the expected offset, else exit 3 = the zone was not applied, never a pass), then checks the claim.
# With "mutant" it swaps in the forbidden form (a naive time read through the LOCAL clock) -- that child must fail.
_D4B_ZONES = [("JST-9", -32400), ("EST5EDT", 18000), ("EET-2EEST", -7200)]
_D4B_CHILD = r"""
import sys, time, datetime as dt
sys.path[:0] = [sys.argv[1], sys.argv[2]]
want = int(sys.argv[3])
if time.timezone != want:
    print("ZONE_NOT_APPLIED", time.timezone, want); sys.exit(3)
import consent as cs
if len(sys.argv) > 4 and sys.argv[4] == "mutant":
    cs._norm_ts = lambda v: cs._parse(v).astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()
    cs.ts_utc = lambda v: cs._parse(v).astimezone(dt.timezone.utc)
try:
    assert cs._norm_ts("2026-12-18T12:00:00") == "2026-12-18T12:00:00+00:00", cs._norm_ts("2026-12-18T12:00:00")
    assert cs.ts_utc("2026-12-18T12:00:00") == dt.datetime(2026, 12, 18, 12, tzinfo=dt.timezone.utc)
except AssertionError as e:
    print("CLAIM_BROKEN", e); sys.exit(4)
print("D4B_OK", time.timezone)
"""


def _d4b_child(tz, want, *extra):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    env = {k: v for k, v in os.environ.items() if k.upper() != "TZ"}
    env["TZ"] = tz
    return subprocess.run([sys.executable, "-I", "-c", _D4B_CHILD, str(root / "src"), str(root), str(want), *extra],
                          env=env, capture_output=True, text=True, encoding="utf-8", errors="strict", timeout=60)


@pytest.mark.parametrize("tz,want", _D4B_ZONES, ids=["Asia_Tokyo", "America_New_York", "Europe_Riga"])
def test_b44_3_d4b_naive_time_is_utc_whatever_the_process_zone(tz, want):
    r = _d4b_child(tz, want)
    assert r.returncode == 0 and f"D4B_OK {want}" in r.stdout, (r.returncode, r.stdout, r.stderr)


@pytest.mark.parametrize("tz,want", _D4B_ZONES, ids=["Asia_Tokyo", "America_New_York", "Europe_Riga"])
def test_b44_3_d4b_liar_local_clock_form_is_caught_in_the_zone(tz, want):
    """Liar: the naive-as-local form must break the claim in every non-UTC zone (rc 4), not pass or lose the zone."""
    r = _d4b_child(tz, want, "mutant")
    assert r.returncode == 4 and "CLAIM_BROKEN" in r.stdout, (r.returncode, r.stdout, r.stderr)


def test_b44_3_d4b_naive_time_is_never_read_through_the_local_clock(monkeypatch):
    """Platform-independent half: astimezone() on a naive value would consult the local zone -- forbid it."""
    import consent as cs
    real = dt.datetime

    class Guard(real):
        def astimezone(self, tz=None):
            if self.tzinfo is None:
                raise AssertionError("naive time converted through the local zone")
            return real.astimezone(self, tz)

        @classmethod
        def fromisoformat(cls, s):
            r = real.fromisoformat(s)
            return cls(r.year, r.month, r.day, r.hour, r.minute, r.second, r.microsecond, r.tzinfo)
    monkeypatch.setattr(cs.dt, "datetime", Guard)
    assert cs._norm_ts("2026-12-18T12:00:00") == "2026-12-18T12:00:00+00:00"
    assert cs._norm_ts("2026-12-18T13:00:00+01:00") == "2026-12-18T12:00:00+00:00"


# ------------------------------------------------------------------ D5c / D5e
@pytest.fixture
def reg(tmp_path):
    from src.registry import Registry
    Registry._instance = None
    r = Registry(filepath=str(tmp_path / "registry_state.json"))
    yield r, tmp_path / "registry_state.json"
    Registry._instance = None


def _disk_write(path, **kv):
    """Another process writes the file."""
    cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cur.update(kv)
    path.write_text(json.dumps(cur), encoding="utf-8")


def test_b44_3_d5c_refresh_state_keeps_an_unsaved_key_over_the_disk(reg, monkeypatch):
    r, path = reg
    assert r.update_state("judge_state", "OK")
    monkeypatch.setattr(r, "_save_checkpoint", lambda: False)        # the disk refuses the next write
    assert r.update_state("judge_state", "JUDGE_DEGRADED") is False
    _disk_write(path, judge_state="OK")                              # a stale file of another moment
    r.refresh_state()
    assert r.get_state("judge_state") == "JUDGE_DEGRADED"            # refresh does not roll the unsaved value back


def test_b44_3_d5e_after_a_successful_write_another_process_value_is_visible(reg, monkeypatch):
    r, path = reg
    real = r._save_checkpoint
    monkeypatch.setattr(r, "_save_checkpoint", lambda: False)
    assert r.update_state("judge_state", "JUDGE_DEGRADED") is False   # dirty
    monkeypatch.setattr(r, "_save_checkpoint", real)
    assert r.update_state("total_requests", 1)                       # a successful write: everything is on disk
    _disk_write(path, judge_state="OK")                              # later, another process
    r.refresh_state()
    assert r.get_state("judge_state") == "OK"                        # the old dirty value is gone, the disk wins


# ------------------------------------------------------------------ D6e
def test_b44_3_d6e_live_without_shadow_flag_writes_no_journal_but_reaches_sigma(monkeypatch, tmp_path):
    import tv_bot_handler as h
    journal = tmp_path / "sigma_shadow.jsonl"
    monkeypatch.setenv(h.SHADOW_FLAG_ENV, "0")
    monkeypatch.setenv(h.SHADOW_PATH_ENV, str(journal))
    monkeypatch.setattr(h, "sigma_gate", SimpleNamespace(live_enabled=lambda: True))
    monkeypatch.setattr(h, "_execute_core", lambda command, factory, run: "Громкость 5.")
    monkeypatch.setattr(h, "_layer_verify", lambda run: None)
    seen = []
    monkeypatch.setattr(h, "_sigma_after", lambda run: seen.append(run))
    cmd = SimpleNamespace(kind="verified", name="b44_3_cmd", meta={}, needs_confirm=False, run=lambda tv: "ok")
    verdict = SimpleNamespace(execute=True, alarm=False, outcome="EXECUTE", proposal=None, why=None, live=True)
    assert h._execute_after_gate(cmd, lambda: SimpleNamespace(host=None), verdict) == "Громкость 5."
    h.shadow_write(step="sigma", seq=1, action="b44_3")              # a direct write too
    assert len(seen) == 1                                            # the outcome reaches Sigma
    assert not journal.exists()                                      # the flag decides the journal only
    monkeypatch.setenv(h.SHADOW_FLAG_ENV, "1")
    h.shadow_write(step="sigma", seq=2, action="b44_3")
    assert os.path.getsize(journal) > 0                              # counterweight: with the flag it writes
