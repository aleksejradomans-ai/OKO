"""B36 P-1 (audit of B35, HIGH): the button must not run a file swapped after the check. Liar tests of the "closed
folder" in kpp.Kpp.launch: the package files (two lists, scripts, FILES entries) and the request file are held with
read sharing only, the package hash / request / condition are recomputed UNDER that hold, the step runs, and only then
is the hold released. Every swap between the press and the launch is a refusal (pkg_changed) with no launch."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused (env, zone isolation, judge passthrough)
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, press,
)


class RecHold:
    """Holder that records the held paths and whether the launcher ran inside the hold."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.paths = None
        self.inside = False
        self.entered = self.exited = 0

    def __call__(self, paths):
        self.paths = [Path(p) for p in paths]
        return self

    def __enter__(self):
        if self.fail:
            raise PermissionError(32, "sharing violation")
        self.entered += 1
        self.inside = True
        return self

    def __exit__(self, *exc):
        self.exited += 1
        self.inside = False
        return False


def _pressed(env, block="b35", action="SELFRUN", k=None):
    k = k or env.k
    d = press(k, card(env, block, action, k=k))
    assert d.go and d.code == "ok", d.code
    return k, d


def _assert_refused_no_launch(env, k, r):
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == []
    d2 = press(k, card(env, "b36", "SELFRUN", k=k))          # the lock was released: another press goes through
    assert d2.go and d2.code == "ok", d2.code


def test_b36_p1_script_swapped_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / "selfrun_b35.ps1").write_text("Write-Output 'SIGNAL: 1'; evil\n", encoding="ascii")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_cmd_swapped_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / "selfrun_b35.cmd").write_text("@echo off\r\ncalc.exe\r\n", encoding="ascii")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_files_entry_swapped_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / "files" / "src" / "x.py").write_text("X = 2\n", encoding="ascii")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_block_file_swapped_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / "gen" / "tool.py").write_text("T = 2\n", encoding="ascii")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_request_swapped_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / kpp.request_name("b35", "SELFRUN")).write_text('{"block": "b35", "action": "SELFRUN", '
                                                                       '"pkg_sha16": "0000000000000000"}',
                                                                       encoding="utf-8")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_lists_swapped_after_press_are_refused(env):
    k, d = _pressed(env)
    lp = env.root / "b35" / f"SCRIPTS_{kpp.task_of('b35')}.txt"
    lp.write_text(lp.read_text(encoding="ascii") + "# comment\n", encoding="ascii")
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_launch_runs_inside_the_hold_of_every_package_file(env):
    hold = RecHold()
    seen = []
    orig = env.launcher.__call__

    def launcher(script, cwd, log_path, timeout_s):
        seen.append(hold.inside)
        return orig(script, cwd, log_path, timeout_s)

    k = kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=launcher, clock=env.clock,
                elevated=lambda: False, holder=hold)
    k, d = _pressed(env, k=k)
    assert k.launch(d)["result"] == "GREEN"
    assert seen == [True] and hold.entered == 1 and hold.exited == 1 and not hold.inside
    b = env.root / "b35"
    want = {b / f"SCRIPTS_{kpp.task_of('b35')}.txt", b / f"FILES_{kpp.task_of('b35')}.txt",
            b / "files" / "src" / "x.py", b / "gen" / "tool.py", b / kpp.request_name("b35", "SELFRUN")}
    want |= {b / n.format(b="b35") for n in kpp.SCRIPT_NAMES.values()}
    want |= {b / (n.format(b="b35")[:-4] + ".ps1") for n in kpp.SCRIPT_NAMES.values()}
    assert set(hold.paths) == want


