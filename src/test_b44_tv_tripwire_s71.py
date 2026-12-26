"""B44 S7-1 (audit B43, LOW). Two halves.

1. «A failed check = closed» had no liar: mutant R03 (`cli_closed`: an exception -> "" = open) survived 156 tests.
   Invariant: when the check itself fails, cli_closed() names the failure (non-empty), main() of tv_probe and
   tv_snapshot returns 3 and NOT ONE request is built or sent; the DIAL write of ProbeSession is refused the same way.
2. The tripwire of B43 (`raw_tv_calls`) saw a call only through the module NAME `requests`; the audit wrote seven
   senders it did not see (`import requests as rq`, `from requests import Session`, `requests.sessions.Session()`,
   port / version taken from tv_control constants, urllib.request, http.client, httpx).
   Invariant: a module that names the TV API -- a "/6/" or 1926 literal, OR any import of tv_control / its
   DEFAULT_PORT / API_VERSION -- may not CALL any HTTP client, whatever name it is bound to: requests (module, alias,
   submodule, from-import), urllib.request, http.client, httpx, urllib3, aiohttp, a raw socket (B46). Resolution is by imports, not by spelling.
Honest limit: still an AST tripwire (signalling); getattr / importlib by a string are not resolved. The lock is the
separate Sigma process (K-3b, its own block).
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

import tv_control as gate
from test_b43_tv_side_senders import ALLOWED

ROOT = Path(__file__).resolve().parent.parent
# module -> the callables of it (any submodule) that open a connection or send; helpers (HTTPDigestAuth,
# disable_warnings, quote) are not senders
_VERBS = {"get", "post", "put", "patch", "delete", "request", "head", "options"}
HTTP = {"requests": _VERBS | {"Session", "session"},
        "httpx": _VERBS | {"Client", "AsyncClient", "stream"},
        "urllib3": {"request", "PoolManager", "ProxyManager", "HTTPConnectionPool", "HTTPSConnectionPool",
                    "connection_from_url"},
        "http.client": {"HTTPConnection", "HTTPSConnection"},
        "aiohttp": _VERBS | {"ClientSession", "TCPConnector"},                   # B46 (B44b-2)
        "socket": {"socket", "create_connection"},
        "urllib.request": {"urlopen", "Request", "build_opener", "OpenerDirector", "urlretrieve"}}
# B46: raw sockets of modules that name the TV API, read one by one (a socket only; an HTTP client in the same function is
# still a finding): the shell channel has its own DEFAULT_PORT and talks to the bot; the wake probe asks sigma_live first
# (send), picks an interface without a packet (local_base), opens and closes the port without a byte (port_open).
SOCKET_OK = {("src/shell_client.py", "ask"), ("tools/tv_wol_probe.py", "send"), ("tools/tv_wol_probe.py", "local_base"),
             ("tools/tv_wol_probe.py", "port_open")}
TV_MODULES = ("tv_control",)
TV_NAMES = {"DEFAULT_PORT", "API_VERSION"}


def _http_root(dotted: str):
    for m in HTTP:
        if dotted == m or dotted.startswith(m + "."):
            return m
    return None


class _Bindings:
    """name -> ("mod", http module) for an imported module / alias, or ("fn", http module) for an imported callable."""

    def __init__(self, tree):
        self.b, self.tv = {}, False
        for x in ast.walk(tree):
            if isinstance(x, ast.Import):
                for a in x.names:
                    if a.name.split(".")[0] in TV_MODULES:
                        self.tv = True
                    root = _http_root(a.name)
                    if root:
                        # `import urllib.request` binds "urllib"; `import urllib.request as u` binds u -> the submodule
                        self.b[a.asname or a.name.split(".")[0]] = ("mod", root if a.asname else a.name.split(".")[0])
            elif isinstance(x, ast.ImportFrom) and x.module:
                if x.module.split(".")[0] in TV_MODULES:
                    self.tv = True
                for a in x.names:
                    full = f"{x.module}.{a.name}"
                    if _http_root(full) and full in HTTP:                    # from urllib import request
                        self.b[a.asname or a.name] = ("mod", full)
                    elif _http_root(x.module):
                        self.b[a.asname or a.name] = ("fn", _http_root(x.module), a.name)

    def dotted(self, f) -> str | None:
        parts = []
        while isinstance(f, ast.Attribute):
            parts.append(f.attr)
            f = f.value
        if not isinstance(f, ast.Name) or f.id not in self.b:
            return None
        kind = self.b[f.id]
        base = kind[1] if kind[0] == "mod" else f"{kind[1]}.{kind[2]}"
        return ".".join([base] + list(reversed(parts)))

    def sends(self, call) -> bool:
        d = self.dotted(call.func)
        if d is None:
            return False
        root = _http_root(d)
        if root is None:
            return False
        return d.split(".")[-1] in HTTP[root]


def names_tv_api(tree, bnd: _Bindings) -> bool:
    if bnd.tv:
        return True
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and (n.value == 1926 or (isinstance(n.value, str)
                                                                 and ("/6/" in n.value or "1926" in n.value))):
            return True
        if isinstance(n, ast.Name) and n.id in TV_NAMES:
            return True
    return False


def tv_http_calls(tree, only=None) -> list:
    """[(function, line)] of the sending calls; only: a set of client modules (default: all)."""
    bnd = _Bindings(tree)
    if not names_tv_api(tree, bnd):
        return []
    parents = {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}

    def fn(n):
        while n in parents:
            n = parents[n]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return n.name
        return None
    return [(fn(n), n.lineno) for n in ast.walk(tree) if isinstance(n, ast.Call) and bnd.sends(n)
            and (only is None or _http_root(bnd.dotted(n.func)) in only)]


def side_senders(root: Path) -> list:
    bad = []
    for sub in ("src", "tools"):
        for p in sorted((root / sub).rglob("*.py")):
            if p.name.startswith("test_") or p.name == "conftest.py":
                continue
            rel = p.relative_to(root).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8-sig"))
            raw = set(tv_http_calls(tree, {"socket"})) if any(r == rel for r, _f in SOCKET_OK) else set()
            for f, line in tv_http_calls(tree):
                if (f, line) in raw and (rel, f) in SOCKET_OK:
                    continue
                if (rel, None) not in ALLOWED and (rel, f) not in ALLOWED:
                    bad.append((rel, f, line))
    return bad


# ------------------------------------------------------------------ the tree
def test_b44_s71_no_http_client_call_in_a_module_that_names_the_tv_api():
    bad = side_senders(ROOT)
    assert bad == [], "\n".join(map(str, bad))


def test_b46_the_socket_exceptions_are_exact():
    """Every exception is in use; an HTTP client in an excepted function stays a finding."""
    seen = {(rel, f) for rel in {r for r, _f in SOCKET_OK}
            for f, _l in tv_http_calls(ast.parse((ROOT / rel).read_text(encoding="utf-8-sig")), {"socket"})}
    assert seen == SOCKET_OK
    t = ast.parse("import requests, socket\nP = 1926\ndef send():\n    socket.socket()\n    requests.post('x')\n")
    assert len(tv_http_calls(t)) == 2 and tv_http_calls(t, {"socket"}) == [("send", 4)]


def test_b46_side_senders_an_http_client_in_an_excepted_function_is_found(tmp_path):
    p = tmp_path / "tools" / "tv_wol_probe.py"
    p.parent.mkdir()
    p.write_text("import requests, socket\nP = 1926\ndef send():\n    socket.socket()\n    requests.post('x')\n", encoding="utf-8")
    assert side_senders(tmp_path) == [("tools/tv_wol_probe.py", "send", 5)]


# ------------------------------------------------------------------ the seven senders of the audit + forms
SEVEN = [
    "import requests as rq\nU='https://x:1926/6/input/key'\nrq.post(U, json={})\n",
    "from requests import Session\nu='https://x:1926/6/x'\nSession().post(u)\n",
    "import requests\nu='https://x:1926/6/x'\nrequests.sessions.Session().post(u)\n",
    "import requests\nfrom tv_control import DEFAULT_PORT, API_VERSION\nrequests.post(f'https://h:{DEFAULT_PORT}/{API_VERSION}/k')\n",
    "import urllib.request\nurllib.request.urlopen('https://x:1926/6/input/key')\n",
    "import http.client\nc = http.client.HTTPSConnection('x', 1926)\n",
    "import httpx\nhttpx.post('https://x:1926/6/input/key')\n",
]
MORE = [
    "from urllib import request as ur\nur.urlopen('https://x:1926/6/k')\n",
    "from urllib.request import urlopen as go\ngo('https://x:1926/6/k')\n",
    "import tv_control as g\nimport httpx as h\nh.Client().post(g.url)\n",
    "import urllib3\nurllib3.PoolManager().request('POST', 'https://x:1926/6/k')\n",
    "from http.client import HTTPSConnection as C\nC('x', 1926)\n",
    "from requests.api import post\npost('https://x:1926/6/k')\n",
]


@pytest.mark.parametrize("code", SEVEN + MORE)
def test_b44_s71_liar_every_bound_http_client_is_seen(code):
    assert len(tv_http_calls(ast.parse(code))) >= 1, code


@pytest.mark.parametrize("code", SEVEN)
def test_b44_s71_liar_the_b43_tripwire_did_not_see_them(code):
    from test_b43_tv_side_senders import raw_tv_calls
    assert raw_tv_calls(ast.parse(code)) == []                  # the gap this file closes


@pytest.mark.parametrize("code", [
    "import requests\nrequests.get('https://example.org/x')\n",                       # not the TV API
    "import urllib.request\nurllib.request.quote('a b')\nu='https://x:1926/6/k'\n",  # a helper, not a sender
    "import tv_control\ntv_control.probe_session('h', 1926, {})\n",                   # the gate itself
    "import urllib3\nurllib3.disable_warnings()\nu='https://x:1926/6/k'\n",             # helpers are not senders
    "from requests.auth import HTTPDigestAuth\nHTTPDigestAuth('u', 'p')\nu='https://x:1926/6/k'\n",
])
def test_b44_s71_counterweight_not_a_raw_tv_sender(code):
    assert tv_http_calls(ast.parse(code)) == []


# ------------------------------------------------------------------ R03: a failed check is closed, nothing sent
@pytest.fixture
def check_breaks(monkeypatch):
    """The check itself fails (the KILL switch location cannot be resolved); every way to build or send a request is
    recorded. No lock module is patched (B34 tripwire): the failure comes from net_gateway, the record from requests."""
    import net_gateway
    import requests

    def boom(*a, **k):
        raise OSError("data dir unreadable")
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)
    monkeypatch.setattr(net_gateway, "default_data_dir", boom)
    sent = []

    class Rec:
        def __init__(self, *a, **k):
            sent.append(("Session", a))

        def __getattr__(self, name):
            def call(*a, **k):
                sent.append((name, a))
            return call
    monkeypatch.setattr(requests, "Session", Rec)
    for verb in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, verb, lambda *a, _v=verb, **k: sent.append((_v, a)))
    return sent


def test_b44_s71_liar_r03_failed_check_is_closed_and_named(check_breaks):
    why = gate.cli_closed()
    assert why and "проверка не удалась" in why and "OSError" in why, why


@pytest.mark.parametrize("mod_name,argv", [
    ("tv_probe", ["tv_probe", "--key", "Standby"]),
    ("tv_probe", ["tv_probe", "--launch", "YouTube"]),
    ("tv_snapshot", ["tv_snapshot", "--volume-swing"]),
])
def test_b44_s71_liar_r03_cli_main_returns_3_and_sends_nothing(check_breaks, monkeypatch, capsys, mod_name, argv):
    import tv_probe
    import tv_snapshot
    mod = {"tv_probe": tv_probe, "tv_snapshot": tv_snapshot}[mod_name]
    monkeypatch.setattr(sys, "argv", argv)
    assert mod.main() == 3
    assert "проверка не удалась" in capsys.readouterr().out
    assert check_breaks == []                                    # not one session, not one request


def test_b44_s71_liar_r03_dial_write_refused_when_the_check_fails(check_breaks):
    plain = []

    class Plain:
        def post(self, *a, **k):
            plain.append(a)
    s = gate.ProbeSession(gated=None, plain=Plain())
    with pytest.raises(PermissionError, match="проверка не удалась"):
        s.post("http://192.0.2.5:8008/apps/YouTube", data="x")
    assert plain == []
