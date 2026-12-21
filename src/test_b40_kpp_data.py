"""B40 P-1f / LOW-10 (audit B39, Operator Q9=[1], Q10=[1]). P-1f: the data files are checked twice -- in the block
folder under the hold (B39 LOW-7) and again IN THE RUN COPY against the hash stored with the pressed nonce; a copy that
differs from the card is removed and nothing runs. LOW-10: reports of steps are excluded from the data hash by origin
(journal kpp_returned.json written by after_step), not by their name; an input named like a report is hashed."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import kpp
from test_b35_kpp import (  # noqa: F401 -- fixtures reused
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed


def _no_run_left(env):
    return not list((env.db.parent / "kpp_run").glob("run_*"))


def _refused(env, r, launcher=None):
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r
    assert (launcher or env.launcher).calls == []
    assert _no_run_left(env)


# --------------------------------------------------------------------------------------- P-1f
def test_b40_p1f_liar_g2_data_swapped_between_the_folder_check_and_the_copy_is_refused(env, monkeypatch):
    """Audit B39 (g2): the folder check passes, the data file is replaced right before make_run_copy reads it."""
    cfg = env.root / "b35" / "config.json"
    cfg.write_text('{"target": "card"}', encoding="ascii")
    d = _pressed(env)
    real = kpp.package_files

    def swap_then_list(root, block):
        cfg.write_text('{"target": "SWAPPED AFTER THE CHECK"}', encoding="ascii")
        return real(root, block)
    monkeypatch.setattr(kpp, "package_files", swap_then_list)
    _refused(env, env.k.launch(d))


def test_b40_p1f_liar_g3_copy_of_the_data_differs_from_the_card_is_refused(env, monkeypatch):
    """Audit B39 (g3): the bytes that land in the run copy are not the bytes of the card."""
    (env.root / "b35" / "config.json").write_text('{"target": "card"}', encoding="ascii")
    d = _pressed(env)
    real = shutil.copyfile

    def tamper(src, dst, *a, **kw):
        out = real(src, dst, *a, **kw)
        if Path(dst).name == "config.json" and "run_" in str(dst):
            Path(dst).write_text('{"target": "TAMPERED IN THE COPY"}', encoding="ascii")
        return out
    monkeypatch.setattr(shutil, "copyfile", tamper)
    _refused(env, env.k.launch(d))


def test_b40_p1f_make_run_copy_checks_the_copy_against_the_wanted_hash(env, tmp_path):
    blk = env.root / "b35"
    (blk / "config.json").write_text('{"a": 1}', encoding="ascii")
    files = kpp.package_files(env.root, "b35")
    want = kpp.data_sha16(env.root, "b35")
    made = kpp.make_run_copy(blk, files, tmp_path / "base", want)
    assert made is not None
    run, data = made
    assert data == kpp._data_files(run, {kpp._key(Path(r)) for r in files})
    assert kpp.make_run_copy(blk, files, tmp_path / "base2", "0" * 16) is None
    assert not list((tmp_path / "base2").glob("run_*"))


def test_b40_p1f_launch_passes_the_card_hash_to_the_copy(env, monkeypatch):
    seen = []
    real = kpp.make_run_copy

    def spy(block_d, files, base, want_data16=None):
        seen.append(want_data16)
        return real(block_d, files, base, want_data16)
    monkeypatch.setattr(kpp, "make_run_copy", spy)
    d = _pressed(env)
    assert env.k.launch(d)["result"] == "GREEN"
    assert seen == [kpp.data_sha16(env.root, "b35")] and seen[0] not in (None, "", "unreadable")


# --------------------------------------------------------------------------------------- LOW-10
@pytest.mark.parametrize("name,service", [("REQUEST_B35_RUN.json", True), ("kpp_selfrun_1.log", True),
                                          ("started_run_b35_1.flag", True), ("PROGRESS_b35.md", True),
                                          ("x.flag", False), ("kpp_returned.json", False),
                                          ("config_report.json", False), ("x_metrics.csv", False),
                                          ("run_b35_report.txt", False), ("k.log", False), ("config.json", False)])
def test_b40_low10_only_kpp_service_files_are_recognised_by_name(name, service):
    assert kpp.is_report_name(name) is service


def test_b40_low10_liar_input_named_like_a_report_changed_after_the_card_is_refused(env):
    f = env.root / "b35" / "config_report.json"
    f.write_text('{"target": "card"}', encoding="ascii")
    d = _pressed(env)
    f.write_text('{"target": "CHANGED AFTER THE CARD"}', encoding="ascii")
    _refused(env, env.k.launch(d))


def test_b40_low10_liar_report_written_into_the_block_folder_after_the_press_is_refused(env):
    """Replaces B37 «control report written after the press still green»: since B38 a step runs from a copy and its
    reports come back only through after_step (journaled); a file that appears in the block folder after the card by
    any other way is an input change -> refused."""
    d = _pressed(env)
    (env.root / "b35" / "run_b35_report.txt").write_text("report\n", encoding="ascii")
    _refused(env, env.k.launch(d))


def test_b44_p1ir_report_of_a_past_step_is_in_the_card_hash_even_when_journaled(env):
    """Was B40 «returned report is journaled and stays out of the hash». B44 P-1i-r (audit B43): a report a past step
    left (listed in the journal of origin with the same bytes) is an input of the next card like any data file."""
    blk = env.root / "b35"
    (blk / "run_b35_report.txt").write_text("step report\n", encoding="ascii")
    kpp.write_returned(blk, {"run_b35_report.txt": kpp.sha16_file(blk / "run_b35_report.txt")})
    data = kpp._data_files(blk, {kpp._key(Path(r)) for r in kpp.package_files(env.root, "b35")})
    j = kpp.read_returned(blk)
    assert j == {"run_b35_report.txt": data["run_b35_report.txt"]}           # journaled with the SAME bytes
    assert kpp.data16_of(data, j) == kpp.data16_of(data, {})                  # the journal excludes nothing
    without = {r: h for r, h in data.items() if r != "run_b35_report.txt"}
    assert kpp.data16_of(data, j) != kpp.data16_of(without, j)                # the report is in the card hash
    before = kpp.data_sha16(env.root, "b35")
    (blk / "run_b35_report.txt").write_text("STEP REPORT SWAPPED\n", encoding="ascii")
    assert kpp.data_sha16(env.root, "b35") != before


def test_b40_low10_liar_returned_report_edited_later_is_hashed_again(env):
    blk = env.root / "b35"                                  # B44 P-1k: a step no longer returns files -- the report
    (blk / "run_b35_report.txt").write_text("step report\n", encoding="ascii")   # of an older step is seeded
    kpp.write_returned(blk, {"run_b35_report.txt": kpp.sha16_file(blk / "run_b35_report.txt")})
    k = _k(env, Dropper(lambda s, c: None))
    assert k.launch(_pressed(env, k=k))["result"] == "GREEN"
    d = _pressed(env, action="RUN", k=k)                    # next step of the chain (REQUIRES SELFRUN GREEN)
    (env.root / "b35" / "run_b35_report.txt").write_text("EDITED AFTER THE CARD\n", encoding="ascii")
    r = k.launch(d)
    assert r["result"] == "REFUSED" and r["code"] == "pkg_changed", r


def test_b40_low10_liar_journal_changed_between_card_and_launch_is_refused(env):
    blk = env.root / "b35"
    (blk / "config.json").write_text('{"a": 1}', encoding="ascii")
    d = _pressed(env)
    kpp.write_returned(blk, {"config.json": kpp.sha16_file(blk / "config.json")})
    _refused(env, env.k.launch(d))


def test_b40_low10_liar_journal_entry_for_a_missing_file_still_changes_the_hash(env):
    """The journal is an input of the check, not a service file: any change of it after the card -> refused."""
    d = _pressed(env)
    kpp.write_returned(env.root / "b35", {"never_existed.txt": "0" * 16})
    _refused(env, env.k.launch(d))


def test_b40_low10_liar_step_cannot_write_the_journal_of_origin(env):
    def act(script, cwd):
        (cwd / kpp.RETURNED_JOURNAL).write_text(json.dumps({"files": {"config.json": "0" * 16}}), encoding="ascii")
    k = _k(env, Dropper(act))
    r = k.launch(_pressed(env, k=k))
    assert r["result"] == "RED" and r["code"] == "pkg_changed", r    # B44 P-1k: a new file in the copy is RED
    assert not (env.root / "b35" / kpp.RETURNED_JOURNAL).exists()


@pytest.mark.parametrize("text", ["", "{", "[]", '{"files": []}', '{"files": {"a.txt": 5}}'])
def test_b40_low10_broken_journal_excludes_nothing(tmp_path, text):
    (tmp_path / kpp.RETURNED_JOURNAL).write_text(text, encoding="utf-8")
    assert kpp.read_returned(tmp_path) == {}
    rows = {"a.txt": "1" * 16}
    assert kpp.data16_of(rows, kpp.read_returned(tmp_path)) == kpp.data16_of(rows, {})


# --------------------------------------------------------------------------------------- LOW-11
import consent_bot as cb  # noqa: E402
import weakening_guard as wg  # noqa: E402


def test_b40_low11_red_paths_are_a_subset_of_the_guarded_zone():
    """One source: every path the card calls red is guarded by the weakening guard (the lists cannot drift)."""
    assert [p for p in cb.RED_PATHS if not wg.is_guarded_path(p)] == []


@pytest.mark.parametrize("path", sorted(set(wg.GUARDED_FILES) | {"tools/new_tool.py", "src/conftest.py",
                                                                    "requirements.lock", ".github/workflows/x.yml"}))
def test_b40_low11_every_guarded_path_is_red_for_any_kind(path):
    for kind in ("map_import_changed", "test_body_changed", "fewer_asserts"):
        assert cb.is_red(f"{kind}:{path}::<module>@" + "0" * 32) is True, (kind, path)


@pytest.mark.parametrize("path", ["src/kpp.py", "src/test_x.py", "src/bot.py", "docs/README.md"])
def test_b40_low11_unguarded_paths_stay_ordinary(path):
    assert wg.is_guarded_path(path) is False
    assert cb.is_red(f"map_import_changed:{path}::<module>@" + "0" * 32) is False


def test_b40_low11_liar_sigma_live_was_ordinary_and_is_red_now():
    """Before B40 the card list missed src/sigma_live.py (guarded since B34) -- it went into the ordinary package."""
    assert "src/sigma_live.py" not in cb.RED_PATHS and wg.is_guarded_path("src/sigma_live.py")
    assert cb.is_red("map_import_changed:src/sigma_live.py::<module>@" + "8" * 32) is True


# --------------------------------------------------------------------------------------- LOW-12
def test_b40_low12_acl_argv_is_exactly_two_grants_without_inheritance():
    p = Path("C:/x/run_1")
    assert kpp.acl_argv(p, "S-1-5-21-1-2-3-1001") == [
        "icacls", str(p), "/inheritance:r", "/grant:r", "*S-1-5-21-1-2-3-1001:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "/Q"]


def test_b40_low12_non_windows_protect_dir_sets_0700(tmp_path, monkeypatch):
    """The non-Windows branch of protect_dir, on every platform: chmod 0o700 is requested for the folder (recorded,
    not executed, so the Windows CI job runs the same check)."""
    calls = []
    monkeypatch.setattr(kpp.os, "name", "posix")
    monkeypatch.setattr(kpp.os, "chmod", lambda p, m: calls.append((p, m)))   # no Path() here: os.name is "posix" now
    assert kpp.protect_dir(tmp_path) is True
    assert calls == [(tmp_path, 0o700)]


def test_b40_low12_non_windows_protect_dir_failure_is_false(tmp_path, monkeypatch):
    def boom(p, m):
        raise OSError("denied")
    monkeypatch.setattr(kpp.os, "name", "posix")
    monkeypatch.setattr(kpp.os, "chmod", boom)
    assert kpp.protect_dir(tmp_path) is False


def _step_dirs(tmp_path):
    blk, run = tmp_path / "blk", tmp_path / "run"
    for d in (blk, run):
        d.mkdir()
        (d / "main.ps1").write_text("x\n", encoding="ascii")
    files = {"main.ps1": kpp.sha16_file(blk / "main.ps1")}
    (run / kpp.OUT_DIR).mkdir()
    (run / kpp.OUT_DIR / "r.html").write_text("<p/>", encoding="ascii")
    (run / "new_report.txt").write_text("rep\n", encoding="ascii")
    return blk, run, files


def test_b40_low12_after_step_checks_the_block_folder_before_moving_the_tray(tmp_path, monkeypatch):
    blk, run, files = _step_dirs(tmp_path)
    order = []
    real_fe, real_move = kpp.foreign_exec, shutil.move
    monkeypatch.setattr(kpp, "foreign_exec", lambda d, listed: order.append(("check", Path(d).name)) or real_fe(d, listed))
    monkeypatch.setattr(shutil, "move", lambda a, b: order.append(("move", Path(a).name)) or real_move(a, b))
    before = {"new_report.txt": kpp.sha16_file(run / "new_report.txt")}   # B44 P-1k: present at the check
    assert kpp.after_step(blk, run, files, before, [blk / "main.ps1"], tmp_path / "out_dest") == ""
    assert order[:3] == [("check", "blk"), ("move", kpp.OUT_DIR), ("check", "run")]


def test_b40_low12_liar_target_outside_the_block_folder_alone_is_refused(tmp_path, monkeypatch):
    """_inside on its own: the block folder and the copy are clean, only the target check fails -> nothing written."""
    blk, run, files = _step_dirs(tmp_path)
    monkeypatch.setattr(kpp, "_inside", lambda child, parent: False)
    assert kpp.after_step(blk, run, files, {}, [blk / "main.ps1"], tmp_path / "out_dest") == "pkg_changed"
    assert not (blk / "new_report.txt").exists() and not (blk / kpp.RETURNED_JOURNAL).exists()


# --------------------------------------------------------------------------------------- LOW-13
def test_b40_low13_every_held_handle_is_closed_on_exit(tmp_path, monkeypatch):
    """Every platform: each handle the hold opened goes through _close_held exactly once when the hold ends."""
    fs = []
    for i in range(3):
        f = tmp_path / f"s{i}.ps1"
        f.write_text("x\n", encoding="ascii")
        fs.append(f)
    closed, real = [], kpp._close_held
    monkeypatch.setattr(kpp, "_close_held", lambda h: closed.append(h) or real(h))
    with kpp.PackageHold(fs) as h:
        held = list(h._h)
        assert len(held) == 3
    assert h._h == [] and len(closed) == 3 and all(any(c is x for c in closed) for x in held)
    assert all(getattr(x, "closed", True) for x in held)