def test_b36_p1_nothing_to_hold_is_refused_even_if_the_hash_matches(env, monkeypatch):
    """B37 LOW-1 (audit B36): returned -- it was in the first B36 snapshot 234bd09 and lost before b9f8fe6; it is the
    only test that kills mutant M27 (launch() without the `not pkg_listed` refusal)."""
    k, d = _pressed(env)
    monkeypatch.setattr(kpp, "package_paths", lambda root, block: [])
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_hold_released_when_the_launcher_raises(env):
    hold = RecHold()

    def boom(*a, **kw):
        raise RuntimeError("launcher broke")

    k = kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=boom, clock=env.clock,
                elevated=lambda: False, holder=hold)
    k, d = _pressed(env, k=k)
    r = k.launch(d)
    assert r["result"] == "RED" and r["code"] == "internal"
    assert hold.entered == 1 and hold.exited == 1 and not hold.inside


def test_b36_p1_package_that_cannot_be_held_is_refused(env):
    hold = RecHold(fail=True)
    k = kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=env.launcher,
                clock=env.clock, elevated=lambda: False, holder=hold)
    k, d = _pressed(env, k=k)
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_file_deleted_after_press_is_refused(env):
    k, d = _pressed(env)
    (env.root / "b35" / "gen" / "tool.py").unlink()
    _assert_refused_no_launch(env, k, k.launch(d))


def test_b36_p1_control_clean_package_still_green(env):
    k, d = _pressed(env)
    assert k.launch(d)["result"] == "GREEN"
    # B38 P-1c: exactly one launch of selfrun_b35.cmd, from the run copy (bot run folder), not from the block folder
    assert [p.name for p in env.launcher.calls] == ["selfrun_b35.cmd"]
    assert env.launcher.calls[0].parent.parent == env.db.parent / "kpp_run"


def test_b36_p1_package_paths_bad_lists_give_nothing(tmp_path):
    (tmp_path / "b35").mkdir()
    assert kpp.package_paths(tmp_path, "b35") == []


def test_b36_p1_hold_closes_what_it_opened_when_one_file_is_missing(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("a", encoding="ascii")
    h = kpp.PackageHold([a, tmp_path / "missing.txt"])
    with pytest.raises(OSError):
        h.__enter__()
    assert h._h == []


# B39 LOW-2 (audit B36/B37/B38): the platform branch `if os.name == "nt"` inside one test hid a platform difference
# from known-skips. Two tests now, each with an explicit skip named in its platform's known-skips list.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows share modes (CreateFileW FILE_SHARE_READ) exist only on Windows")
def test_b39_p1_hold_denies_write_rename_delete_on_windows(tmp_path):
    """Windows (the PC): the share-mode hold denies write, rename and delete while held; after the hold the file is
    writable again."""
    f = tmp_path / "selfrun_b99.ps1"
    f.write_text("Write-Output 'SIGNAL: 1'\n", encoding="ascii")
    with kpp.PackageHold([f]) as h:
        assert f.read_text(encoding="ascii").startswith("Write-Output")        # readers still work
        assert len(h._h) == 1
        with pytest.raises(OSError):
            f.write_text("evil\n", encoding="ascii")
        with pytest.raises(OSError):
            f.unlink()
        with pytest.raises(OSError):
            f.rename(tmp_path / "other.ps1")
    assert h._h == []
    f.write_text("after\n", encoding="ascii")
    assert f.read_text(encoding="ascii") == "after\n"


def test_b39_p1_hold_keeps_files_readable_and_releases_every_handle(tmp_path):
    """Every platform: held files stay readable, the hold keeps one handle per file, every handle is released on exit
    and the file is writable again after the step. (The Windows-only denial of write / rename / delete is the test
    above; the CI rule «Linux skips = Windows skips + Windows-only tests» allows no Linux-only skip.)"""
    f = tmp_path / "selfrun_b99.ps1"
    f.write_text("Write-Output 'SIGNAL: 1'\n", encoding="ascii")
    with kpp.PackageHold([f]) as h:
        assert f.read_text(encoding="ascii").startswith("Write-Output")
        assert len(h._h) == 1
    assert h._h == []
    f.write_text("after\n", encoding="ascii")
    assert f.read_text(encoding="ascii") == "after\n"
