"""B44-2 (audit B44 part 1, LOW): rows of the consent journal written BEFORE package 1 with an offset kept the local
wall time without the zone; package 1 converts to UTC -- so one journal held two scales, and a later revocation
could lose (GO). The `--ts` of the CLI did not say «UTC or with a zone».

Invariant (one scale): a new row stores ts and recorded_at as UTC WITH the offset written out ("+00:00") -- the mark
of the scale; a row without an offset is legacy (zone unknown) and is compared with a +-14 h tolerance -- a «0» that
MAY be later than the deciding «1» under some offset wins (ASK ts_scale_ambiguous). Legacy rows keep their bytes:
the chain and their entry_id do not change. The CLI refuses a time without a zone (add and add-file).
Live journal (EXEC 18.12 20:3x, read-only copy, sha16 94249d592a7a1c83): 344 rows, chain ok, all legacy, 0 groups
(task, code) with both a «0» and a «1» -- no decision of the live journal changes.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

import pytest

import consent as cs

NOW = dt.datetime(2026, 12, 18, 20, 0, tzinfo=dt.timezone.utc)


def _e(**kw):
    x = {"ts": "2026-12-18T12:00:00+00:00", "source": "telegram", "question_id": "b44-2-q", "answer": 1,
         "question_text": "B44-2: go", "question_code": "block_go", "task": "B44"}
    x.update(kw)
    return x


def _legacy(db, monkeypatch, **kw):
    """A row as the journal before B44 wrote it: the offset dropped, the wall time kept, no zone."""
    def old_norm(v):
        return dt.datetime.fromisoformat(str(v)).replace(tzinfo=None, microsecond=0).isoformat()
    with monkeypatch.context() as m:
        m.setattr(cs, "_norm_ts", old_norm)
        return cs.add(_e(**kw), db, now=NOW)


def test_b44_2_new_row_is_utc_with_the_offset_and_recorded_at_too(tmp_path):
    db = tmp_path / "c.db"
    cs.add(_e(ts="2026-12-18T13:00:00+01:00"), db, now=dt.datetime(2026, 12, 18, 21, 0, tzinfo=dt.timezone(dt.timedelta(hours=1))))
    r = cs.list_entries(db)[0]
    assert r["ts"] == "2026-12-18T12:00:00+00:00" and r["recorded_at"] == "2026-12-18T20:00:00+00:00"
    assert not cs.is_legacy_ts(r["ts"]) and cs.verify(db)["ok"]


def test_b44_2_liar_mixed_journal_legacy_yes_and_later_utc_no_is_not_go(tmp_path, monkeypatch):
    """The audit case in the other direction: a legacy «1» typed as 12:00+02:00 (10:00 UTC) stored as 12:00; a new «0»
    at 10:30 UTC is LATER in truth. Compared as strings / as UTC the old row looked later -> GO."""
    db = tmp_path / "c.db"
    _legacy(db, monkeypatch, ts="2026-12-18T12:00:00+02:00", answer=1, question_id="q-old")
    cs.add(_e(ts="2026-12-18T10:30:00Z", answer=0, question_id="q-new"), db, now=NOW)
    r = cs.require("B44", "block_go", db)
    assert r["decision"] == "ASK", r
    assert cs.verify(db)["ok"]


def test_b44_2_liar_mixed_journal_utc_yes_and_legacy_no_nearby_is_ambiguous(tmp_path, monkeypatch):
    """A legacy «0» typed 14:30+02:00 (12:30 UTC, after the «1») stored as 14:30 -- under the d4 code a revocation
    near a new «1» could be ordered either way; in doubt the refusal wins."""
    db = tmp_path / "c.db"
    _legacy(db, monkeypatch, ts="2026-12-18T09:30:00-05:00", answer=0, question_id="q-old")   # stored 09:30 (=14:30 UTC)
    cs.add(_e(ts="2026-12-18T12:00:00Z", answer=1, question_id="q-new"), db, now=NOW)
    r = cs.require("B44", "block_go", db)
    assert r["decision"] == "ASK" and r["reason"] == "ts_scale_ambiguous", r


def test_b44_2_counterweight_legacy_no_far_before_does_not_block(tmp_path, monkeypatch):
    db = tmp_path / "c.db"
    _legacy(db, monkeypatch, ts="2026-12-16T12:00:00", answer=0, question_id="q-old")          # 2 days before
    cs.add(_e(ts="2026-12-18T12:00:00Z", answer=1, question_id="q-new"), db, now=NOW)
    assert cs.require("B44", "block_go", db)["decision"] == "GO"


def test_b44_2_counterweight_utc_rows_keep_exact_order_minutes_apart(tmp_path):
    db = tmp_path / "c.db"
    cs.add(_e(ts="2026-12-18T12:00:00Z", answer=0, question_id="q0"), db, now=NOW)
    cs.add(_e(ts="2026-12-18T12:01:00+00:00", answer=1, question_id="q1"), db, now=NOW)
    assert cs.require("B44", "block_go", db)["decision"] == "GO"                 # no false ASK for new rows
    cs.add(_e(ts="2026-12-18T13:01:30+01:00", answer=0, question_id="q2"), db, now=NOW)   # 12:01:30 UTC -- later
    r = cs.require("B44", "block_go", db)
    assert r["decision"] == "ASK" and r["reason"] == "operator_answered_0"


def test_b44_2_legacy_rows_keep_bytes_chain_and_entry_id(tmp_path, monkeypatch):
    db = tmp_path / "c.db"
    a = _legacy(db, monkeypatch, ts="2026-12-01T10:00:00", question_id="q-a")
    b = _legacy(db, monkeypatch, ts="2026-12-02T10:00:00", question_id="q-b", answer=0)
    rows = cs.list_entries(db)
    assert [r["ts"] for r in rows] == ["2026-12-01T10:00:00", "2026-12-02T10:00:00"]
    assert [r["entry_id"] for r in rows] == [a["entry_id"], b["entry_id"]]
    assert cs.verify(db)["ok"]
    cs.add(_e(), db, now=NOW)                                                   # a new row after legacy ones
    assert cs.verify(db) == {"ok": True, "rows": 3, "broken_seq": None, "reason": None}


def test_b44_2_liar_stored_aware_ts_not_in_utc_form_breaks_the_chain(tmp_path):
    db = tmp_path / "c.db"
    cs.add(_e(), db, now=NOW)
    con = sqlite3.connect(db)
    con.execute("UPDATE consent SET ts = '2026-12-18T13:00:00+01:00' WHERE seq = 1")   # same instant, other form
    con.commit()
    con.close()
    v = cs.verify(db)
    assert not v["ok"] and v["reason"] in ("invalid_row", "entry_changed")


@pytest.mark.parametrize("ts,lo,hi", [
    ("2026-12-18T12:00:00+00:00", "2026-12-18T12:00:00+00:00", "2026-12-18T12:00:00+00:00"),
    ("2026-12-18T12:00:00", "2026-12-17T22:00:00+00:00", "2026-12-19T02:00:00+00:00"),
])
def test_b44_2_bounds_of_a_ts(ts, lo, hi):
    a, b = cs.ts_bounds(ts)
    assert (a.isoformat(), b.isoformat()) == (lo, hi)


@pytest.mark.parametrize("ts,days,want", [
    ("2026-12-18T12:00:00+00:00", 0.5, ""),
    ("2026-12-18T12:00:00", 0.5, ""),                     # legacy row: read as UTC, no TypeError on the mix
    ("2026-12-01T12:00:00+00:00", 17, "entry_expired"),
    ("2026-12-25T12:00:00+00:00", -7, "entry_in_future"),
])
def test_b44_2_consent_lines_age_mixes_no_scales(ts, days, want):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
    import consent_lines as cl
    import consent_sig as sg
    key, v = "guarded_change:src/x.py::<module>@0123456789ab", ("reason", "2026-12-18", "guarded_change", "")
    r = {"answer": 1, "question_id": key, "question_sha16": sg.question_sha16(key, v), "question_code": v[2],
         "source": cl.LIVE_SOURCE, "origin": cl.LIVE_ORIGIN, "task": "B44", "ts": ts}
    now = dt.datetime(2026, 12, 19, 0, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))       # 18.12 23:00 UTC
    assert cl.entry_problem(key, v, r, "B44", now) == want


# ===================================================================== B44b: one-shot block id (Operator Q1, 19.12)
# Class: the guard rule `block_already_used` (consent_sig.check_delta: a seal block already in the published ledger)
# was checked ONLY by the last guard on the final snapshot; tools/consent_lines.py (pass 2 step 4, stage) said GO.
# Invariant: consent_lines STOPs on every seal the guard would refuse for its block -> the cheap gate and the guard agree.
def _pc_ledger(tmp_path, ledger_text: str, block: str = "B34"):
    import json
    import subprocess
    import sys
    import test_b34_attempt3 as t34
    import consent_sig as sg
    repo, rev, ver = t34._snapshot(tmp_path)
    db, e16 = t34._journal(tmp_path)
    new = tmp_path / "new.txt"
    new.write_text(f"{t34.KEY} | r | 2026-11-26 | b34_zz | {e16}\n", encoding="utf-8", newline="")
    v = ("r", "2026-11-26", "b34_zz", e16)
    seals = tmp_path / "seals.txt"
    seals.write_text(sg.render_sigs({t34.KEY: (block, t34.ISSUED, ver, sg.sign_line(t34.SECRET, block, t34.ISSUED, t34.KEY,
                                                                                    v, ver))}), encoding="utf-8", newline="")
    led = tmp_path / "used.txt"
    led.write_text(ledger_text, encoding="ascii", newline="")
    cmd = [sys.executable, "-I", str(t34.LINES), "--db", str(db), "--new", str(new), "--block", block, "--ledger", str(led),
           "--seals", str(seals), "--repo", str(repo), "--rev", rev, "--now", t34.NOW]
    r = subprocess.run(cmd, capture_output=True, env=t34._genv())
    return r.returncode, json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])


def test_b44b_liar_seal_of_a_block_already_in_the_published_ledger_is_stop(tmp_path):
    """The B44 part-2 case: the published ledger holds entries of block B34 (part 1); a fresh valid seal of B34 -> STOP."""
    rc, j = _pc_ledger(tmp_path, "a" * 16 + " B34\n" + "b" * 16 + " B33\n")
    assert rc == 3 and j["decision"] == "STOP" and j["bad"][0]["why"] == "seal_block_already_used", j


def test_b44b_counter_ledger_of_other_blocks_only_is_go(tmp_path):
    rc, j = _pc_ledger(tmp_path, "a" * 16 + " B33\n" + "b" * 16 + " B34a\n")
    assert rc == 0 and j["decision"] == "GO", j


def test_b44b_property_consent_lines_and_guard_agree_on_the_block_rule(tmp_path):
    """Same valid seal, same ledger: guard check_delta says block_already_used <=> consent_lines seal_block_already_used."""
    import consent_sig as sg
    import test_b34_attempt3 as t34
    key, ver, v = t34.KEY, "c" * 32, ("r", "2026-11-26", "b34_zz", "e" * 16)
    sig = sg.sign_line(t34.SECRET, "B34", t34.ISSUED, key, v, ver)
    now = dt.datetime(2026, 11, 26, 11, 0, 0, tzinfo=dt.timezone.utc)
    for i, (ledger, red) in enumerate((({"a" * 16: "B34"}, True), ({"a" * 16: "B33"}, False))):
        why = [w for _, w in sg.check_delta({}, {key: v}, {key: ("B34", t34.ISSUED, ver, bytes.fromhex(sig))},
                                            sg.public_key(t34.SECRET), ledger, {**ledger, "e" * 16: "B34"}, now,
                                            {sg.key_path(key): ver})]
        assert ("block_already_used" in why) == red, why
        d = tmp_path / str(i)
        d.mkdir()
        rc, j = _pc_ledger(d, "".join(f"{k} {b}\n" for k, b in ledger.items()))
        assert (rc == 3 and j["bad"][0]["why"] == "seal_block_already_used") == red, j
        assert (rc == 0) == (not red), j
