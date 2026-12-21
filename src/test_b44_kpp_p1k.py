"""B44 P-1k (MEDIUM) + P-1i-r (LOW), audit B43. Invariant: the only output of a step is the tray out/ (its absolute path
is given to the step in OKO_KPP_OUT). Every data file of the copy outside out/ after the step must be exactly the one
checked before it: a NEW one (any name, case, data extension, sub-folder, service shape), a changed one (a report of a
past step included) or a gone one -> RED pkg_changed; nothing goes back into the block folder and the journal of
origin is never written. Reports of past steps are inputs: held during the step and part of the card hash.
"""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed


def _cfg(env, text='{"target": "card"}'):
    f = env.root / "b35" / "config.json"
    f.write_text(text, encoding="ascii")
    return f


def _block_snapshot(blk: Path) -> dict:
    return {p.relative_to(blk).as_posix(): p.read_bytes() for p in sorted(blk.rglob("*")) if p.is_file()}


def _red_nothing_back(env, r, before):
    blk = env.root / "b35"
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    after = {k: v for k, v in _block_snapshot(blk).items() if not k.startswith("kpp_")}   # launch log of the KPP
    assert after == {k: v for k, v in before.items() if not k.startswith("kpp_")}
    assert not (blk / kpp.RETURNED_JOURNAL).exists()


# --------------------------------------------------------------------------------------- n1 + forms of the class
def test_b44_p1k_liar_n1_new_json_planted_during_the_step_and_read_is_red(env):
    """Audit B43 n1: a rival of the same account drops a new *.json into the copy while the step runs; the step reads
    it. Before B44: GREEN, the file came back into the block folder and into the journal «returned by the KPP»."""
    _cfg(env)
    seen = []

    def act(script, cwd):
        (cwd / "override.json").write_text('{"target": "PLANTED"}', encoding="ascii")
        seen.append((cwd / "override.json").read_text(encoding="ascii"))
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    r = k.launch(d)
    assert seen == ['{"target": "PLANTED"}']                       # the step did read the planted file
    _red_nothing_back(env, r, before)


@pytest.mark.parametrize("rel", [
    "nested/deep/override.json",            # sub-folder
    "override.csv", "override.xml", "override.md", "override.jsonl", "override.log", "override.txt", "x.flag",
    "CONFIG.JSON",                          # case of an existing input (a new file on a case-sensitive file system)
    "started_run_b35_20261218_120000.flag",  # exact service shapes: no longer returned (P-1j return half)
    "PROGRESS_b35.md",
    "kpp_selfrun_20261218_120000.log",
    "REQUEST_B35_RUN.json",
])
def test_b44_p1k_liar_forms_new_data_file_outside_the_tray_is_red(env, rel):
    _cfg(env)

    def act(script, cwd):
        p = cwd / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():                      # case-folding file system (Windows): CONFIG.JSON IS the read-only input --
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)   # the rival of the same account lifts the flag first (selfrun 18.12)
        p.write_text("planted\n", encoding="ascii")
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    _red_nothing_back(env, k.launch(d), before)


def test_b44_p1k_liar_case_variant_on_a_case_folding_file_system_is_red(env, monkeypatch):
    """Windows folds case: an existing input rewritten under another case is a changed input -> RED. Simulated by the
    case-folding _key (no os.name swap, G57)."""
    monkeypatch.setattr(kpp, "_key", lambda p: os.path.normpath(str(p)).casefold())
    _cfg(env)
    def act(script, cwd):
        p = cwd / "Config.Json"
        if p.exists():                      # on Windows the same read-only file as config.json: the rival lifts the flag
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        p.write_text('{"target": "CASE"}', encoding="ascii")
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    _red_nothing_back(env, k.launch(d), before)


def test_b44_p1k_liar_existing_data_file_gone_is_red(env):
    blk = env.root / "b35"
    (blk / "notes.txt").write_text("n\n", encoding="ascii")

    def act(script, cwd):
        os.chmod(cwd / "notes.txt", stat.S_IWRITE | stat.S_IREAD)
        (cwd / "notes.txt").unlink()
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    _red_nothing_back(env, k.launch(d), before)


