"""B43 S6 -- small findings of the audit B42, each closed as a class with its liar.

NOTE-17a: tools/sigma_latch_genesis.py still read OKO_SIGMA_PARAMS_PATH directly -- at live an environment value moved
the params file the latch fingerprint names out from under the guard. Class (B42 NOTE-17): every reader of the Sigma
thresholds goes through sigma_gate.params_path_now. Liar n17a.
W05 (surviving mutant): the TV session without an address source refuses (fail-closed) -- the branch had no liar.
NW1 (surviving mutant): notify_wait ends within one STEP_S of the stop file appearing between two messages -- not at
the next message time. Liar nw1."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

import sigma_gate as G

ROOT = Path(__file__).resolve().parent.parent


def _tool(name: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / "tools" / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_b43_note17a_liar_genesis_at_live_ignores_the_params_override(monkeypatch, tmp_path):
    gen = _tool("sigma_latch_genesis.py", "sigma_latch_genesis_b43")
    monkeypatch.setenv(G.PARAMS_ENV, str(tmp_path / "elsewhere.json"))
    monkeypatch.setenv(G.LIVE_ENV, "1")
    _s, pp, _j = gen.paths(journal=str(tmp_path / "sigma_shadow.jsonl"))
    assert Path(pp).resolve() == Path(G.DEFAULT_PARAMS).resolve()


def test_b43_note17a_genesis_in_shadow_follows_the_override(monkeypatch, tmp_path):
    gen = _tool("sigma_latch_genesis.py", "sigma_latch_genesis_b43s")
    monkeypatch.setenv(G.PARAMS_ENV, str(tmp_path / "elsewhere.json"))
    monkeypatch.delenv(G.LIVE_ENV, raising=False)
    _s, pp, _j = gen.paths(journal=str(tmp_path / "sigma_shadow.jsonl"))
    assert Path(pp) == tmp_path / "elsewhere.json"


def test_b43_note17a_explicit_params_argument_still_wins(tmp_path):
    gen = _tool("sigma_latch_genesis.py", "sigma_latch_genesis_b43a")
    _s, pp, _j = gen.paths(journal=str(tmp_path / "j.jsonl"), params=str(tmp_path / "p.json"))
    assert Path(pp) == tmp_path / "p.json"


def test_b43_w05_liar_tv_session_without_an_address_source_refuses():
    import tv_control

    class Raw:
        def request(self, *a, **k):
            raise AssertionError("bytes went out")
    s = tv_control._GatedSession(Raw(), ("u", "p"), None)
    with pytest.raises(tv_control.WireRefused):
        s.request("POST", "https://192.0.2.1:1926/6/input/key", json={"key": "Mute"})


def test_b43_nw1_liar_stop_file_between_messages_ends_the_wait_at_once(tmp_path):
    nw = _tool("notify_wait.py", "oko_notify_wait_tool_nw1")
    stop = tmp_path / "stop.flag"
    t = {"now": 0.0}
    sent = []

    def sleep(s):
        t["now"] += s
        if t["now"] >= 10 and not stop.exists():
            stop.write_text("x", encoding="utf-8")         # the prompt was answered 10 s after the first message
    rc = nw.run("ASK", "UAC", stop, tmp_path / ".env", 60.0, 5, send=lambda s, b: (sent.append(b), (0, "ok"))[1],
                sleep=sleep, clock=lambda: t["now"])
    assert rc == 0 and len(sent) == 1
    assert t["now"] <= 10 + nw.STEP_S                     # not at the next message time (60 s)
