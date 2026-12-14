"""B41 «Проходная Σ» (Operator R1, R4, R5, R7 = 1). Liars, no network:
K-3   a holder of the guarded TV client gets no internals (session, pair, finder); a holder of the RAW client who
      reaches tv._session.request meets check_write before any bytes; the pair is not a client attribute any more.
R4    one pass = one send.
TS-8  the TV is searched by MAC only in the home network; a foreign network keeps the old address and sends nothing.
R5    lamps: every write (frames, mode, restore) checks the live flag of Σ and the KILL switch first; refused -> zero
      writes, restore included.
Flag  sigma_gate.live_enabled is the same function body as sigma_live.live (one rule)."""
from __future__ import annotations

import pytest
import requests

import amb_music as M
import sigma_gate
import sigma_live
import tv_control as C


class _Sess:
    """A raw HTTP session that records what would have been sent."""

    def __init__(self):
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))

        class R:
            status_code = 200

            def json(self):
                return {}
        return R()


def _tv(sess, **kw):
    return C.TVClient("192.0.2.5", "user", "secret-pass", session=sess, **kw)


# ------------------------------------------------------------------------------------------------ K-3
@pytest.mark.parametrize("name", ["_session", "_auth", "_finder", "_home", "_request", "__dict__", "_client",
                                  "_path", "_env_file"])
def test_b41_k3_liar_guarded_client_gives_no_internals(name):
    g = sigma_live.Guarded(_tv(_Sess()), "test path")
    with pytest.raises(AttributeError):
        getattr(g, name)


def test_b41_k3_guarded_client_still_offers_the_bridge_call_under_the_flag(monkeypatch):
    s = _Sess()
    g = sigma_live.Guarded(_tv(s), "test path")
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    g._call("GET", "ambilight/processed")
    assert len(s.calls) == 1
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    with pytest.raises(sigma_live.BypassRefused):
        g._call("POST", "ambilight/cached", {"layer1": {}})
    assert len(s.calls) == 1


def test_b41_k3_liar_raw_session_request_meets_the_gate_at_live(monkeypatch):
    """Audit B36 (EXEC): tv._session.request('POST', .../input/key) went around check_write at LIVE=1."""
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    s = _Sess()
    tv = _tv(s)
    with pytest.raises(sigma_live.BypassRefused):
        tv._session.request("POST", tv.url("input/key"), json={"key": "Standby"})
    with pytest.raises(sigma_live.BypassRefused):
        tv._session.request("POST", "https://192.0.2.5:1926/6/audio/volume?x=1", json={"muted": False, "current": 9})
    assert s.calls == []


def test_b41_k3_liar_pair_is_not_an_attribute_and_not_reachable_through_the_session():
    tv = _tv(_Sess())
    assert not hasattr(tv, "_auth")
    for name in ("_raw", "_cred", "auth", "get", "post", "headers"):
        with pytest.raises(AttributeError):
            getattr(tv._session, name)
    with pytest.raises(AttributeError):
        tv._session.request = lambda *a, **k: None
    assert "secret" not in repr(tv) + repr(tv._session)


def test_b41_k3_session_adds_the_pair_and_replaces_a_caller_auth(monkeypatch):
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    s = _Sess()
    tv = _tv(s)
    tv._call("GET", "powerstate")
    tv._session.request("GET", tv.url("powerstate"), auth=("evil", "x"))
    for _m, _u, kw in s.calls:
        assert isinstance(kw["auth"], requests.auth.HTTPDigestAuth) and kw["auth"].username == "user"


@pytest.mark.parametrize("url,path", [("https://h:1926/6/audio/volume", "audio/volume"),
                                      ("https://h:1926/6/menuitems/settings/update", "menuitems/settings/update"),
                                      ("https://h:1926/5/audio/volume", "https://h:1926/5/audio/volume"),
                                      ("https://h:1926/6/audio/volume?a=1", "https://h:1926/6/audio/volume?a=1"),
                                      ("https://h:1926/6/audio/volume#f", "https://h:1926/6/audio/volume#f")])
def test_b41_k3_api_path(url, path):
    assert C._api_path(url) == path


# ------------------------------------------------------------------------------------------------ R4
def test_b41_r4_one_pass_is_one_send():
    assert sigma_gate.PASS_RETRY == 1


