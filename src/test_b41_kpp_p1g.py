"""B41 P-1g / LOW-10a / LOW-12a / NOTE-10 (audit B40). P-1g: an input of the card (a data file the card hash covers)
that changes or disappears in the run copy AFTER the second check -- swapped by anything of the same account or
rewritten by the step -- is never returned as a report: RED pkg_changed, nothing goes back, the journal of origin is
not touched; the hashed inputs of the copy are read-only. A step writes its output to out/ or under a NEW name.
LOW-10a: service files of the KPP are recognised by their exact shape only. LOW-12a: a dirty result returns nothing."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed


def _force_write(p: Path, text: str) -> None:
    """A rival of the same account: drops read-only if needed and rewrites the file."""
    os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    p.write_text(text, encoding="ascii")


def _cfg(env, text='{"target": "card"}'):
    f = env.root / "b35" / "config.json"
    f.write_text(text, encoding="ascii")
    return f


# --------------------------------------------------------------------------------------- P-1g
def test_b41_p1g_liar_g5_input_swapped_in_the_copy_after_the_check_is_red_and_not_returned(env):
    """Audit B40 (g5): config.json replaced in the copy after the second check, before the step reads it."""
    cfg = _cfg(env)
    seen = []

    def act(script, cwd):
        _force_write(cwd / "config.json", '{"target": "SWAPPED IN THE COPY AFTER THE CHECK"}')
        seen.append((cwd / "config.json").read_text(encoding="ascii"))
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert seen and "SWAPPED" in seen[0]                       # the step did read the swap -- the receipt is RED
    assert cfg.read_text(encoding="ascii") == '{"target": "card"}'
    assert "config.json" not in kpp.read_returned(env.root / "b35")


def test_b41_p1g_liar_g6_step_rewrites_its_input_is_red_and_the_block_keeps_the_card_bytes(env):
    """Audit B40 (g6): the input changes DURING the step (the step itself or a rival) -> not a report."""
    cfg = _cfg(env)
    k = _k(env, Dropper(lambda s, c: _force_write(c / "config.json", '{"target": "RIVAL DURING THE STEP"}')))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert cfg.read_text(encoding="ascii") == '{"target": "card"}'
    assert not (env.root / "b35" / kpp.RETURNED_JOURNAL).exists()


def test_b41_p1g_liar_input_deleted_in_the_copy_is_red(env):
    _cfg(env)
    k = _k(env, Dropper(lambda s, c: (os.chmod(c / "config.json", stat.S_IWRITE | stat.S_IREAD),
                                      (c / "config.json").unlink())))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert (env.root / "b35" / "config.json").exists()


def test_b44_p1k_liar_new_report_beside_the_step_is_red_not_returned_not_journaled(env):
    """Was B41 «new report still comes back and is journaled» -- B44 P-1k: a new name outside out/ is RED."""
    _cfg(env)
    k = _k(env, Dropper(lambda s, c: (c / "step_b41_report.txt").write_text("done\n", encoding="ascii")))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    blk = env.root / "b35"
    assert not (blk / "step_b41_report.txt").exists()
    assert not (blk / kpp.RETURNED_JOURNAL).exists()


def test_b44_p1ir_report_returned_earlier_rewritten_in_the_copy_is_red(tmp_path):
    """Was B41 «report returned earlier may be rewritten by the next step» -- B44 P-1i-r: it is an input, RED."""
    blk, run = tmp_path / "blk", tmp_path / "run"
    blk.mkdir()
    run.mkdir()
    for d in (blk, run):
        (d / "main.ps1").write_text("x\n", encoding="ascii")
    files = {"main.ps1": kpp.sha16_file(blk / "main.ps1")}
    (blk / "step_report.txt").write_text("first\n", encoding="ascii")
    first = kpp.sha16_file(blk / "step_report.txt")
    kpp.write_returned(blk, {"step_report.txt": first})
    for name in ("step_report.txt", kpp.RETURNED_JOURNAL):
        (run / name).write_bytes((blk / name).read_bytes())
    before = kpp._data_files(run, {kpp._key(Path("main.ps1"))})
    (run / "step_report.txt").write_text("second\n", encoding="ascii")
    assert kpp.after_step(blk, run, files, before, [blk / "main.ps1"], None) == "pkg_changed"
    assert (blk / "step_report.txt").read_text(encoding="ascii") == "first\n"
    assert kpp.read_returned(blk) == {"step_report.txt": first}


def test_b44_p1ir_every_data_file_of_the_copy_is_read_only_reports_too(env, tmp_path):
    blk = env.root / "b35"
    _cfg(env)
    (blk / "old_report.txt").write_text("r\n", encoding="ascii")
    kpp.write_returned(blk, {"old_report.txt": kpp.sha16_file(blk / "old_report.txt")})
    files = kpp.package_files(env.root, "b35")
    made = kpp.make_run_copy(blk, files, tmp_path / "base", kpp.data_sha16(env.root, "b35"))
    assert made is not None
    run, _data = made
    assert stat.S_IMODE(os.stat(run / "config.json").st_mode) & 0o222 == 0
    assert stat.S_IMODE(os.stat(run / "old_report.txt").st_mode) & 0o222 == 0    # B44 P-1i-r: an input too
    kpp._rmtree_force(run)


@pytest.mark.parametrize("before,now,returned,bad", [
    ({"c.json": "a"}, {"c.json": "a"}, {}, []),
    ({"c.json": "a"}, {"c.json": "b"}, {}, ["c.json"]),
    ({"c.json": "a"}, {}, {}, ["c.json"]),
    ({"r.txt": "a"}, {"r.txt": "b"}, {"r.txt": "a"}, ["r.txt"]),      # B44 P-1i-r: a past report is an input
    ({"r.txt": "a"}, {"r.txt": "b"}, {"r.txt": "z"}, ["r.txt"]),      # returned, then edited: an input again
    ({"kpp_run_20261213_101010.log": "a"}, {}, {}, ["kpp_run_20261213_101010.log"]),   # B44: service file too
    ({"kpp_settings.json": "a"}, {"kpp_settings.json": "b"}, {}, ["kpp_settings.json"]),
    ({"c.json": "a"}, {"c.json": "a", "new.txt": "n"}, {}, ["new.txt"]),   # B44 P-1k: a new name outside out/
])
def test_b41_p1g_input_changed_rule(before, now, returned, bad):
    assert kpp.input_changed(before, now, returned) == bad


# --------------------------------------------------------------------------------------- LOW-12a
def test_b41_low12a_liar_dirty_result_returns_no_data_into_the_block_folder(env):
    """Mutation N14 (audit B39 / B40): a foreign file in the copy -> RED and the step's new report stays out."""
    def act(script, cwd):
        (cwd / "new_report.txt").write_text("report\n", encoding="ascii")
        (cwd / "evil.ps1").write_text("Write-Host x\n", encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert not (env.root / "b35" / "new_report.txt").exists()
    assert not (env.root / "b35" / kpp.RETURNED_JOURNAL).exists()


def test_b41_low12a_after_step_direct_dirty_copy_writes_nothing(tmp_path):
    blk, run = tmp_path / "blk", tmp_path / "run"
    blk.mkdir()
    run.mkdir()
    (blk / "main.ps1").write_text("x\n", encoding="ascii")
    (run / "main.ps1").write_text("x\n", encoding="ascii")
    files = {"main.ps1": kpp.sha16_file(blk / "main.ps1")}
    (run / "new_report.txt").write_text("r\n", encoding="ascii")
    (run / "foreign.exe").write_bytes(b"MZ")
    assert kpp.after_step(blk, run, files, {}, [blk / "main.ps1"], None) == "pkg_changed"
    assert sorted(p.name for p in blk.iterdir()) == ["main.ps1"]


# --------------------------------------------------------------------------------------- LOW-10a
@pytest.mark.parametrize("name", ["kpp_settings.json", "kpp_selfrun.log", "kpp_.log", "started.json",
                                  "started_run_b35.flag", "x.flag", "kpp_run_1.json", "PROGRESS_notes.txt", "PROGRESS_b35.txt",
                                  "REQUEST_notes.json", "REQUEST_B35.json", "my_REQUEST_B35_RUN.json",
                                  "kpp_run_20261213_151238.log.txt"])
def test_b41_low10a_names_that_only_look_like_service_files_are_inputs(name):
    assert kpp.is_report_name(name) is False


@pytest.mark.parametrize("name", ["REQUEST_B35_RUN.json", "REQUEST_B41b_SELFRUN.json", "kpp_selfrun_20261213_151238.log",
                                  "kpp_push_stage_20261213_211010.log", "started_run_b40_20261213_192027.flag",
                                  "started_push_promote_b40_20261213_222945.flag", "PROGRESS_b41.md"])
def test_b41_low10a_exact_service_shapes_are_recognised(name):
    assert kpp.is_report_name(name) is True


def test_b41_low10a_liar_g4_kpp_settings_changed_after_the_card_is_refused(env):
    """Audit B40 (g4, repeat of B39): an input named kpp_settings.json changed after the card."""
    f = env.root / "b35" / "kpp_settings.json"
    f.write_text('{"mode": "card"}', encoding="ascii")
    d = _pressed(env)
    f.write_text('{"mode": "CHANGED AFTER THE CARD"}', encoding="ascii")
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == []


# --------------------------------------------------------------------------------------- NOTE-10
def test_b41_note10_journal_name_in_another_case_is_never_returned(env, monkeypatch):
    """NTFS compares names without case: a step writing KPP_RETURNED.JSON must not reach the journal of origin.
    Simulated by the case-folding _key of Windows (no os.name swap, G57)."""
    monkeypatch.setattr(kpp, "_key", lambda p: os.path.normpath(str(p)).casefold())
    k = _k(env, Dropper(lambda s, c: (c / "KPP_RETURNED.JSON").write_text('{"files": {}}', encoding="ascii")))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r      # B44 P-1k: a new file in the copy
    assert not (env.root / "b35" / "KPP_RETURNED.JSON").exists()