def test_b44_p1k_output_in_the_tray_stays_green_and_leaves_the_block_folder(env):
    """Counterweight: the legal output path -- the tray out/ -- stays GREEN and goes to _kpp_out, not the block."""
    _cfg(env)

    def act(script, cwd):
        (cwd / kpp.OUT_DIR / "run_b35_report.txt").write_text("report\n", encoding="ascii")
        (cwd / kpp.OUT_DIR / "nested").mkdir()
        (cwd / kpp.OUT_DIR / "nested" / "m.csv").write_text("a,b\n", encoding="ascii")
    k = _k(env, Dropper(act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    blk = env.root / "b35"
    assert not (blk / "run_b35_report.txt").exists() and not (blk / kpp.RETURNED_JOURNAL).exists()
    outs = list((env.root / kpp.OUT_ROOT / "b35").iterdir())
    assert len(outs) == 1
    assert (outs[0] / "run_b35_report.txt").read_text(encoding="ascii") == "report\n"
    assert (outs[0] / "nested" / "m.csv").is_file()


def test_b44_p1k_clean_step_green_block_and_journal_untouched(env):
    _cfg(env)
    k = _k(env, Dropper(lambda s, c: (c / "config.json").read_text(encoding="ascii")))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    assert k.launch(d)["result"] == "GREEN"
    after = _block_snapshot(env.root / "b35")
    assert {k_: v for k_, v in after.items() if not k_.startswith("kpp_")} == \
           {k_: v for k_, v in before.items() if not k_.startswith("kpp_")}


def test_b44_p1k_default_launcher_gives_the_tray_path_in_oko_kpp_out(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(kpp.subprocess, "run", fake_run)
    log = tmp_path / "l.log"
    log.write_text("", encoding="ascii")
    kpp._default_launcher(tmp_path / "s.cmd", tmp_path, log, 5)
    assert seen[kpp.OUT_ENV] == str(tmp_path / kpp.OUT_DIR)
    assert kpp.OUT_ENV == "OKO_KPP_OUT"


@pytest.mark.parametrize("before,now,bad", [
    ({"a.json": "1"}, {"a.json": "1"}, []),
    ({"a.json": "1"}, {"a.json": "1", "b.json": "2"}, ["b.json"]),
    ({"a.json": "1"}, {"a.json": "2"}, ["a.json"]),
    ({"a.json": "1"}, {}, ["a.json"]),
    ({"PROGRESS_b35.md": "1"}, {"PROGRESS_b35.md": "2"}, ["PROGRESS_b35.md"]),
    ({}, {"sub/x.txt": "1", "y.md": "2"}, ["sub/x.txt", "y.md"]),
])
def test_b44_p1k_input_changed_is_the_exact_set_difference(before, now, bad):
    assert kpp.input_changed(before, now, {k: v for k, v in before.items()}) == bad   # `returned` excuses nothing


def test_b44_p1k_after_step_direct_new_file_writes_nothing(tmp_path):
    blk, run = tmp_path / "blk", tmp_path / "run"
    for d in (blk, run):
        d.mkdir()
        (d / "main.ps1").write_text("x\n", encoding="ascii")
    files = {"main.ps1": kpp.sha16_file(blk / "main.ps1")}
    (run / "new.json").write_text("{}", encoding="ascii")
    assert kpp.after_step(blk, run, files, {}, [blk / "main.ps1"], None, {"new.json": kpp.sha16_file(run / "new.json")}) \
        == "pkg_changed"
    assert sorted(p.name for p in blk.iterdir()) == ["main.ps1"]


# --------------------------------------------------------------------------------------- P-1i-r (n2)
def _past_report(env, text="first\n"):
    blk = env.root / "b35"
    (blk / "step_report.txt").write_text(text, encoding="ascii")
    kpp.write_returned(blk, {"step_report.txt": kpp.sha16_file(blk / "step_report.txt")})
    return blk


def test_b44_p1ir_liar_n2_past_report_is_held_during_the_step(env):
    _past_report(env)
    held = []

    def holder(paths):
        import contextlib
        held.extend(Path(p) for p in paths)
        return contextlib.nullcontext()
    lr = Dropper(lambda s, c: None)
    k = kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=lr, clock=env.clock,
                elevated=lambda: False, copy_holder=holder)
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    rels = {p.relative_to(lr.calls[0].parent).as_posix() for p in held}
    assert {"step_report.txt", kpp.RETURNED_JOURNAL} <= rels


def test_b44_p1ir_liar_n2_past_report_swapped_after_the_card_is_refused(env):
    blk = _past_report(env)
    d = _pressed(env)
    (blk / "step_report.txt").write_text("SWAPPED AFTER THE CARD\n", encoding="ascii")
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r


def test_b44_p1ir_liar_n2_past_report_rewritten_in_the_copy_is_red_journal_untouched(env):
    """A report of a past step rewritten in the copy (by the step or a rival) is a changed input: RED, block untouched."""
    blk = _past_report(env)

    def act(script, cwd):
        os.chmod(cwd / "step_report.txt", stat.S_IWRITE | stat.S_IREAD)
        (cwd / "step_report.txt").write_text("SWAPPED IN THE COPY\n", encoding="ascii")
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    before = _block_snapshot(env.root / "b35")
    _red_nothing_back_keep_journal(env, k.launch(d), before)


def _red_nothing_back_keep_journal(env, r, before):
    blk = env.root / "b35"
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    after = {k: v for k, v in _block_snapshot(blk).items() if not k.startswith("kpp_") or k == kpp.RETURNED_JOURNAL}
    assert after == {k: v for k, v in before.items() if not k.startswith("kpp_") or k == kpp.RETURNED_JOURNAL}
