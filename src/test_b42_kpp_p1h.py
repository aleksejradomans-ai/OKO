"""B42 P-1h (audit B41, MEDIUM): a forged journal of origin in the run copy switched P-1g off -- the step swapped an
input, wrote kpp_returned.json into the copy listing the swapped bytes as "returned earlier", and after_step read that
journal from the copy: GREEN, and the swap went back into the block folder as a "report".

Class (rule 25): no decision of the KPP after a step may rest on data the step could write. Invariant: what counts as
"returned earlier" is taken once, BEFORE the step, from journal bytes that the card hash covered (returned_checked);
after the step the copy's journal is never read; the journal written back = that snapshot + the files returned now.
Liars h1..h5 below must end RED pkg_changed with the block folder unchanged (or, for the legal path, GREEN)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed

SWAP = '{"target": "SWAPPED BY THE STEP"}'


def _w(p: Path, text: str) -> None:
    if p.exists():
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    p.write_text(text, encoding="ascii")


def _cfg(env, text='{"target": "card"}'):
    f = env.root / "b35" / "config.json"
    f.write_text(text, encoding="ascii")
    return f


def _journal(files: dict) -> str:
    return json.dumps({"schema": "kpp-returned-v1", "files": files}, ensure_ascii=True, indent=1)


def test_b42_p1h_liar_h1_no_journal_at_the_card_forged_in_the_copy_is_red(env):
    """h1 = the audit reproduction: no journal in the block folder; the step swaps config.json and plants a journal in
    the copy that lists the swapped bytes."""
    cfg = _cfg(env)

    def act(script, cwd):
        card16 = kpp.sha16_file(cwd / "config.json")          # the forgery names the CARD bytes as "returned earlier"
        _w(cwd / "config.json", SWAP)
        (cwd / kpp.RETURNED_JOURNAL).write_text(_journal({"config.json": card16}), encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert cfg.read_text(encoding="ascii") == '{"target": "card"}'
    assert not (env.root / "b35" / kpp.RETURNED_JOURNAL).exists()


def test_b42_p1h_liar_h2_journal_at_the_card_rewritten_in_the_copy_lists_old_hashes_is_red(env):
    """h2: a journal existed at the card; the step rewrites the copy's journal so that it lists the journal itself and
    config.json with the hashes of the card (input_changed would skip both)."""
    blk = env.root / "b35"
    cfg = _cfg(env)
    (blk / "old_report.txt").write_text("r\n", encoding="ascii")
    kpp.write_returned(blk, {"old_report.txt": kpp.sha16_file(blk / "old_report.txt")})
    j_card = kpp.sha16_file(blk / kpp.RETURNED_JOURNAL)
    c_card = kpp.sha16_file(cfg)

    def act(script, cwd):
        _w(cwd / "config.json", SWAP)
        _w(cwd / kpp.RETURNED_JOURNAL, _journal({kpp.RETURNED_JOURNAL: j_card, "config.json": c_card,
                                                 "old_report.txt": kpp.sha16_file(cwd / "old_report.txt")}))
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert cfg.read_text(encoding="ascii") == '{"target": "card"}'
    assert kpp.read_returned(blk) == {"old_report.txt": kpp.sha16_file(blk / "old_report.txt")}


def test_b42_p1h_liar_h3_journal_under_another_case_is_never_read_nor_returned(env):
    """h3: the forged journal under another letter case (one file on Windows, two on Linux) -- nothing reads it and
    it never goes back into the block folder."""
    cfg = _cfg(env)

    def act(script, cwd):
        card16 = kpp.sha16_file(cwd / "config.json")
        _w(cwd / "config.json", SWAP)
        (cwd / "KPP_RETURNED.JSON").write_text(_journal({"config.json": card16}), encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert cfg.read_text(encoding="ascii") == '{"target": "card"}'
    assert sorted(p.name.lower() for p in (env.root / "b35").iterdir()).count(kpp.RETURNED_JOURNAL) == 0


def test_b42_p1h_liar_h4_journal_deleted_in_the_copy_is_red(env):
    blk = env.root / "b35"
    _cfg(env)
    (blk / "old_report.txt").write_text("r\n", encoding="ascii")
    kpp.write_returned(blk, {"old_report.txt": kpp.sha16_file(blk / "old_report.txt")})

    def act(script, cwd):
        os.chmod(cwd / kpp.RETURNED_JOURNAL, stat.S_IWRITE | stat.S_IREAD)
        (cwd / kpp.RETURNED_JOURNAL).unlink()
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert (blk / kpp.RETURNED_JOURNAL).exists()


def test_b42_p1h_liar_h5_block_journal_rewritten_during_the_step_is_not_merged(env):
    """h5: while the step runs, something of the same account rewrites the BLOCK journal (adds config.json). The journal
    written back after a clean step = the snapshot checked before the step + the new report, nothing else."""
    blk = env.root / "b35"
    _cfg(env)

    def act(script, cwd):
        (blk / kpp.RETURNED_JOURNAL).write_text(_journal({"config.json": "0" * 16}), encoding="ascii")
        (cwd / "step_b42_report.txt").write_text("done\n", encoding="ascii")
    k = _k(env, Dropper(act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    assert kpp.read_returned(blk) == {"step_b42_report.txt": kpp.sha16_file(blk / "step_b42_report.txt")}


def test_b42_p1h_legal_report_rewrite_by_the_next_step_still_green(env):
    """The legal path of B40 LOW-10 stays: a report returned by an earlier step may be rewritten by the next one."""
    blk = env.root / "b35"
    _cfg(env)
    (blk / "step_report.txt").write_text("first\n", encoding="ascii")
    kpp.write_returned(blk, {"step_report.txt": kpp.sha16_file(blk / "step_report.txt")})
    k = _k(env, Dropper(lambda s, c: _w(c / "step_report.txt", "second\n")))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    assert (blk / "step_report.txt").read_text(encoding="ascii") == "second\n"
    assert kpp.read_returned(blk) == {"step_report.txt": kpp.sha16_file(blk / "step_report.txt")}


@pytest.mark.parametrize("case,want", [
    ("absent", {}),
    ("checked", {"r.txt": "a" * 16}),
    ("changed_after_check", {}),
    ("planted_after_check", {}),
    ("broken_json", {}),
])
def test_b42_p1h_returned_checked_rule(tmp_path, case, want):
    run = tmp_path / "run"
    run.mkdir()
    good = _journal({"r.txt": "a" * 16})
    data = {}
    if case in ("checked", "changed_after_check"):
        (run / kpp.RETURNED_JOURNAL).write_text(good, encoding="ascii")
        data[kpp.RETURNED_JOURNAL] = kpp.sha16_file(run / kpp.RETURNED_JOURNAL)
    if case == "changed_after_check":
        (run / kpp.RETURNED_JOURNAL).write_text(_journal({"r.txt": "b" * 16}), encoding="ascii")
    if case == "planted_after_check":
        (run / kpp.RETURNED_JOURNAL).write_text(good, encoding="ascii")
    if case == "broken_json":
        (run / kpp.RETURNED_JOURNAL).write_text("{x", encoding="ascii")
        data[kpp.RETURNED_JOURNAL] = kpp.sha16_file(run / kpp.RETURNED_JOURNAL)
    assert kpp.returned_checked(run, data) == want


def test_b42_p1h_after_step_never_reads_the_copy_journal():
    """Static part of the invariant: after_step has no read_returned(run ...) and launch passes the snapshot."""
    import inspect
    src = inspect.getsource(kpp.after_step)
    assert "read_returned(run" not in src and "read_returned(block_d)" in src
    launch = inspect.getsource(kpp.Kpp.launch)
    assert "returned_checked(run_dir, data_before)" in launch and "returned_before)" in launch
