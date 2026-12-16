"""B43 S7 (Operator Q-R1 = 1; RECON B43 R-1): tv_probe.py and tv_snapshot.py pressed TV keys (Standby included), set the
ambilight, the screen and the volume over a raw requests.Session with the pair in hand -- past TVClient, past the KILL
switch and past the wire check of the gated session. No tripwire saw them: they did not reach into the wrapper, they
simply did not use it.

Class (rule 25): any request to the TV API goes through the gated session of a TVClient (Sigma check_write before any
bytes, URL pinned to this TV, json= only); a CLI that writes to the TV first asks closed() (live Sigma or KILL).
Invariant as a tripwire: a module that names the TV API (/6/ or port 1926) may not call requests.Session / requests.get /
post / put / patch / delete / request, except tv_control.py, the plain-http branch of tv_control.ProbeSession and the pairing handshake of tv_pair (no pair
exists yet; the PIN on the TV screen is the human gate).
Honest limit: AST tripwire = signalling (spellings), the lock is a separate process (block of the Sigma process)."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import tv_control as gate
import tv_probe

ROOT = Path(__file__).resolve().parent.parent
RAW = {"Session", "get", "post", "put", "patch", "delete", "request", "head"}
# tv_pair: the pairing handshake itself (pair/request, pair/grant) has no pair yet -- there is no TVClient to go
# through; the human gate is the PIN shown on the TV screen. Named here, so a new raw sender anywhere else is red.
ALLOWED = {("src/tv_control.py", None),
           ("src/tv_pair.py", "request_pair"), ("src/tv_pair.py", "grant_pair")}


def _names_tv_api(tree) -> bool:
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and ("/6/" in n.value or "1926" in n.value):
            return True
        if isinstance(n, ast.Constant) and n.value == 1926:
            return True
    return False


def raw_tv_calls(tree) -> list:
    """[(function name or None, line)] of raw requests calls in a module that names the TV API."""
    if not _names_tv_api(tree):
        return []
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}

    def fn(n):
        while n in parents:
            n = parents[n]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return n.name
        return None
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in RAW \
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "requests":
            out.append((fn(n), n.lineno))
    return out


def side_senders(root: Path) -> list:
    bad = []
    for sub in ("src", "tools"):
        for p in sorted((root / sub).rglob("*.py")):
            if p.name.startswith("test_") or p.name == "conftest.py":
                continue
            rel = p.relative_to(root).as_posix()
            for f, line in raw_tv_calls(ast.parse(p.read_text(encoding="utf-8-sig"))):
                if (rel, None) in ALLOWED or (rel, f) in ALLOWED:
                    continue
                bad.append((rel, f, line))
    return bad


def test_b43_s7_no_raw_session_to_the_tv_api_outside_the_gate():
    assert side_senders(ROOT) == []


@pytest.mark.parametrize("code,n", [
    ("import requests\nU='https://x:1926/6/input/key'\nrequests.post(U, json={})\n", 1),
    ("import requests\ns = requests.Session()\nu=f'https://{h}:{p}/6/screenstate'\n", 1),
    ("import requests\nPORT = 1926\nrequests.request('POST', u)\n", 1),
    ("import requests\nrequests.get('https://example.org/x')\n", 0),          # not the TV API
])
def test_b43_s7_liar_tripwire_sees_a_raw_tv_sender(code, n):
    assert len(raw_tv_calls(ast.parse(code))) == n


# ------------------------------------------------------------------ the probe session goes through the gate
class GatedRec:
    def __init__(self):
        self.calls = []

    def request(self, method, url, json=None, **kw):
        self.calls.append((method, url, json, kw))
        return "resp"


class Plain:
    def __init__(self):
        self.calls = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        return "plain"

    def post(self, url, **kw):
        self.calls.append(("POST", url))
        return "plain"


def test_b43_s7_https_requests_go_to_the_gated_session_without_the_callers_auth():
    g, plain = GatedRec(), Plain()
    s = gate.ProbeSession(g, plain)
    s.post("https://192.0.2.5:1926/6/input/key", json={"key": "Standby"}, auth=("x", "y"), timeout=5, verify=False)
    s.get("https://192.0.2.5:1926/6/system", auth=("x", "y"), timeout=5, verify=False)
    assert [c[:3] for c in g.calls] == [("POST", "https://192.0.2.5:1926/6/input/key", {"key": "Standby"}),
                                        ("GET", "https://192.0.2.5:1926/6/system", None)]
    assert all("auth" not in c[3] for c in g.calls) and plain.calls == []


def test_b43_s7_liar_body_other_than_json_to_the_tv_api_is_refused():
    g = GatedRec()
    with pytest.raises(gate.WireRefused):
        gate.ProbeSession(g, Plain()).post("https://192.0.2.5:1926/6/input/key", data="key=Standby")
    assert g.calls == []


def test_b43_s7_liar_dial_launch_while_closed_sends_nothing():
    plain = Plain()
    s = gate.ProbeSession(GatedRec(), plain, closed=lambda: "рубильник KILL")
    with pytest.raises(PermissionError):
        s.post("http://192.0.2.5:8008/apps/YouTube", data="")
    assert plain.calls == []


def test_b43_s7_dial_launch_when_open_goes_out():
    plain = Plain()
    gate.ProbeSession(GatedRec(), plain, closed=lambda: "").post("http://192.0.2.5:8008/apps/YouTube", data="")
    assert plain.calls == [("POST", "http://192.0.2.5:8008/apps/YouTube")]


def test_b43_s7_real_probe_session_refuses_another_host_before_any_bytes():
    s = gate.probe_session("192.0.2.5", 1926, {"username": "u", "password": "p"})
    with pytest.raises(gate.WireRefused):
        s.post("https://198.51.100.9:1926/6/input/key", json={"key": "Standby"})


def test_b43_s7_closed_kill_file_and_live_flag(monkeypatch, tmp_path):
    env = tmp_path / ".env"
    env.write_text("X=1\n", encoding="utf-8")
    kill = tmp_path / "KILL"
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)
    assert gate.cli_closed(env, kill) == ""
    kill.write_text("", encoding="utf-8")
    assert gate.cli_closed(env, kill) == "рубильник KILL"
    kill.unlink()
    env.write_text("OKO_SIGMA_LIVE=1\n", encoding="utf-8")
    assert gate.cli_closed(env, kill) == "боевой Σ"


@pytest.fixture
def kill_switch(monkeypatch):
    import config
    import net_gateway
    k = Path(net_gateway.default_data_dir()) / "net" / "KILL"
    k.parent.mkdir(parents=True, exist_ok=True)
    k.write_text("", encoding="utf-8")
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)
    assert Path(config.BASE_DIR) in k.parents
    yield k
    k.unlink()


def _cli_closed(monkeypatch, mod, argv, capsys):
    import sys
    monkeypatch.setattr(sys, "argv", argv)
    assert mod.main() == 3
    assert "закрыта" in capsys.readouterr().out


def test_b43_s7_liar_tv_probe_with_kill_writes_nothing(monkeypatch, capsys, kill_switch):
    _cli_closed(monkeypatch, tv_probe, ["tv_probe", "--key", "Standby"], capsys)


def test_b43_s7_liar_tv_snapshot_with_kill_writes_nothing(monkeypatch, capsys, kill_switch):
    import tv_snapshot
    _cli_closed(monkeypatch, tv_snapshot, ["tv_snapshot", "--volume-swing"], capsys)
