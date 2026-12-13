"""B40 NOTE-2 / NOTE-6 (audits B38/B39). NOTE-2: whoami and icacls are run by their full System32 path (from the
kernel, not PATH) -- a file of the same name in the working folder or earlier in PATH is never run; no System32 known ->
the copy is not protected (fail closed). NOTE-6: the output tray _kpp_out gets a receipt (what it held, when it was
moved) kept apart from the tray, and trays older than KPP_OUT_KEEP_DAYS are removed only when their receipt names them."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed

SYS = str(Path("C:/Windows/System32"))
SID = "S-1-5-21-1-2-3-1001"
NOW = 1797000000.0          # fixed wall time (12.12.2026); the KPP itself stamps receipts with the real clock, later


class FakeRun:
    """Stands in for subprocess.run: records every argv; whoami answers with a SID line, icacls with rc."""

    def __init__(self, icacls_rc=0, raise_on=None):
        self.calls, self.icacls_rc, self.raise_on = [], icacls_rc, raise_on

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        name = Path(argv[0]).name.lower()
        if self.raise_on and name == self.raise_on:
            raise OSError("cannot start " + name)
        if name == "whoami.exe":
            return SimpleNamespace(returncode=0, stdout=f'"host\\\\bot","{SID}"\n')
        return SimpleNamespace(returncode=self.icacls_rc, stdout="")


def _tool(name):
    return kpp.sys_tool(name, SYS)


# --------------------------------------------------------------------------------------- NOTE-2
def test_b40_note2_sys_tool_is_the_full_system32_path():
    assert kpp.sys_tool("icacls", SYS) == str(Path(SYS) / "icacls.exe")
    assert kpp.sys_tool("whoami", SYS) == str(Path(SYS) / "whoami.exe")
    assert kpp.sys_tool("icacls", "") is None


def test_b40_note2_protect_runs_whoami_and_icacls_only_by_full_path(tmp_path):
    fr = FakeRun()
    assert kpp.protect_dir_windows(tmp_path / "run_1", run=fr, tool=_tool) is True
    assert [c[0] for c in fr.calls] == [str(Path(SYS) / "whoami.exe"), str(Path(SYS) / "icacls.exe")]
    assert fr.calls[0][1:] == ["/user", "/fo", "csv", "/nh"]
    assert fr.calls[1][1:] == kpp.acl_argv(tmp_path / "run_1", SID)[1:]
    assert not any(c[0] in ("whoami", "icacls", "whoami.exe", "icacls.exe") for c in fr.calls)


@pytest.mark.parametrize("missing", ["whoami", "icacls"])
def test_b40_note2_liar_tool_not_located_means_no_protection_and_no_icacls(tmp_path, missing):
    fr = FakeRun()
    assert kpp.protect_dir_windows(tmp_path, run=fr,
                                   tool=lambda n: None if n == missing else _tool(n)) is False
    assert not any(Path(c[0]).name == "icacls.exe" for c in fr.calls)


@pytest.mark.parametrize("fr", [FakeRun(icacls_rc=5), FakeRun(raise_on="icacls.exe"), FakeRun(raise_on="whoami.exe")])
def test_b40_note2_liar_failing_tool_is_not_protected(tmp_path, fr):
    assert kpp.protect_dir_windows(tmp_path, run=fr, tool=_tool) is False


def test_b40_note2_no_bare_tool_name_is_passed_to_subprocess_in_kpp():
    src = Path(kpp.__file__).read_text(encoding="utf-8")
    assert 'run(["whoami"' not in src and 'run(["icacls"' not in src
    assert "argv[0] = exe" in src and "GetSystemDirectoryW" in src


# --------------------------------------------------------------------------------------- NOTE-6
def _tray_act(script, cwd):
    (cwd / kpp.OUT_DIR / "report.html").write_text("<p>ok</p>", encoding="ascii")
    (cwd / kpp.OUT_DIR / "sub").mkdir()
    (cwd / kpp.OUT_DIR / "sub" / "chart.png").write_bytes(b"\x89PNG\r\n")


def test_b40_note6_moved_tray_has_a_receipt_apart_from_the_tray(env):
    k = _k(env, Dropper(_tray_act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    out_root = env.root / kpp.OUT_ROOT
    trays = list((out_root / "b35").iterdir())
    assert len(trays) == 1
    tray = trays[0]
    assert sorted(p.relative_to(tray).as_posix() for p in tray.rglob("*") if p.is_file()) == ["report.html",
                                                                                               "sub/chart.png"]
    rp = out_root / kpp.RECEIPTS_DIR / "b35" / f"{tray.name}.json"
    body = json.loads(rp.read_text(encoding="utf-8"))
    assert body["schema"] == "kpp-out-receipt-1" and body["block"] == "b35" and body["tray"] == tray.name
    assert body["files"] == {"report.html": kpp.sha16_file(tray / "report.html"),
                             "sub/chart.png": kpp.sha16_file(tray / "sub" / "chart.png")}
    assert isinstance(body["moved_ts"], int) and body["moved_ts"] >= int(NOW)
    assert body["moved_at"] == kpp.dt.datetime.fromtimestamp(body["moved_ts"], kpp.dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert not list(rp.parent.glob("*.tmp"))


def test_b40_note6_empty_tray_writes_no_receipt(env):
    k = _k(env, Dropper(lambda s, c: None))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    assert not (env.root / kpp.OUT_ROOT / kpp.RECEIPTS_DIR).exists()


def _old_tray(out_root: Path, block: str, name: str, age_days: float, now: float) -> Path:
    tray = out_root / block / name
    (tray / "x").mkdir(parents=True)
    (tray / "x" / "r.txt").write_text("r\n", encoding="ascii")
    rp = kpp.write_out_receipt(tray, now - age_days * 86400)
    assert rp.is_file()
    return tray


def test_b40_note6_prune_removes_only_old_receipted_trays_and_keeps_the_receipt(tmp_path):
    now = NOW
    out_root = tmp_path / kpp.OUT_ROOT
    old = _old_tray(out_root, "b35", "selfrun_1_aaaaaaaa", kpp.KPP_OUT_KEEP_DAYS + 1, now)
    young = _old_tray(out_root, "b35", "selfrun_2_bbbbbbbb", kpp.KPP_OUT_KEEP_DAYS - 1, now)
    r = kpp.prune_out(out_root, now)
    assert r == {"removed": [old.name], "kept": 1, "failed": []}
    assert not old.exists() and young.is_dir()
    body = json.loads((out_root / kpp.RECEIPTS_DIR / "b35" / f"{old.name}.json").read_text(encoding="utf-8"))
    assert body["pruned_at"].endswith("Z") and body["files"] == {"x/r.txt": kpp.sha16_file(young / "x" / "r.txt")}
    assert kpp.prune_out(out_root, now) == {"removed": [], "kept": 1, "failed": []}


def test_b40_note6_liar_folder_without_receipt_is_never_removed(tmp_path):
    now = NOW
    out_root = tmp_path / kpp.OUT_ROOT
    stray = out_root / "b35" / "not_from_kpp"
    stray.mkdir(parents=True)
    (stray / "keep.txt").write_text("k\n", encoding="ascii")
    os.utime(stray, (now - 400 * 86400, now - 400 * 86400))
    _old_tray(out_root, "b35", "selfrun_1_aaaaaaaa", 400, now)
    r = kpp.prune_out(out_root, now)
    assert r["removed"] == ["selfrun_1_aaaaaaaa"] and (stray / "keep.txt").is_file()


@pytest.mark.parametrize("edit", [{"tray": "other"}, {"block": "b36"}, {"moved_ts": "0"}, None])
def test_b40_note6_liar_receipt_that_does_not_name_its_tray_removes_nothing(tmp_path, edit):
    now = NOW
    out_root = tmp_path / kpp.OUT_ROOT
    tray = _old_tray(out_root, "b35", "selfrun_1_aaaaaaaa", 400, now)
    rp = out_root / kpp.RECEIPTS_DIR / "b35" / f"{tray.name}.json"
    if edit is None:
        rp.write_text("{broken", encoding="utf-8")
    else:
        body = json.loads(rp.read_text(encoding="utf-8"))
        body.update(edit)
        rp.write_text(json.dumps(body), encoding="utf-8")
    r = kpp.prune_out(out_root, now)
    assert r["removed"] == [] and tray.is_dir()
    assert r["failed"] or r["kept"] == 1


def test_b40_note6_liar_tray_link_is_not_followed(tmp_path):
    now = NOW
    out_root = tmp_path / kpp.OUT_ROOT
    tray = _old_tray(out_root, "b35", "selfrun_1_aaaaaaaa", 400, now)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("p\n", encoding="ascii")
    kpp._rmtree_force(tray)
    try:
        os.symlink(outside, tray, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink right here")
    r = kpp.prune_out(out_root, now)
    assert r["removed"] == [] and r["failed"] == [tray.name] and (outside / "precious.txt").is_file()


def test_b40_note6_launch_prunes_old_trays_and_reports_it(env):
    now = NOW
    old = _old_tray(env.root / kpp.OUT_ROOT, "b36", "run_1_cccccccc", kpp.KPP_OUT_KEEP_DAYS + 5, now)
    k = _k(env, Dropper(_tray_act))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    assert not old.exists() and k.out_pruned["removed"] == [old.name] and k.out_pruned["failed"] == []


def test_b40_note6_liar_receipt_not_written_turns_the_step_red(env, monkeypatch):
    def boom(out_dest, now):
        raise OSError("disk full")
    monkeypatch.setattr(kpp, "write_out_receipt", boom)
    k = _k(env, Dropper(_tray_act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r
