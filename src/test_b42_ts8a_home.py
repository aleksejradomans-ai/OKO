"""B42 TS-8a (audit B41, MEDIUM): net_context.check_tv in ANY network found a device by the TV's MAC with the port
open, saved its address to tv_host.json and marked the network home -- a foreign network with a look-alike device
became "home" and the TV address pointed at it; TS-8 (search only at home) was bypassed through that list.

Class (rule 25): a trusted list (home networks, device addresses) is never filled by automatics from what a network
shows (a network can be forged). Invariant: a network becomes home only by the Operator's explicit action
(`net_context mark-home`); tv_host.json is written only when the network was ALREADY home before the observation.
Liars: t1 foreign network + look-alike TV -> home list and cache unchanged, no search; t2 the whole poll path
(poll_once with a changed network) in a foreign network -> nothing marked home; t3 AST: every writer of the home list
and of the TV address cache sits in an allowed place behind a home check."""
from __future__ import annotations

import ast
import json
import types
from pathlib import Path

import net_context as nc

SRC = Path(__file__).resolve().parent


class LookAlikeTV:
    DEFAULT_PORT = 1926

    def __init__(self):
        self.searched = 0
        self.saved = []

    def poke_subnets(self):
        pass

    def find_host(self, mac, poke=None):
        self.searched += 1
        return "198.51.100.66"                      # a device of the foreign network answers with the TV's MAC

    def port_open(self, host, port, timeout=2.0):
        return True

    def load_host_cache(self):
        return {"host": "192.0.2.10"}

    def save_host_cache(self, mac, host):
        self.saved.append((mac, host))


def _fp(gw="203.0.113.1", mac="aabbccddeeff"):
    return {"gw": gw, "ip": "203.0.113.50", "key": f"{gw}/{mac}"}


def test_b42_ts8a_liar_t1_foreign_network_lookalike_tv_changes_nothing(monkeypatch):
    t = LookAlikeTV()
    monkeypatch.setattr(nc, "_tv", lambda: t)
    monkeypatch.setenv("TV_MAC", "00-00-5E-00-53-2C")
    st = {"home": ["192.0.2.1/001122334455"]}
    out = nc.check_tv(_fp(), st)
    assert out == ["📺 ТВ: вне дома — недоступен, это нормально."]
    assert st == {"home": ["192.0.2.1/001122334455"]} and t.saved == [] and t.searched == 0


def test_b42_ts8a_home_network_still_follows_a_moved_tv(monkeypatch):
    t = LookAlikeTV()
    monkeypatch.setattr(nc, "_tv", lambda: t)
    monkeypatch.setenv("TV_MAC", "00-00-5E-00-53-2C")
    st = {"home": [_fp()["key"]]}
    out = nc.check_tv(_fp(), st)
    assert out == ["📺 ТВ: на связи, 198.51.100.66 (был 192.0.2.10)"]
    assert t.saved == [("00-00-5E-00-53-2C", "198.51.100.66")] and st == {"home": [_fp()["key"]]}


def test_b42_ts8a_liar_t2_full_poll_in_a_foreign_network_marks_nothing_home(monkeypatch, tmp_path):
    t = LookAlikeTV()
    monkeypatch.setattr(nc, "_tv", lambda: t)
    monkeypatch.setenv("TV_MAC", "00-00-5E-00-53-2C")
    path = tmp_path / "net_context.json"
    path.write_text(json.dumps({"home": ["192.0.2.1/001122334455"], "current": "192.0.2.1/001122334455",
                                "current_gw": "192.0.2.1"}), encoding="utf-8")
    checks = (("ТВ", nc.check_tv),)
    for _ in range(4):                               # enough polls for any "confirmed change" rule
        nc.poll_once(fp_fn=_fp, checks=checks, path=path)
    st = json.loads(path.read_text(encoding="utf-8"))
    assert st.get("home") == ["192.0.2.1/001122334455"]
    assert t.saved == []


ALLOWED = {
    "mark_home": {("net_context.py", "main")},                       # the Operator's CLI command mark-home
    "save_host_cache": {("net_context.py", "check_tv"), ("tv_control.py", "_rediscover")},
}


def _calls(name: str) -> set:
    found = set()
    for f in sorted(SRC.glob("*.py")):
        if f.name.startswith("test_") or f.name == "conftest.py":
            continue
        tree = ast.parse(f.read_text(encoding="utf-8-sig"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for n in ast.walk(fn):
                if isinstance(n, ast.Call):
                    tgt = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", None)
                    if tgt == name:
                        found.add((f.name, fn.name))
    return found


def test_b42_ts8a_liar_t3_writers_of_home_and_tv_address_are_only_the_allowed_places():
    for name, allowed in ALLOWED.items():
        assert _calls(name) == allowed, name


def test_b42_ts8a_allowed_writers_sit_behind_a_home_check():
    """check_tv returns before any search when the network is not home; _rediscover asks _home() before the search."""
    src = (SRC / "net_context.py").read_text(encoding="utf-8")
    fn = src[src.index("def check_tv("):src.index("def check_smartthings(")]
    assert fn.index("if not is_home(state, fp[\"key\"]):") < fn.index("find_host(") < fn.index("save_host_cache(")
    assert "mark_home(" not in fn
    tvc = (SRC / "tv_control.py").read_text(encoding="utf-8")
    rd = tvc[tvc.index("    def _rediscover(self)"):]
    rd = rd[:rd.index("\n    def ", 10)]
    assert rd.index("if not self._home():") < rd.index("self._finder(") < rd.index("save_host_cache(")


def test_b42_ts8a_t3_liar_detector_sees_a_new_writer():
    """The AST collector itself: a module that calls mark_home from a check function is found."""
    tree = ast.parse("def check_x(fp, s):\n    nc.mark_home(s, fp['key'])\n")
    hits = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
            for n in ast.walk(fn) if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "mark_home"}
    assert hits == {"check_x"}
