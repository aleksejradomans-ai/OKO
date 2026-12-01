"""B34b (one clean cycle after REVIEW_b34_attempt3): liar tests for H-1, M-1, M-3 (the rest lives in the block scripts and
in the watchdog tests). Each liar is a Reviewer-3 repro turned into a red case, each with a control that stays green."""
from __future__ import annotations

import ast
import hashlib
import json
import types
from pathlib import Path

import pytest

import weakening_guard as wg

SRC = Path(__file__).resolve().parent


# ===================================================================== H-1 every config name the pinned pytest reads
def _pytest_config_names() -> list:
    import _pytest.config.findpaths as fp
    tree = ast.parse(Path(fp.__file__).read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == "locate_config":
            for a in ast.walk(n):
                if isinstance(a, ast.Assign) and any(getattr(t, "id", "") == "config_names" for t in a.targets):
                    return [e.value for e in a.value.elts]
    raise AssertionError("locate_config / config_names not found in the installed pytest")


def test_b34b_h1_guarded_set_covers_every_name_the_installed_pytest_reads():
    """Fails when a future pytest pin reads a config name that is not guarded (derived from pytest's own source)."""
    names = _pytest_config_names()
    assert names and set(names) <= set(wg.PYTEST_CONFIG_NAMES), sorted(set(names) - set(wg.PYTEST_CONFIG_NAMES))
    assert set(wg.PYTEST_CONFIG_NAMES) <= set(wg.GUARDED_BASENAMES)


@pytest.mark.parametrize("name", ["pytest.toml", ".pytest.toml", ".pytest.ini", "pytest.ini", "tox.ini", "setup.cfg",
                                  "pyproject.toml", "conftest.py"])
@pytest.mark.parametrize("folder", ["", "src/", "src/deep/x/", "tools/"])
def test_b34b_h1_config_name_in_any_folder_is_guarded(name, folder):
    assert wg.is_guarded_path(folder + name)


@pytest.mark.parametrize("path", ["src/PYTEST.TOML", "src/ConfTest.py", "src/Tox.INI", "src/setup.CFG", ".Pytest.Ini",
                                  "tools/PyProject.toml", "src\\deep\\CONFTEST.PY"])
def test_b34b_fixup_p3_case_variant_of_a_start_file_is_guarded(path):
    """REVIEW_b34b P-3: on NTFS pytest finds src/PYTEST.TOML via Path.is_file -> the name match ignores case."""
    assert wg.is_guarded_path(path)


@pytest.mark.parametrize("path", ["src/pytest_toml.py", "src/conftest_extra.py", "src/tox.ini.bak"])
def test_b34b_fixup_p3_control_other_names_stay_unguarded(path):
    assert not wg.is_guarded_path(path)


def _rev(files: dict) -> tuple:
    blobs = {p: hashlib.sha1(t.encode("utf-8")).hexdigest() for p, t in files.items()}
    return blobs, {blobs[p]: t for p, t in files.items()}


@pytest.mark.parametrize("name", ["src/pytest.toml", "src/.pytest.toml", "src/.pytest.ini", "pytest.toml"])
def test_b34b_h1_liar_new_toml_config_loading_a_plugin_is_red(name):
    """Reviewer 3 f3_toml.sh: a NEW src/pytest.toml with addopts -p zz_flip -> guarded_change of an added file."""
    base = {"docs/control_map.csv": "id,tests,known_gap\n", "src/x.py": "X = 1\n"}
    head = dict(base, **{name: '[pytest]\naddopts = ["-p", "zz_flip"]\n'})
    b, bt = _rev(base)
    h, ht = _rev(head)
    got = wg.compare_guarded(b, h, {**bt, **ht}.__getitem__)
    assert any(k.startswith(f"guarded_change:{name}::<module>@") for k in got), got
    assert not wg.compare_guarded(b, b, bt.__getitem__)                          # control: unchanged tree -> nothing


# ===================================================================== M-1 the setting pass = the FULL canonical body
import sigma_live  # noqa: E402
from test_b34_tv_single_object import _client, book, live_tv  # noqa: E402,F401 (fixtures)

SHAPE = {"item": {"Controllable": True, "Available": True, "string_id": "org.droidtv.picture.brightness"}, "data": {"min": 0, "max": 10}}


@pytest.fixture
def pinned(monkeypatch):
    import sigma_gate
    monkeypatch.setitem(sigma_gate.SETTING_SHAPES, 710, SHAPE)
    return sigma_gate


def _canon(node=710, val=5):
    return {"values": [{"value": {"Nodeid": node, "Controllable": True, "Available": True,
                                  "string_id": "org.droidtv.picture.brightness", "data": {"min": 0, "max": 10, "value": val}}}]}


def _mut(f):
    p = _canon()
    f(p["values"][0]["value"])
    return p


BAD = {
    "data_extra_key": _mut(lambda v: v["data"].update(zz=1)),
    "data_key_missing": _mut(lambda v: v["data"].pop("max")),
    "string_id_other": _mut(lambda v: v.update(string_id="org.droidtv.zz")),
    "context_added": _mut(lambda v: v.update(context="y")),
    "type_added": _mut(lambda v: v.update(type="z")),
    "controllable_int": _mut(lambda v: v.update(Controllable=1)),
    "max_bool": _mut(lambda v: v["data"].update(max=True)),
    "nodeid_string": _mut(lambda v: v.update(Nodeid="710")),
    "two_nodes": {"values": _canon()["values"] * 2},
    "top_extra": dict(_canon(), more=1),
    "value_float": _mut(lambda v: v["data"].update(value=5.0)),
}


@pytest.mark.parametrize("form", sorted(BAD))
def test_b34b_m1_liar_setting_body_differs_from_the_canonical_one_is_refused(live_tv, book, pinned, form):
    tv = _client()
    with sigma_live.carry(book.mint((("setting", 710, 5),))):
        with pytest.raises(sigma_live.BypassRefused):
            tv._request("POST", "menuitems/settings/update", BAD[form])
    assert live_tv.calls == []


def test_b34b_m1_control_canonical_body_passes(live_tv, book, pinned):
    with sigma_live.carry(book.mint((("setting", 710, 5),))):
        with pytest.raises(AssertionError):                      # the wire stand-in records, then raises: bytes went
            _client()._request("POST", "menuitems/settings/update", _canon())
    assert len(live_tv.calls) == 1


@pytest.mark.parametrize("body", [{"values": [{"value": {"Nodeid": 710, "data": {"value": 9}}}]}, {"nodes": []},
                                  {"nodes": [{"nodeid": 711}]}, {"nodes": [{"nodeid": 710}, {"nodeid": 711}]},
                                  {"nodes": [{"nodeid": 710, "zz": 1}]}])
def test_b34b_m1_liar_settings_current_is_not_a_read(live_tv, book, pinned, body):
    """Reviewer 3: POST menuitems/settings/current with any body counted as a read. Now it needs a read pass for exactly
    one node and the exact body; the update-shaped body or another node is refused even with the pass."""
    for ticket in (None, book.mint((("settings_read", 710),))):
        with sigma_live.carry(ticket):
            with pytest.raises(sigma_live.BypassRefused):
                _client()._request("POST", "menuitems/settings/current", body)
    assert live_tv.calls == []


def test_b34b_m1_control_settings_read_pass_reads_exactly_its_node(live_tv, book):
    with sigma_live.carry(book.mint((("settings_read", 710),))):
        with pytest.raises(AssertionError):
            _client()._request("POST", "menuitems/settings/current", {"nodes": [{"nodeid": 710}]})
    assert len(live_tv.calls) == 1


def test_b34b_m1_unpinned_node_gets_no_write_spec_at_all():
    import sigma_gate
    assert 710 not in sigma_gate.SETTING_SHAPES
    assert sigma_gate.write_specs("setting_710", None, 5) == ()
    assert sigma_gate.setting_payload(710, 5) is None


# ===================================================================== M-3 D3 cheap part (state <-> latch <-> journal)
def _g3(d):
    import sigma_gate as G
    return G.Gate(d / "sigma_state.json", G.DEFAULT_PARAMS, [d / "j.jsonl.1", d / "j.jsonl"])


def _latched(tmp_path):
    g = _g3(tmp_path)
    g.next_seq()
    g._latch_append(True)
    g._latch_append(False)
    g.save()
    (tmp_path / "j.jsonl").write_text(json.dumps({"seq": 5}) + "\n", encoding="utf-8", newline="")
    return tmp_path


def _trunc(d, n=1):
    import sigma_gate as G
    p = d / G.LATCH_NAME
    ls = p.read_text(encoding="utf-8").splitlines()
    p.write_text("".join(x + "\n" for x in ls[:n]), encoding="utf-8", newline="")


def _append_forged(d):
    import sigma_gate as G
    p = d / G.LATCH_NAME
    ls = p.read_text(encoding="utf-8").splitlines()
    last = json.loads(ls[-1])
    e = {"n": last["n"] + 1, "ts": last["ts"] + 1, "alarm": 0, "prev": last["h"]}
    e["h"] = G._latch_hash(e)
    p.write_text("".join(x + "\n" for x in ls) + json.dumps(e) + "\n", encoding="utf-8", newline="")


@pytest.mark.parametrize("damage,why", [
    ("trunc_genesis_del_state", "SIGMA_STATE_MISSING"),
    ("trunc_genesis_state_kept", "SIGMA_LATCH_TRUNCATED"),
    ("forged_append_state_kept", "SIGMA_LATCH_TRUNCATED"),
    ("forged_append_del_state", "SIGMA_STATE_MISSING"),
    ("del_state_only", "SIGMA_STATE_MISSING"),
])
def test_b34b_m3_liar_truncated_or_appended_latch_or_missing_state_is_halt(tmp_path, damage, why):
    d = _latched(tmp_path)
    if "trunc" in damage:
        _trunc(d)
    if "forged" in damage:
        _append_forged(d)
    if "del_state" in damage:
        (d / "sigma_state.json").unlink()
    for _ in range(2):                                    # restart twice: never a clean start
        v = _g3(d).before("amb_brighter", "verified", 1, None)
        assert v.outcome == "HALT" and v.why == why, (v.why, damage)


def test_b34b_m3_control_untouched_restart_has_no_state_error(tmp_path):
    d = _latched(tmp_path)
    assert _g3(d).state_error is None and _g3(d).state_error is None