# ------------------------------------------------------------------------------------------------ TS-8
class _Dead(_Sess):
    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        raise requests.exceptions.ConnectTimeout("no route")


def test_b41_ts8_liar_foreign_network_never_switches_the_tv_address(monkeypatch, tmp_path):
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    found = []

    def finder(mac, exclude=None):
        found.append(mac)
        return "203.0.113.9"
    s = _Dead()
    tv = _tv(s, mac="00-00-5E-00-53-2C", finder=finder, home=lambda: False)
    with pytest.raises(C.TVTransportError):
        tv._call("GET", "powerstate")
    assert found == [] and tv.host == "192.0.2.5" and tv.moved_from is None
    assert len(s.calls) == 1                         # no retry to any other address


def test_b41_ts8_unknown_network_is_not_home(monkeypatch):
    import net_context
    monkeypatch.setattr(net_context, "fingerprint", lambda *a, **k: (_ for _ in ()).throw(OSError("no gateway")))
    assert C._at_home() is False
    monkeypatch.setattr(net_context, "fingerprint", lambda *a, **k: None)
    assert C._at_home() is False


def test_b41_ts8_default_client_asks_the_network_check():
    tv = C.TVClient("192.0.2.5", "u", "p", session=_Sess(), mac="00-00-5E-00-53-2C")
    assert tv._home is C._at_home


# ------------------------------------------------------------------------------------------------ R5 lamps
class _Bulb:
    def __init__(self, log):
        self.log, self.cmd_retcode = log, 0

    def status(self):
        return {"dps": {"20": True, "21": "white", "22": 500}}

    def set_value(self, dp, val, nowait=False):
        self.log.append(("set_value", dp, val))
        return {"dps": {dp: val}}

    def set_multiple_values(self, vals):
        self.log.append(("set_multiple_values", dict(vals)))
        return {"dps": vals}

    def set_socketTimeout(self, *_a):
        pass

    def receive(self):
        return None


LAMPS = [{"pos": 0, "id": "x", "ip": "192.0.2.50", "key": "k", "version": "3.5"}]


def test_b41_r5_liar_lamps_refused_write_nothing_frames_or_restore():
    log = []
    lo = M.LampOut(LAMPS, factory=lambda d: _Bulb(log), closed=lambda: "боевой Σ")
    lo.prev[0] = {"20": True, "21": "white"}
    b = _Bulb(log)
    with pytest.raises(M.LampsClosed):
        lo._send(b, 0, "24", "000003e803e8", confirm=False)
    with pytest.raises(M.LampsClosed):
        lo._write(b, "set_multiple_values", {"20": True})
    msg = lo.close(restore=True)
    assert log == [] and "не возвращён" in msg and lo.refused == "боевой Σ"


def test_b41_r5_liar_worker_stops_after_a_refusal_and_never_writes():
    log = []
    lo = M.LampOut(LAMPS, factory=lambda d: _Bulb(log), closed=lambda: "рубильник KILL", gap=0, retry=0, check=0)
    lo.start()
    lo.push(0, "000003e803e8")
    for th in lo._th:
        th.join(2)
    assert not any(th.is_alive() for th in lo._th)
    assert [x for x in log if x[0].startswith("set_")] == []
    lo.close(restore=False)


def test_b41_r5_flag_in_env_file_closes_the_lamps(monkeypatch, tmp_path):
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    env = tmp_path / ".env"
    env.write_text("OKO_SIGMA_LIVE=1\n", encoding="utf-8")
    assert M.lamps_closed(env, tmp_path / "net" / "KILL") == "боевой Σ"
    env.write_text("OKO_SIGMA_LIVE=0\n", encoding="utf-8")
    assert M.lamps_closed(env, tmp_path / "net" / "KILL") == ""
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    assert M.lamps_closed(env, tmp_path / "net" / "KILL") == "боевой Σ"


def test_b41_r5_kill_switch_closes_the_lamps(monkeypatch, tmp_path):
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    kill = tmp_path / "net" / "KILL"
    kill.parent.mkdir()
    kill.write_text("", encoding="utf-8")
    assert M.lamps_closed(tmp_path / ".env", kill) == "рубильник KILL"


