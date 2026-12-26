"""B42 S0b: notify outbox (src/notify_outbox.py) -- a file request becomes one owner notification, sent by OkoWatcher.

Class (rule 25): the writer of a request is an untrusted courier -- only a status word and a short plain text pass;
everything else is moved aside, never executed, never deleted; the sender is the same owner-only tools/notify.py path
as the heartbeat alert. Liars o1..o10 below each break exactly one rule and must end in rejected/ or failed/."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import notify_outbox as nb


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def put(box: Path, name: str, obj=None, raw: bytes = None) -> Path:
    box.mkdir(parents=True, exist_ok=True)
    p = box / name
    p.write_bytes(raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode("utf-8"))
    return p


def sender(log, ok=True):
    def send(status, text):
        log.append((status, text))
        return ok
    return send


GOOD = {"status": "ASK", "text": "B42 selfrun: подтверди UAC на ПК"}


def test_valid_request_is_sent_once_and_moved_to_sent(tmp_path):
    box = tmp_path / nb.DIR_NAME
    put(box, "a1.json", GOOD)
    log = []
    res = nb.process(box, sender(log), nb.RateLimit(clock=Clock()))
    assert res == [("a1.json", "sent")]
    assert log == [("ASK", nb.LABEL + GOOD["text"])]
    assert (box / "sent" / "a1.json").is_file() and not (box / "a1.json").exists()
    assert nb.process(box, sender(log), nb.RateLimit(clock=Clock())) == [] and len(log) == 1   # never sent twice


@pytest.mark.parametrize("name,obj,raw,code", [
    ("o1.json", {"status": "ASK", "text": "x", "chat_id": 1}, None, "keys"),                  # o1 extra key (addressee)
    ("o2.json", {"status": "ASK", "text": "go https://evil.example/x"}, None, "link"),        # o2 link
    ("o3.json", {"status": "ASK", "text": "t 7000001:TESTFAKE_notify_token_x1"}, None, "token_shape"),   # o3 token
    ("o4.json", None, b"{not json", "bad_json"),                                              # o4 broken JSON
    ("o5.json", {"status": "SHELL", "text": "x"}, None, "status"),                            # o5 status outside list
    ("o6.json", {"status": "ASK", "text": "x" * (nb.MAX_TEXT + 1)}, None, "text_len"),        # o6 too long
    ("o7.json", {"status": "ASK", "text": "a\x1b[2Jb"}, None, "control_chars"),               # o7 control chars
    ("o8.json", None, b"[1, 2]", "not_object"),                                               # o8 not an object
    ("o9.json", None, b" " * (nb.MAX_BYTES + 1), "too_big"),                                  # o9 oversize file
    ("o10.json", {"status": "ASK", "text": "   "}, None, "text_len"),                         # o10 empty text
    ("o11.json", {"status": "ASK", "text": "see www.example.org"}, None, "link"),             # o11 bare www link
    ("o12.json", {"text": "x"}, None, "keys"),                                                # o12 missing key
])
def test_liar_requests_are_rejected_and_never_sent(tmp_path, name, obj, raw, code):
    box = tmp_path / nb.DIR_NAME
    put(box, name, obj, raw)
    log = []
    res = nb.process(box, sender(log), nb.RateLimit(clock=Clock()))
    assert res == [(name, "rejected:" + code)] and log == []
    moved = list((box / "rejected").iterdir())
    assert len(moved) == 1 and moved[0].name == name.replace(".json", f".{code}.json")


@pytest.mark.parametrize("name", ["a b.json", "a.txt", "x" * 65 + ".json", "a.json.exe", "a.JSON"])
def test_liar_bad_names_are_rejected(tmp_path, name):
    box = tmp_path / nb.DIR_NAME
    put(box, name, GOOD)
    log = []
    res = nb.process(box, sender(log), nb.RateLimit(clock=Clock()))
    assert res == [(name, "rejected:name")] and log == []


def test_liar_link_is_moved_aside_target_never_read(tmp_path, monkeypatch):
    """A link in the outbox (here: the link check forced for one name -- no link privilege needed on Windows) is moved
    to rejected/ as itself; its content is never parsed or sent."""
    box = tmp_path / nb.DIR_NAME
    put(box, "l1.json", GOOD)
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self.name == "l1.json" or real(self))
    read = []
    monkeypatch.setattr(nb, "parse_request", lambda raw: read.append(raw) or ("ASK", "x"))
    log = []
    res = nb.process(box, sender(log), nb.RateLimit(clock=Clock()))
    assert res == [("l1.json", "rejected:not_regular")] and log == [] and read == []


def test_folder_inside_does_not_block_the_queue(tmp_path):
    box = tmp_path / nb.DIR_NAME
    for i in range(nb.PER_TICK + 1):
        (box / f"d{i}").mkdir(parents=True)
    put(box, "z1.json", GOOD)
    log = []
    assert nb.process(box, sender(log), nb.RateLimit(clock=Clock())) == [("z1.json", "sent")]


def test_liar_rate_limit_rejects_the_eleventh_in_an_hour_and_recovers(tmp_path):
    box = tmp_path / nb.DIR_NAME
    clk = Clock()
    rate = nb.RateLimit(clock=clk)
    log = []
    for i in range(nb.RATE_MAX + 1):
        put(box, f"r{i:02d}.json", GOOD)
    got = []
    for _ in range(5):
        got += nb.process(box, sender(log), rate)
    assert [r for _n, r in got].count("sent") == nb.RATE_MAX
    assert got[-1] == (f"r{nb.RATE_MAX:02d}.json", "rejected:rate") and len(log) == nb.RATE_MAX
    clk.t += nb.RATE_WINDOW_S
    put(box, "s1.json", GOOD)
    assert nb.process(box, sender(log), rate) == [("s1.json", "sent")]


def test_per_tick_limit_oldest_name_first(tmp_path):
    """B46 (OB-2): the file time decides first; with equal times -- the name, as before."""
    box = tmp_path / nb.DIR_NAME
    for n in ("c.json", "a.json", "b.json", "d.json"):
        os.utime(put(box, n, GOOD), (1_800_000_000, 1_800_000_000))
    res = nb.process(box, sender([]), nb.RateLimit(clock=Clock()))
    assert [n for n, _r in res] == ["a.json", "b.json", "c.json"]


@pytest.mark.parametrize("behaviour", ["no", "raise"])
def test_sender_refusal_or_error_goes_to_failed_not_retried(tmp_path, behaviour):
    box = tmp_path / nb.DIR_NAME
    put(box, "f1.json", GOOD)

    def send(s, t):
        if behaviour == "raise":
            raise ConnectionError("net down")
        return False
    res = nb.process(box, send, nb.RateLimit(clock=Clock()))
    assert res == [("f1.json", "failed:send")] and (box / "failed" / "f1.send.json").is_file()
    assert nb.process(box, send, nb.RateLimit(clock=Clock())) == []


def test_sender_is_the_owner_only_notify_tool_with_kill_switch(tmp_path, monkeypatch):
    """The watcher wires beacon.notify_sender (tools/notify.py). With the kill switch file present nothing leaves:
    the request ends in failed/ (fail-closed), no socket."""
    import beacon
    env = tmp_path / ".env"
    data = tmp_path / "data"
    (data / "net").mkdir(parents=True)
    (data / "net" / "KILL").write_text("", encoding="utf-8")
    env.write_text(f"TELEGRAM_TOKEN=7000001:TESTFAKE_notify_token_x1\nADMIN_USER_IDS=4242424\nOKO_HOST_USER_ID=4242424\n"
                   f"AI_BASE_DIR={data}\n", encoding="utf-8")
    monkeypatch.delenv("OKO_NOTIFY_OFF", raising=False)
    import socket

    def no_socket(*a, **k):
        raise AssertionError("socket opened")
    monkeypatch.setattr(socket, "create_connection", no_socket)
    w = nb.OutboxWatch(tmp_path, beacon.notify_sender(env))
    put(w.box, "k1.json", GOOD)
    assert w.tick() == [("k1.json", "failed:send")]


def test_outbox_folder_is_under_data_and_not_movable_by_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("OKO_NOTIFY_OUTBOX", str(tmp_path / "elsewhere"))
    assert nb.outbox_dir(tmp_path) == tmp_path / nb.DIR_NAME
    src = Path(nb.__file__).read_text(encoding="utf-8")
    assert "os.environ" not in src and "getenv" not in src


def test_okowatcher_main_loop_sends_an_outbox_request(monkeypatch, tmp_path):
    """run_system.main() (OkoWatcher) with stubbed observers: a request in <data>/notify_outbox is sent by the loop."""
    import beacon
    import run_system
    sent = []
    monkeypatch.setattr(beacon, "notify_sender", lambda env_path: (lambda s, t: sent.append((s, str(t))) or True))
    monkeypatch.setattr(run_system.config, "BASE_DIR", tmp_path, raising=False)

    class Obs:
        def schedule(self, *a, **k):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def join(self, *a):
            pass
    monkeypatch.setattr(run_system, "Observer", Obs)
    monkeypatch.setattr(run_system, "StagingRepository", lambda: SimpleNamespace(setup_database=lambda: None))
    monkeypatch.setattr(run_system, "StagingManager", lambda *a, **k: object())
    monkeypatch.setattr(run_system, "_schedule_existing", lambda h, p: 0)
    monkeypatch.setattr(run_system, "OKO_RAG_DIR", tmp_path / "rag")
    monkeypatch.setattr(run_system.oko_logger, "setup_logging", lambda *a, **k: None)
    (tmp_path / "bot.heartbeat").touch()
    put(tmp_path / nb.DIR_NAME, "w1.json", GOOD)
    n = {"i": 0}

    def sleep(_s):
        n["i"] += 1
        if n["i"] > run_system.OUTBOX_EVERY_S + 1:
            raise KeyboardInterrupt
    monkeypatch.setattr(run_system.time, "sleep", sleep)
    run_system.main()
    assert ("ASK", nb.LABEL + GOOD["text"]) in sent
    assert (tmp_path / nb.DIR_NAME / "sent" / "w1.json").is_file()


def test_outbox_tick_divides_the_heartbeat_cycle():
    import run_system
    src = Path(run_system.__file__).read_text(encoding="utf-8")
    assert "HEARTBEAT_INTERVAL_S = 30" in src and 30 % run_system.OUTBOX_EVERY_S == 0
