"""B46 / S-2 (MEDIUM): the boundary itself is checked, not only the path inside it.

Invariant: the allowed root of guard_path is a folder on a fixed local drive; never a whole drive, a removable / network /
unknown disk, a UNC or device form; Windows system folders are refused on every drive letter.
The kinds are injected (path_guard.drive_kind), so the liars run on Linux too; w1 asks the real Windows API."""
from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

import path_guard as pg

WIN = PureWindowsPath


@pytest.mark.parametrize("kind", ["removable", "remote", "cdrom", "ramdisk", "unknown"])
def test_b46_s2_r1_root_on_a_wrong_drive_is_refused(tmp_path, monkeypatch, kind):
    root = tmp_path / "oko"
    root.mkdir()
    monkeypatch.setattr(pg, "drive_kind", lambda p: kind)
    with pytest.raises(pg.SecurityAccessViolation, match=kind):
        pg.guard_path(root / "x.txt", allowed_root=root)


@pytest.mark.parametrize("kind", ["fixed", "posix"])
def test_b46_s2_r1_twin_fixed_drive_passes(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(pg, "drive_kind", lambda p: kind)
    assert pg.guard_path(tmp_path / "x.txt", allowed_root=tmp_path) == (tmp_path / "x.txt").resolve()


def test_b46_s2_r2_the_kind_is_asked_for_the_root_after_resolve(tmp_path, monkeypatch):
    """A link inside the project that leads to another drive: the drive of the target decides."""
    real, link = tmp_path / "usb" / "oko", tmp_path / "link"
    real.mkdir(parents=True)
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("links need a right on Windows")
    monkeypatch.setattr(pg, "drive_kind", lambda p: "removable" if "usb" in p.parts else "fixed")
    with pytest.raises(pg.SecurityAccessViolation, match="removable"):
        pg.guard_path(link / "x.txt", allowed_root=link)


def test_b46_s2_r3_a_whole_drive_is_not_a_root(tmp_path):
    with pytest.raises(pg.SecurityAccessViolation, match="whole drive"):
        pg.guard_path(tmp_path / "x.txt", allowed_root=Path(tmp_path.anchor))


@pytest.mark.parametrize("p", [r"C:\Windows", r"c:\windows\System32\x.dll", r"D:\Windows\System32", r"E:\WINDOWS",
                               r"D:\Program Files\x", r"E:\Program Files (x86)", r"F:\ProgramData\y", r"D:\Windows.\x",
                               r"E:\System Volume Information", r"D:\$Recycle.Bin\a"])
def test_b46_s2_r4_system_folders_on_every_drive(p):
    assert pg.system_dir(WIN(p), system_root="")


@pytest.mark.parametrize("p", [r"C:\work\data", r"D:\a\OKO\OKO", r"C:\Temp\pytest-0", r"D:\work\Windows",
                               r"D:\WindowsBackup", "C:\\"])
def test_b46_s2_r4_twin_ordinary_folders(p):
    assert not pg.system_dir(WIN(p), system_root=r"C:\Windows")


def test_b46_s2_r5_system_root_from_the_environment():
    assert pg.system_dir(WIN(r"D:\WINNT\System32"), system_root=r"D:\WINNT")
    assert not pg.system_dir(PurePosixPath("/windows/x"), system_root="")


@pytest.mark.parametrize("raw,bad", [(r"\\srv\share\x", True), (r"\\?\C:\Windows", True), (r"\\.\C:\x", True), ("//srv/share", True),
                                     (WIN(r"\\srv\share"), True), (r"C:\work", False), ("data/x", False), (r"\work", False)])
def test_b46_s2_r6_network_and_device_forms(raw, bad):
    assert pg.special_form(raw) is bad


@pytest.mark.parametrize("arg", ["candidate", "root"])
def test_b46_s2_r7_forms_and_system_folders_are_wired_into_guard_path(tmp_path, monkeypatch, arg):
    """r4 and r6 check pure functions; here guard_path itself must ask them, for the path and for the root."""
    monkeypatch.setattr(pg, "drive_kind", lambda p: "fixed")
    f, root = tmp_path / "x.txt", tmp_path
    seen = []
    monkeypatch.setattr(pg, "system_dir", lambda p, system_root=None: seen.append(p) or p == (f if arg == "candidate" else root).resolve())
    with pytest.raises(pg.SecurityAccessViolation, match="system directory"):
        pg.guard_path(f, allowed_root=root)
    monkeypatch.setattr(pg, "system_dir", lambda p, system_root=None: False)
    monkeypatch.setattr(pg.sys, "platform", "win32")
    monkeypatch.setattr(pg, "special_form", lambda raw: raw is (f if arg == "candidate" else root))
    with pytest.raises(pg.SecurityAccessViolation, match="Network or device"):
        pg.guard_path(f, allowed_root=root)


def test_b46_s2_w1_the_real_system_answers(tmp_path):
    """The real drive_kind of this machine; the rest asks the Windows API (Windows CI and the PC)."""
    if sys.platform != "win32":
        assert pg.drive_kind(tmp_path.resolve()) == "posix"
        return
    assert pg.drive_kind(tmp_path.resolve()) == "fixed"
    assert pg.guard_path(tmp_path / "x", allowed_root=tmp_path)
    free = [c for c in "BQXYZ" if not Path(f"{c}:\\").exists()]
    if free:
        with pytest.raises((pg.SecurityAccessViolation, OSError)):
            pg.guard_path(Path(f"{free[0]}:\\oko\\x"), allowed_root=Path(f"{free[0]}:\\oko"))
    for bad in (r"\\localhost\C$\oko", r"\\?\C:\Windows"):
        with pytest.raises(pg.SecurityAccessViolation):
            pg.guard_path(Path(bad), allowed_root=Path(bad))
