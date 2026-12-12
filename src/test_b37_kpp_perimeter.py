"""B37 P-1a (audit B36, HIGH): closed perimeter of the block folder for the KPP button. Liars: an unlisted .ps1 /
powershell.cmd / executable anywhere in the block folder -- before the card or dropped after the press -- is a refusal
(pkg_changed) and nothing runs; data files (reports, logs, flags) are not executables and keep the package GREEN.
The launched step gets an environment where cmd.exe does not search the current folder and PATH has no relative
entries."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused (env, zone isolation, judge passthrough)
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press,
)


def _pressed(env, block="b35", action="SELFRUN"):
    d = press(env.k, card(env, block, action))
    assert d.go and d.code == "ok", d.code
    return d


def _refused_no_launch(env, r):
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == []


# --------------------------------------------------------------------------------------- the hash itself
@pytest.mark.parametrize("rel", ["evil.ps1", "powershell.cmd", "POWERSHELL.CMD", "x.bat", "tool.exe", "gen/extra.py",
                                 "files/src/deep/z.ps1", "sub/dir/run.vbs", "m.psm1", "a.Ps1"])
def test_b37_p1a_unlisted_executable_breaks_the_package(tmp_path, rel):
    make_block(tmp_path, "b35")
    ok, why, _n = kpp.package_sha16(tmp_path, "b35")
    assert ok and why == ""
    f = tmp_path / "b35" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("evil\n", encoding="ascii")
    assert kpp.package_sha16(tmp_path, "b35") == (None, "foreign_exec", set())
    assert kpp.foreign_exec(tmp_path / "b35", []) and rel.lower() in [x.lower() for x in
                                                                      kpp.foreign_exec(tmp_path / "b35", [])]


@pytest.mark.parametrize("rel", ["run_b35_report.txt", "kpp_selfrun_20261211_120000.log", "started.flag",
                                 "AUDIT_GATE_B35.txt", "PROGRESS_b35.md", "final/FILES_B35.txt", "metrics.csv"])
def test_b37_p1a_data_files_keep_the_package(tmp_path, rel):
    make_block(tmp_path, "b35")
    before = kpp.package_sha16(tmp_path, "b35")
    f = tmp_path / "b35" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("data\n", encoding="ascii")
    assert kpp.package_sha16(tmp_path, "b35") == before and before[0]


def test_b37_p1a_listed_files_are_not_foreign(tmp_path):
    make_block(tmp_path, "b35")
    assert kpp.foreign_exec(tmp_path / "b35", kpp.package_paths(tmp_path, "b35")) == []
    assert kpp.foreign_exec(tmp_path / "b35", [])                  # with nothing listed every script is foreign


def test_b37_p1a_unreadable_folder_is_foreign(tmp_path):
    assert kpp.foreign_exec(tmp_path / "missing", []) == ["<unreadable>"]


# --------------------------------------------------------------------------------------- card / press / launch
def test_b37_p1a_liar_unlisted_ps1_present_before_the_card_gives_no_card(env):
    from test_b35_kpp import write_request
    (env.root / "b35" / "helper.ps1").write_text("Remove-Item -Recurse data\n", encoding="ascii")
    write_request(env.root, "b35", "SELFRUN")
    items = env.k.scan(OWNER)
    assert [c for c in items if isinstance(c, kpp.Card) and c.block == "b35"] == []
    assert env.launcher.calls == []


@pytest.mark.parametrize("rel", ["helper.ps1", "powershell.cmd", "gen/second.py", "files/src/y.ps1"])
def test_b37_p1a_liar_executable_dropped_after_the_press_is_refused(env, rel):
    d = _pressed(env)
    f = env.root / "b35" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("evil\n", encoding="ascii")
    _refused_no_launch(env, env.k.launch(d))


def test_b37_p1a_control_report_written_after_the_press_still_green(env):
    d = _pressed(env)
    (env.root / "b35" / "run_b35_report.txt").write_text("report\n", encoding="ascii")
    assert env.k.launch(d)["result"] == "GREEN"


# --------------------------------------------------------------------------------------- environment of the step
def test_b37_p1a_launch_env_no_current_folder_search_and_absolute_path_only():
    absd = str(Path(os.path.abspath(os.sep)) / "Windows" / "System32")
    src = {"PATH": os.pathsep.join([".", "", "relative\\bin", absd]), "OKO_TOKEN": "x", "HOME": "h"}
    e = kpp.launch_env(src)
    assert e["NoDefaultCurrentDirectoryInExePath"] == "1"
    assert e["PATH"].split(os.pathsep) == [absd]
    assert "OKO_TOKEN" not in e and e["HOME"] == "h"


def test_b37_p1a_default_launcher_uses_the_closed_env(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(kpp.subprocess, "run", fake_run)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(tmp_path)]))
    kpp._default_launcher(tmp_path / "s.cmd", tmp_path, tmp_path / "s.log", 5)
    assert seen["env"]["NoDefaultCurrentDirectoryInExePath"] == "1"
    assert seen["env"]["PATH"] == str(tmp_path) and seen["shell"] is False