def test_b41_r5_failed_check_is_closed(monkeypatch, tmp_path):
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    monkeypatch.setattr(M, "_kill_file", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert M.lamps_closed(tmp_path / ".env").startswith("проверка не удалась")


def test_b41_r5_shadow_mode_lamps_still_work():
    log = []
    lo = M.LampOut(LAMPS, factory=lambda d: _Bulb(log), closed=lambda: "")
    lo.prev[0] = {"20": True, "21": "white"}
    assert lo._send(_Bulb(log), 0, "24", "000003e803e8", confirm=False) is True
    assert "1/1" in lo.close(restore=True)
    assert ("set_value", "21", "white") in log


def test_b41_r5_every_lamp_write_goes_through_the_one_point():
    import ast
    import inspect
    src = inspect.getsource(M.LampOut)
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr in ("set_value", "set_multiple_values", "set_colour", "set_hsv", "turn_on", "turn_off")]
    assert calls == []                                  # only getattr(b, method) inside _write


# ------------------------------------------------------------------------------------------------ flag
@pytest.mark.parametrize("v,exp", [(None, False), ("1", True), (" 1 ", True), ("0", False), ("true", False)])
def test_b41_flag_one_rule(monkeypatch, v, exp):
    if v is None:
        monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    else:
        monkeypatch.setenv(sigma_live.LIVE_ENV, v)
    assert sigma_gate.live_enabled() is sigma_live.live() is exp


def test_b41_flag_gate_body_delegates_to_the_one_function():
    import inspect
    body = inspect.getsource(sigma_gate.live_enabled)
    assert "sigma_live.live()" in body and "os.getenv" not in body


# ------------------------------------------------------------------------------------------------ K-4
def test_b41_k4_sigma_thresholds_are_guarded():
    import weakening_guard as wg
    assert wg.is_guarded_path("config/sigma_params.json")
    assert "config/sigma_params.json" in wg.GUARDED_FILES


def test_b41_k4_liar_weaker_threshold_is_a_red_finding():
    """Audit B34b M5: Theta from NO_DATA to MANUAL 0.0 in config/sigma_params.json -> a guarded_change key (red zone)."""
    import consent_bot
    import weakening_guard as wg
    path = "config/sigma_params.json"
    b, h = "1" * 40, "2" * 40
    read = {b: '{"theta": "NO_DATA"}', h: '{"theta": "MANUAL", "value": 0.0}'}.__getitem__
    found = wg.compare_guarded({path: b}, {path: h}, read)
    assert found == [f"guarded_change:{path}::<module>@{'2' * 32}"]
    assert consent_bot.is_red(found[0])


# ------------------------------------------------------------------------------------------------ C-4 class (selfrun B41)
@pytest.mark.parametrize("old,new,exp", [("OKO_SIGMA_LIVE=1\n", "OKO_SIGMA_LIVE=0\n", False),
                                         ("OKO_SIGMA_LIVE=0\n", "OKO_SIGMA_LIVE=1\n", True),
                                         ("A=1\nOKO_SIGMA_LIVE=1\n", "A=1\nOKO_SIGMA_LIVE=2\n", False),
                                         ("OKO_SIGMA_LIVE=1 #x\n", "#KO_SIGMA_LIVE=1 #x\n", False),
                                         ("OKO_SIGMA_LIVE=2\n", "OKO_SIGMA_LIVE=1\n", True)])
def test_b41_c4_liar_same_size_same_mtime_rewrite_is_seen(monkeypatch, tmp_path, old, new, exp):
    """Class C-4 (selfrun B41 RED, Windows): a decision about the live flag must never come from a cache whose key does
    not cover the content. Rewrite of the same size with the SAME mtime (two writes in one NTFS tick, forced here by
    os.utime) -> the new value is read, both directions."""
    import os
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    env = tmp_path / ".env"
    env.write_text(old, encoding="utf-8")
    st = env.stat()
    first = sigma_live.file_flag(env)
    assert len(old.encode()) == len(new.encode())
    env.write_text(new, encoding="utf-8")
    os.utime(env, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert env.stat().st_mtime_ns == st.st_mtime_ns and env.stat().st_size == st.st_size
    assert first is (not exp)
    assert sigma_live.file_flag(env) is exp
    assert sigma_live.live_now(env) is exp
    assert (M.lamps_closed(env, tmp_path / "KILL") == "боевой Σ") is exp
