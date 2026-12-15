"""B42 K-3a (audit B41, LOW): the TV session gate compared the json argument, not the bytes on the wire -- data= /
files= / params= went past it, and the host of the URL was never checked; bypass forms of the client (__get__,
__closure__, object.__getattribute__ on a foreign object) were invisible to the AST tripwire (probe: four times []).

Class (rule 25): what is checked is what goes on the wire. Invariants: (1) only json= carries a body; every keyword
besides timeout / verify / auth (auth is replaced by the pair) -> WireRefused before any bytes; (2) the URL names
exactly the client's TV (https, current host and port, /<API_VERSION>/ path, no userinfo); (3) introspection forms that
reach around a wrapper do not appear in src/ or tools/ outside the wrappers themselves.
Liars k1..k4 = the four probe forms of the audit (as code) + the wire variants."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import tv_control

ROOT = Path(__file__).resolve().parent.parent


class Wire:
    def __init__(self):
        self.sent = []

    def request(self, method, url, **kw):
        self.sent.append((method, url, kw))

        class R:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {}
        return R()


@pytest.fixture
def tv(monkeypatch):
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)   # shadow mode: check_write lets writes through; the wire
    w = Wire()                                            # checks of K-3a run before it in any mode
    c = tv_control.TVClient("192.0.2.5", "u", "p", session=w)
    return c, w


@pytest.mark.parametrize("kw", [{"data": b'{"key":"Standby"}'}, {"files": {"f": b"x"}}, {"params": {"a": "1"}},
                                {"headers": {"Content-Type": "application/json"}}, {"stream": True},
                                {"cert": "x.pem"}, {"proxies": {"https": "http://198.51.100.9:8080"}}])
def test_b42_k3a_liar_k1_second_body_or_channel_is_refused_before_any_bytes(tv, kw):
    c, w = tv
    with pytest.raises(tv_control.WireRefused):
        c._session.request("POST", c.url("input/key"), json=None, **kw)
    assert w.sent == []


@pytest.mark.parametrize("url", ["https://198.51.100.66:1926/6/input/key",            # another host
                                 "https://192.0.2.5:443/6/input/key",                 # another port
                                 "http://192.0.2.5:1926/6/input/key",                 # plain http
                                 "https://u:p@192.0.2.5:1926/6/input/key",            # userinfo
                                 "https://192.0.2.5/6/input/key",                     # no explicit port
                                 "https://192.0.2.5:1926/5/input/key",                # other API version
                                 "https://192.0.2.5.evil.example:1926/6/input/key"])  # look-alike host
def test_b42_k3a_liar_k2_url_not_this_tv_is_refused(tv, url):
    c, w = tv
    with pytest.raises(tv_control.WireRefused):
        c._session.request("POST", url, json={"key": "Home"})
    assert w.sent == []


def test_b42_k3a_legal_request_goes_out_with_the_pair_and_follows_a_moved_tv(tv):
    c, w = tv
    c._session.request("GET", c.url("powerstate"), timeout=5, verify=False, auth=("evil", "x"))
    assert w.sent and w.sent[-1][1] == "https://192.0.2.5:1926/6/powerstate"
    assert w.sent[-1][2]["auth"] is not None and w.sent[-1][2]["auth"] != ("evil", "x")
    c.host = "192.0.2.77"                                         # the client itself moved (rediscover at home)
    c._session.request("GET", c.url("powerstate"), timeout=5)
    assert w.sent[-1][1] == "https://192.0.2.77:1926/6/powerstate"
    with pytest.raises(tv_control.WireRefused):
        c._session.request("GET", "https://192.0.2.5:1926/6/powerstate")   # the old address is no longer this TV


def test_b42_k3a_address_source_is_not_exposed(tv):
    c, _w = tv
    for name in ("_addr", "_raw", "_cred", "__dict__"):
        with pytest.raises(AttributeError):
            getattr(c._session, name)


# ------------------------------------------------------------------ (3) tripwire over the repository
WRAPPER_SELF_OK = {("src/tv_control.py", "_GatedSession"), ("src/sigma_live.py", "Guarded"),
                   ("src/tv_bot_handler.py", "_ShadowTV"), ("src/tv_bot_handler.py", "_ProbeTV")}
GC_REACH = {"get_referents", "get_referrers", "get_objects"}


def reach_around(tree: ast.AST, rel: str) -> list:
    """(rel, line, form) of introspection that reaches around a wrapper. Pure: used on the repo and on liars."""
    out = []
    cls_of = {}
    for c in ast.walk(tree):
        if isinstance(c, ast.ClassDef):
            for n in ast.walk(c):
                cls_of.setdefault(id(n), c.name)
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and n.attr == "__closure__":
            out.append((rel, n.lineno, "__closure__"))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            f = n.func
            if f.attr == "__get__":
                out.append((rel, n.lineno, "__get__"))
            if f.attr in GC_REACH and isinstance(f.value, ast.Name) and f.value.id == "gc":
                out.append((rel, n.lineno, "gc." + f.attr))
            if (f.attr in ("__getattribute__", "__getattr__") and isinstance(f.value, ast.Name)
                    and f.value.id == "object"):
                first = n.args[0] if n.args else None
                is_self = isinstance(first, ast.Name) and first.id == "self"
                if not is_self or (rel, cls_of.get(id(n))) not in WRAPPER_SELF_OK:
                    out.append((rel, n.lineno, "object." + f.attr))
            if (f.attr in ("getattr",) and isinstance(f.value, ast.Name) and f.value.id == "builtins"):
                out.append((rel, n.lineno, "builtins.getattr"))
    return out


def repo_reach_around(root: Path = ROOT) -> list:
    out = []
    for d in ("src", "tools"):
        for f in sorted((root / d).glob("*.py")):
            if f.name.startswith("test_") or f.name == "conftest.py":
                continue
            out += reach_around(ast.parse(f.read_text(encoding="utf-8-sig")), f"{d}/{f.name}")
    return out


def test_b42_k3a_repo_has_no_reach_around_forms():
    assert repo_reach_around() == []


PROBE_FORMS = {        # the four forms of the audit probe (r_b41_tripwire_probe.py), as code a module could carry
    "k1_descriptor_get": "def go(g):\n    f = type(g).__getattr__.__get__(g)\n    return f('_client')\n",
    "k2_closure": "def go(g):\n    call = g.send_key\n    return call.__closure__[0].cell_contents\n",
    "k3_object_getattribute": "def go(g):\n    return object.__getattribute__(g, '_client')\n",
    "k4_gc_referents": "import gc\n\ndef go(g):\n    return [x for x in gc.get_referents(g)]\n",
    "k5_self_outside_wrapper": "class Evil:\n    def go(self):\n        return object.__getattribute__(self, '_raw')\n",
}


@pytest.mark.parametrize("form", sorted(PROBE_FORMS))
def test_b42_k3a_liar_probe_forms_are_red_in_the_tripwire(form):
    got = reach_around(ast.parse(PROBE_FORMS[form]), "src/zz_probe.py")
    assert got, form
