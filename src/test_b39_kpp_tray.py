"""B39 P-1e / P-1d / LOW-6 / LOW-7 / LOW-8 (audit B38). P-1e: honest by-products of a step are not "foreign": no
__pycache__ (PYTHONDONTWRITEBYTECODE), an output tray out/ for reports and pictures that is moved OUT of the block folder
after the step. P-1d: the run copy is closed to other accounts before anything is copied and its listed files are
read-only (for the same account it stays detection: after_step turns RED). LOW-7: input data files are hashed at the
card. LOW-8: nothing goes back into a block folder that changed during the step. LOW-6: the real _is_junction path."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _Entry, _Scan, _k, _pressed


# --------------------------------------------------------------------------------------- P-1e
def test_b39_p1e_launch_env_writes_no_bytecode():
    assert kpp.launch_env({"PATH": ""})["PYTHONDONTWRITEBYTECODE"] == "1"


def test_b39_p1e_real_python_import_of_a_listed_module_stays_green(env):
    """Audit B38 (f1): the listed gen/main.py imports the listed gen/tool.py -- no __pycache__ in the copy, GREEN."""
    def act(script, cwd):
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, 'gen'); import tool"], cwd=str(cwd),
                           env=kpp.launch_env(os.environ), capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr
        assert not (cwd / "gen" / "__pycache__").exists()
    k = _k(env, Dropper(act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"


def test_b39_p1e_tray_reports_and_pictures_leave_the_block_folder(env):
    def act(script, cwd):
        (cwd / kpp.OUT_DIR / "report.html").write_text("<p>ok</p>", encoding="ascii")
        (cwd / kpp.OUT_DIR / "chart.png").write_bytes(b"\x89PNG\r\n")
    k = _k(env, Dropper(act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    outs = list((env.root / kpp.OUT_ROOT / "b35").iterdir())
    assert len(outs) == 1 and outs[0].name.startswith("selfrun_")
    assert {p.name for p in outs[0].iterdir()} == {"report.html", "chart.png"}
    assert not list((env.root / "b35").rglob("chart.png")) and kpp.package_sha16(env.root, "b35")[0]


@pytest.mark.parametrize("rel", ["report.html", "gen/chart.png"])
def test_b39_p1e_liar_non_data_outside_the_tray_is_still_red(env, rel):
    def act(script, cwd):
        (cwd / rel).write_bytes(b"x")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r


# --------------------------------------------------------------------------------------- P-1d
def test_b39_p1d_acl_argv_closes_the_copy_to_other_accounts():
    a = kpp.acl_argv(Path("C:/x/run_1"), "S-1-5-21-1-2-3-1001")
    assert a[:4] == ["icacls", str(Path("C:/x/run_1")), "/inheritance:r", "/grant:r"]
    assert "*S-1-5-21-1-2-3-1001:(OI)(CI)F" in a and "*S-1-5-18:(OI)(CI)F" in a
    assert not any("Everyone" in x or "S-1-1-0" in x or "Users" in x for x in a)


def test_b39_p1d_protection_comes_before_the_first_copied_byte_and_code_is_read_only(env, monkeypatch):
    order = []
    real_p, real_c = kpp.protect_dir, __import__("shutil").copyfile
    monkeypatch.setattr(kpp, "protect_dir", lambda p: (order.append(("protect", Path(p).name)), real_p(p))[1])
    import shutil
    monkeypatch.setattr(shutil, "copyfile", lambda a, b: (order.append(("copy", Path(b).name)), real_c(a, b))[1])
    seen = {}

    def act(script, cwd):
        seen["mode"] = os.stat(cwd / "gen" / "tool.py").st_mode
    k = _k(env, Dropper(act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    kinds = [o[0] for o in order]
    assert kinds[:2] == ["protect", "protect"] and "copy" in kinds and kinds.index("copy") > 1
    assert order[0][1] == "kpp_run" and order[1][1].startswith("run_")
    assert not seen["mode"] & stat.S_IWUSR


@pytest.mark.parametrize("which", [0, 1])
def test_b39_p1d_liar_protection_failed_nothing_runs(env, monkeypatch, which):
    calls = []
    monkeypatch.setattr(kpp, "protect_dir", lambda p: (calls.append(p), len(calls) - 1 != which)[1])
    d = _pressed(env)
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == [] and not list((env.db.parent / "kpp_run").glob("run_*"))


# --------------------------------------------------------------------------------------- LOW-7
# B40 LOW-10 (Operator Q10=[1]): reports of steps are excluded by origin (kpp_returned.json), not by name -> False now.
@pytest.mark.parametrize("name,report", [("run_b35_report.txt", False), ("push_b35_stage_metrics_1.txt", False),
                                         ("kpp_selfrun_1.log", True), ("started_run_b35_1.flag", True),
                                         ("REQUEST_B35_RUN.json", True), ("PROGRESS_b35.md", True),
                                         ("config.json", False), ("requirements.txt", False), ("list.csv", False)])
def test_b39_low7_report_names(name, report):
    assert kpp.is_report_name(name) is report


def test_b39_low7_liar_input_data_changed_after_the_card_is_refused(env):
    (env.root / "b35" / "config.json").write_text('{"target": "card"}', encoding="ascii")
    d = _pressed(env)
    (env.root / "b35" / "config.json").write_text('{"target": "CHANGED AFTER THE CARD"}', encoding="ascii")
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed" and env.launcher.calls == []


def test_b39_low7_schema_carries_the_data_hash(env):
    import sqlite3
    assert kpp.SCHEMA == "kpp-v4"          # B46 P-2: launch.out_sha
    cols = [r[1] for r in sqlite3.connect(str(env.db)).execute("PRAGMA table_info(nonce)")]
    assert "data_sha16" in cols


# --------------------------------------------------------------------------------------- LOW-8
def test_b39_low8_liar_block_folder_changed_during_the_step_gets_nothing_back(env, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()

    def act(script, cwd):
        (cwd / "final").mkdir(exist_ok=True)
        (cwd / "final" / "metrics.csv").write_text("a,b\n", encoding="ascii")
        target = env.root / "b35" / "final"
        try:
            os.symlink(outside, target, target_is_directory=True)
        except (OSError, NotImplementedError):              # no symlink right (Windows): a foreign file instead
            (env.root / "b35" / "helper9.ps1").write_text("x", encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert not (outside / "metrics.csv").exists()
    assert not (env.root / "b35" / "final" / "metrics.csv").exists()


# --------------------------------------------------------------------------------------- LOW-6 (rest)
def test_b39_low6_real_is_junction_path_without_patching():
    assert kpp._is_junction(_Entry("x", junction=True, is_dir=True, is_file=False)) is True
    assert kpp._is_junction(_Entry("x", junction=False, is_dir=True, is_file=False)) is False


def test_b39_low6_liar_junction_entry_is_foreign_through_the_real_check(tmp_path, monkeypatch):
    d = tmp_path / "b35"
    d.mkdir()
    monkeypatch.setattr(kpp.os, "scandir", lambda p: _Scan([_Entry(d / "jdir", junction=True, is_dir=True,
                                                                     is_file=False)]))
    assert kpp.foreign_exec(d, []) == ["jdir"]


def test_b39_p1d_listed_code_of_the_copy_cannot_be_overwritten_without_clearing_read_only(env):
    """The listed files of the copy carry no write right for the owner. Windows (the PC): the read-only attribute stops
    a plain overwrite (PermissionError) -- the bytes stay the checked ones and the step may end GREEN. Where the
    attribute does not stop the write (a root process on Linux CI), the change is caught after the step: RED."""
    seen = {}

    def act(script, cwd):
        f = cwd / "gen" / "tool.py"
        seen["mode"] = os.stat(f).st_mode
        try:
            f.write_text("T = 3\n", encoding="ascii")
            seen["written"] = True
        except PermissionError:
            seen["written"] = False
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert not seen["mode"] & stat.S_IWUSR
    assert (seen["written"] and r["result"] == "RED" and r["code"] == "pkg_changed") or \
        (not seen["written"] and r["result"] == "GREEN"), (seen, r)
