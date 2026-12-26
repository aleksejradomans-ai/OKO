"""B46 / P-2 (MEDIUM): the PROMOTE card opens only behind a GREEN STAGE of the same package and the sealed audit of the SHA
that this STAGE printed. The KPP takes the SHA from the output of the step it ran itself, not from a file of the block."""
from __future__ import annotations

import sqlite3

import pytest

import kpp
import test_b46_audit_seal as seal46
from test_b35_kpp import (OWNER, STAGE_SHA, b35_no_machine_zone, card, env, green, make_block, press,  # noqa: F401
                          promote_open, write_request)


def promote_cards(env, seq=1):
    write_request(env.root, "b35", "PROMOTE", {"block": "b35", "action": "PROMOTE", "seq": seq})
    return [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card) and i.action == "PROMOTE"]


def stage(env, out, rc=0):
    """One more STAGE of the same package with this output."""
    env.launcher.rc, env.launcher.out, old = rc, out, (env.launcher.rc, env.launcher.out)
    write_request(env.root, "b35", "STAGE", {"block": "b35", "action": "STAGE", "seq": 7})
    c = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card) and i.action == "STAGE"][0]
    r = env.k.launch(press(env.k, c))
    env.launcher.rc, env.launcher.out = old
    return r["result"]


GREEN = "SIGNAL: 1 - GREEN; ok\n"


def test_b46_p2_g1_the_whole_chain_opens_the_card(env):
    promote_open(env)
    assert len(promote_cards(env)) == 1


@pytest.mark.parametrize("done", [(), ("SELFRUN",), ("SELFRUN", "RUN")])
def test_b46_p2_r1_a_sealed_audit_without_a_green_stage(env, done):
    for a in done:
        green(env, "b35", a)
    seal46.wire(env)
    seal46.open_gate(env.root / "b35", env.audits, "B35", STAGE_SHA, seal46.NOW)
    assert promote_cards(env) == []


def test_b46_p2_r2_the_stage_of_another_package(env):
    promote_open(env)
    make_block(env.root, "b35", x="X = 2  # new package\n")
    assert promote_cards(env) == []


@pytest.mark.parametrize("rc,out,result", [
    (0, f"STAGE_SHA {'c' * 40}\n" + GREEN, "GREEN"),                       # the audit is of the earlier SHA
    (1, f"STAGE_SHA {STAGE_SHA}\nSIGNAL: 2 - RED\n", "RED"),               # the last STAGE is red
    (0, GREEN, "GREEN"), (0, f"STAGE_SHA {STAGE_SHA}\n" * 2 + GREEN, "GREEN"),        # no SHA, two lines
    (0, f"  STAGE_SHA {STAGE_SHA} x\n" + GREEN, "GREEN")])
def test_b46_p2_r3_only_the_sha_of_the_last_stage_counts(env, rc, out, result):
    promote_open(env)
    assert stage(env, out, rc) == result
    assert promote_cards(env) == []


def test_b46_p2_g2_a_repeated_stage_of_the_same_sha_keeps_it_open(env):
    promote_open(env)
    assert stage(env, f"STAGE_SHA {STAGE_SHA}\r\n" + GREEN) == "GREEN" and len(promote_cards(env)) == 1


@pytest.mark.parametrize("what", ["seal", "audit", "key"])
def test_b46_p2_r4_a_piece_removed_between_the_card_and_the_press(env, what):
    promote_open(env)
    c = promote_cards(env)[0]
    {"seal": env.root / "b35" / "AUDIT_SEAL_B35.txt", "audit": env.audits / "B35_audit.md", "key": env.pub}[what].unlink()
    d = press(env.k, c)
    assert not d.go and d.code == "precondition" and env.launcher.calls == []


def test_b46_p2_r5_an_audit_folder_inside_the_exchange_is_refused(env):
    promote_open(env)
    env.k.audit_dir = env.root / "b35" / "audits"
    seal46.open_gate(env.root / "b35", env.k.audit_dir, "B35", STAGE_SHA, seal46.NOW)
    assert promote_cards(env) == []
    env.k.audit_dir = None                                          # no folder known on this machine
    assert promote_cards(env, 2) == []


def test_b46_p2_r7_an_old_seal_by_the_clock_of_the_kpp(env):
    promote_open(env)
    env.clock.t += 8 * 86400
    assert promote_cards(env) == []


def test_b46_p2_r6_an_unreadable_gate_is_a_refusal_not_a_crash(env):
    promote_open(env).write_bytes(b"\xff\xfe\x00bad")
    assert promote_cards(env) == []


def test_b46_p2_s1_init_moves_a_v3_base_to_v4_and_keeps_the_rows(tmp_path, monkeypatch):
    db = tmp_path / "kpp.db"
    with monkeypatch.context() as m:
        m.setattr(kpp, "SCHEMA", "kpp-v3")
        kpp.init_db(db)
    con = sqlite3.connect(str(db))
    con.execute("ALTER TABLE launch DROP COLUMN out_sha")            # init_db already adds it: make a true v3 table
    con.execute("INSERT INTO launch (ref16, block, action, pkg_sha16, started_at) VALUES ('r', 'b35', 'RUN', 'p', 1)")
    con.commit()
    con.close()
    with pytest.raises(kpp.KppUnavailable):                          # the bot does not work on an old base
        kpp.Kpp(root=tmp_path, db=db)
    kpp.init_db(db)
    kpp.init_db(db)                                                  # a second init changes nothing
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT ref16, out_sha FROM launch").fetchall() == [("r", None)]
    con.close()
    kpp.Kpp(root=tmp_path, db=db)


def test_b46_p2_s2_audit_folder_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OKO_AUDIT_DIR", str(tmp_path))
    assert kpp.default_audit_dir() == tmp_path
    monkeypatch.delenv("OKO_AUDIT_DIR")
    d = kpp.default_audit_dir()
    assert d is None if kpp.os.name != "nt" else d.name == "audit_drop"
