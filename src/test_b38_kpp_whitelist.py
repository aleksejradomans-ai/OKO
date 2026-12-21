"""B38 P-1b / P-1c / LOW-6 (audit B37). P-1b: the perimeter of the block folder is a WHITE list -- a file is either a
listed package file or an inert data file (DATA_EXT); a Python extension module (.pyd / .so), .psc1, .cdxml, .xaml,
.sct, .wsc, .inf, .ocx, a file without an extension ... is foreign -> pkg_changed, no card, no launch. P-1c: the step runs
from a run copy that holds ONLY the checked bytes (+ inert data); after the step the perimeter is checked again (run copy
and block folder) -- a file dropped while the step runs, or a changed listed file, turns the receipt RED pkg_changed.
LOW-6: links and junctions are foreign, tested without a platform skip."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused (env, zone isolation, judge passthrough)
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)

AUDIT_B37_TYPES = ["json.pyd", "_socket.pyd", "gen/json.pyd", "gen/json.cpython-312-x86_64-linux-gnu.so", "x.psc1",
                   "m.cdxml", "w.xaml", "s.sct", "c.wsc", "i.inf", "a.ocx", "evil", "gen/noext", "files/src/z.PYD",
                   "x.txt.ps1", "lib.dll.bak", "t.tmp"]


def _pressed(env, block="b35", action="SELFRUN", k=None):
    d = press(k or env.k, card(env, block, action, k=k))
    assert d.go and d.code == "ok", d.code
    return d


# --------------------------------------------------------------------------------------- P-1b: the white list
@pytest.mark.parametrize("name,ok", [("r.txt", True), ("R.TXT", True), ("k.log", True), ("a.json", True),
                                     ("e.jsonl", True), ("p.md", True), ("m.csv", True), ("s.flag", True),
                                     ("j.xml", True), ("json.py.txt", True), (".txt", False), ("x.txt.", False),
                                     ("x.txt ", False), ("x", False), ("x.pyd", False), ("x.so", False),
                                     ("x.xaml", False), ("x.ps1", False)])
def test_b38_p1b_data_name_is_a_closed_white_list(name, ok):
    assert kpp.is_data_name(name) is ok


@pytest.mark.parametrize("rel", AUDIT_B37_TYPES)
def test_b38_p1b_liar_unlisted_non_data_file_breaks_the_package(tmp_path, rel):
    make_block(tmp_path, "b35")
    assert kpp.package_sha16(tmp_path, "b35")[0]
    f = tmp_path / "b35" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"\x7fELF not data\n")
    assert kpp.package_sha16(tmp_path, "b35") == (None, "foreign_exec", set())
    assert rel.casefold() in [x.casefold() for x in kpp.foreign_exec(tmp_path / "b35", [])]


@pytest.mark.parametrize("rel", ["json.pyd", "gen/json.cpython-312-x86_64-linux-gnu.so", "w.xaml"])
def test_b38_p1b_liar_extension_module_next_to_a_listed_py_gives_no_card(env, rel):
    """Audit B37 repro: json.pyd / json.*.so next to the listed gen/tool.py would be imported instead of the stdlib."""
    f = env.root / "b35" / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"MZ extension module\n")
    write_request(env.root, "b35", "SELFRUN")
    assert [c for c in env.k.scan(OWNER) if isinstance(c, kpp.Card) and c.block == "b35"] == []
    assert env.launcher.calls == []


@pytest.mark.parametrize("rel", ["json.pyd", "x.psc1", "evil"])
def test_b38_p1b_liar_dropped_after_the_press_is_refused(env, rel):
    d = _pressed(env)
    (env.root / "b35" / rel).write_bytes(b"x\n")
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == []


# --------------------------------------------------------------------------------------- P-1c: run copy + after the step
class Dropper:
    """A launcher that does something while the step runs, then reports SIGNAL: 1 (a GREEN script)."""

    def __init__(self, act):
        self.act, self.calls, self.seen = act, [], []

    def __call__(self, script, cwd, log_path, timeout_s):
        self.calls.append(Path(script))
        self.seen.append(sorted(os.path.relpath(os.path.join(a, f), cwd).replace(os.sep, "/")
                                for a, _d, fs in os.walk(cwd) for f in fs))
        self.act(Path(script), Path(cwd))
        Path(log_path).write_text("SIGNAL: 1\n", encoding="utf-8")
        return 0, "SIGNAL: 1\n"


def _detect_layer(paths):
    """B43 P-1i: the liars built on _k test the DETECTION layer (after_step), so their step may write into the copy on
    every platform; the LOCK layer of the copy (write denied while the step runs, Windows) has its own liars in
    src/test_b43_kpp_p1i.py (i1_order / i1_rehash / i1p_rehash / i1_platform / i2_platform)."""
    import contextlib
    return contextlib.nullcontext()


def _k(env, launcher):
    return kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=launcher, clock=env.clock,
                   elevated=lambda: False, copy_holder=_detect_layer)


def test_b38_p1c_run_copy_holds_only_the_checked_bytes_and_data(env):
    (env.root / "b35" / "run_b35_report.txt").write_text("old report\n", encoding="ascii")
    lr = Dropper(lambda s, c: None)
    k = _k(env, lr)
    d = _pressed(env, k=k)
    assert k.launch(d)["result"] == "GREEN"
    run = lr.calls[0].parent
    assert run.parent == env.db.parent / "kpp_run" and run != env.root / "b35"
    want = set(kpp.package_files(env.root, "b35")) | {"run_b35_report.txt", kpp.request_name("b35", "SELFRUN")}
    assert set(lr.seen[0]) == want
    assert not run.exists()                                      # the run copy is removed after the step


def test_b38_p1c_liar_file_dropped_into_the_block_folder_during_the_step_is_red(env):
    k = _k(env, Dropper(lambda s, c: (env.root / "b35" / "helper2.ps1").write_text("evil\n", encoding="ascii")))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r


@pytest.mark.parametrize("rel", ["json.py", "gen/json.pyd", "helper2.ps1"])
def test_b38_p1c_liar_file_dropped_into_the_run_copy_during_the_step_is_red(env, rel):
    def act(s, c):
        (c / rel).parent.mkdir(parents=True, exist_ok=True)
        (c / rel).write_text("evil\n", encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r


def _writable(path):
    """B39 P-1d: listed files of the run copy are read-only; a process of the SAME account can clear that bit first --
    the liar below does exactly that, and after_step must still turn the receipt RED."""
    import stat
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    return path


def test_b38_p1c_liar_listed_file_changed_in_the_run_copy_is_red(env):
    k = _k(env, Dropper(lambda s, c: _writable(c / "gen" / "tool.py").write_text("T = 2\n", encoding="ascii")))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r


def test_b38_p1c_liar_listed_file_deleted_in_the_run_copy_is_red(env):
    k = _k(env, Dropper(lambda s, c: _writable(c / "files" / "src" / "x.py").unlink()))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r


def test_b44_p1k_liar_reports_written_beside_the_step_are_red_and_stay_out(env):
    """Was B38 «control reports written by the step come back green». B44 P-1k (audit B43): the only output of a step
    is the tray out/ -- data files written beside the step (any sub-folder) -> RED, nothing goes back, no journal."""
    def act(s, c):
        (c / "run_b35_report.txt").write_text("new report\n", encoding="ascii")
        (c / "final").mkdir(exist_ok=True)
        (c / "final" / "metrics.csv").write_text("a,b\n", encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
    assert not (env.root / "b35" / "run_b35_report.txt").exists()
    assert not (env.root / "b35" / "final" / "metrics.csv").exists()
    assert not (env.root / "b35" / kpp.RETURNED_JOURNAL).exists()
    assert kpp.package_sha16(env.root, "b35")[0]                 # the package stays intact


def test_b38_p1c_copy_that_differs_from_the_list_is_refused(env, monkeypatch):
    d = _pressed(env)
    real = kpp.sha16_file
    monkeypatch.setattr(kpp, "sha16_file", lambda p: "0" * 16 if "kpp_run" in str(p) else real(p))
    r = env.k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert env.launcher.calls == []


# --------------------------------------------------------------------------------------- LOW-6: links / junctions
class _Entry:
    def __init__(self, path, *, link=False, junction=False, is_dir=False, is_file=True):
        self.path, self.name = str(path), Path(path).name
        self._l, self._j, self._d, self._f = link, junction, is_dir, is_file

    def is_symlink(self):
        return self._l

    def is_junction(self):
        return self._j

    def is_dir(self, follow_symlinks=True):
        return self._d

    def is_file(self, follow_symlinks=True):
        return self._f


class _Scan:
    def __init__(self, entries):
        self.entries = entries

    def __enter__(self):
        return iter(self.entries)

    def __exit__(self, *a):
        return False


def test_b38_low6_liar_link_with_a_data_name_is_foreign(tmp_path, monkeypatch):
    """A link named like a report (data.txt -> outside) is foreign even if it looks like a data file."""
    d = tmp_path / "b35"
    d.mkdir()
    monkeypatch.setattr(kpp.os, "scandir", lambda p: _Scan([_Entry(d / "data.txt", link=True)]))
    assert kpp.foreign_exec(d, []) == ["data.txt"]


def test_b38_low6_liar_junction_is_foreign_and_not_walked(tmp_path, monkeypatch):
    d = tmp_path / "b35"
    (d / "jdir").mkdir(parents=True)
    (d / "jdir" / "inner.txt").write_text("x", encoding="ascii")
    monkeypatch.setattr(kpp, "_is_junction", lambda e: e.name == "jdir")
    assert kpp.foreign_exec(d, []) == ["jdir"]


def test_b38_low6_real_link_where_the_os_allows_it(tmp_path):
    d = tmp_path / "b35"
    d.mkdir()
    (tmp_path / "outside.txt").write_text("x", encoding="ascii")
    try:
        os.symlink(tmp_path / "outside.txt", d / "data.txt")
    except (OSError, NotImplementedError):                     # Windows without the symlink right: covered above
        assert kpp.foreign_exec(d, []) == []
        return
    assert kpp.foreign_exec(d, []) == ["data.txt"]


def test_b38_low6_junction_check_without_is_junction_attribute():
    class Old:                                                   # DirEntry of a Python without is_junction
        def stat(self, follow_symlinks=True):
            class S:
                st_file_attributes = 0x400
            return S()
    assert kpp._is_junction(Old()) is (os.name == "nt")
