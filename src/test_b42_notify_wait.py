"""B42 S0a: tools/notify_wait.py -- the owner hears about a wait for a human BEFORE the wait and while it lasts.

Class (rule 25): any step that waits for a human (UAC, sign-in, signature) announces itself before the wait and repeats
while waiting; the stop comes from the waiting script (a stop file), never from watching other processes. Liars:
w1 stop file already there -> nothing sent; w2 no stop -> exactly --max messages; w3 stop between messages -> no
more; w4 sender error does not end the loop; w5 argument bounds; w6 the static check that finds an elevation without
an announcement (the block tooling runs it over the PowerShell of every block package; here: on its liars)."""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "notify_wait.py"


def _load():
    spec = importlib.util.spec_from_file_location("oko_notify_wait_tool", TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["oko_notify_wait_tool"] = mod
    spec.loader.exec_module(mod)
    return mod


nw = _load()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run(tmp_path, max_n=5, every=60.0, stop_at=None, send=None):
    clk = Clock()
    stop = tmp_path / "stop.flag"
    sent = []
    log = tmp_path / "wait.log"

    def default_send(s, b):
        sent.append((s, b, clk.t))
        if stop_at is not None and len(sent) >= stop_at:
            stop.write_text("x", encoding="utf-8")
        return 0, "NOTIFY sent=yes message_id=7"
    rc = nw.run("ASK", "UAC waits", stop, tmp_path / ".env", every, max_n, log=log, send=send or default_send,
                sleep=clk.sleep, clock=clk)
    return rc, sent, log, clk


def test_w1_stop_file_already_there_sends_nothing(tmp_path):
    (tmp_path / "stop.flag").write_text("x", encoding="utf-8")
    rc, sent, log, _ = run(tmp_path)
    assert rc == 0 and sent == [] and not log.exists()


def test_w2_no_stop_sends_exactly_max_first_at_once_then_every_period(tmp_path):
    rc, sent, log, _ = run(tmp_path, max_n=4, every=60.0)
    assert rc == 3 and [b for _s, b, _t in sent] == [f"UAC waits [{i}/4]" for i in range(1, 5)]
    assert [t for _s, _b, t in sent] == [0.0, 60.0, 120.0, 180.0]
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "NOTIFY_WAIT i=1/4 rc=0 NOTIFY sent=yes message_id=7" and len(lines) == 4


def test_w3_stop_between_messages_ends_the_loop(tmp_path):
    rc, sent, _log, _ = run(tmp_path, max_n=5, stop_at=2)
    assert rc == 0 and len(sent) == 2


def test_w4_sender_error_is_logged_and_the_loop_goes_on(tmp_path):
    calls = []

    def bad(s, b):
        calls.append(b)
        raise OSError("net down")
    rc, _sent, log, _ = run(tmp_path, max_n=3, send=bad)
    assert rc == 3 and len(calls) == 3
    assert all("rc=1 NOTIFY sent=no reason=error: OSError" in x for x in log.read_text(encoding="utf-8").splitlines())


@pytest.mark.parametrize("args", [["--every", "5"], ["--every", "601"], ["--max", "0"], ["--max", "11"]])
def test_w5_bounds_are_argument_errors(tmp_path, args):
    tf = tmp_path / "t.txt"
    tf.write_text("x", encoding="utf-8")
    assert nw.main(["--status", "ASK", "--text-file", str(tf), "--stop-file", str(tmp_path / "s")] + args) == 2


def test_w5b_empty_or_missing_text_file_is_an_argument_error(tmp_path):
    tf = tmp_path / "t.txt"
    tf.write_text("  \n", encoding="utf-8")
    base = ["--status", "ASK", "--stop-file", str(tmp_path / "s")]
    assert nw.main(base + ["--text-file", str(tf)]) == 2
    assert nw.main(base + ["--text-file", str(tmp_path / "missing.txt")]) == 2


def test_w_real_sender_with_off_switch_opens_no_socket(tmp_path, monkeypatch):
    """Default sender = tools/notify.py: OKO_NOTIFY_OFF=1 (selfrun) -> sent=no off, logged, no socket."""
    import socket

    def no_socket(*a, **k):
        raise AssertionError("socket opened")
    monkeypatch.setattr(socket, "create_connection", no_socket)
    monkeypatch.setenv("OKO_NOTIFY_OFF", "1")
    clk = Clock()
    log = tmp_path / "w.log"
    rc = nw.run("ASK", "t", tmp_path / "stop", tmp_path / ".env", 30.0, 2, log=log, sleep=clk.sleep, clock=clk)
    assert rc == 3
    assert all("sent=no reason=off" in x for x in log.read_text(encoding="utf-8").splitlines())


# ------------------------------------------------------------------ w6: every elevation in the block scripts announced
RUNAS = re.compile(r"Start-Process\b[^\n]*-Verb\s+RunAs", re.I)


def elevations_without_notice(text: str) -> list[int]:
    """Line numbers of `Start-Process ... -Verb RunAs` NOT preceded (within the same function, up to 12 lines above)
    by a Start-WaitNotify call. Pure; used on the block package and on its liars."""
    lines = text.replace("\r\n", "\n").split("\n")
    bad = []
    for i, ln in enumerate(lines):
        if RUNAS.search(ln) and not ln.lstrip().startswith("#"):
            window = lines[max(0, i - 12):i]
            cut = [j for j, w in enumerate(window) if w.lstrip().startswith("function ")]
            if cut:
                window = window[cut[-1]:]
            if not any("Start-WaitNotify" in w and not w.lstrip().startswith("#") for w in window):
                bad.append(i + 1)
    return bad


def test_w6_liar_elevation_without_notice_is_found():
    bare = 'function X {\n  try { Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @() }\n}\n'
    other_fn = 'function A {\n  Start-WaitNotify "x"\n}\nfunction B {\n  Start-Process powershell -Verb RunAs\n}\n'
    commented = 'function X {\n  # Start-WaitNotify "x"\n  Start-Process p -Verb RunAs\n}\n'
    good = 'function X {\n  $w = Start-WaitNotify "uac"\n  try { Start-Process p -Verb RunAs } finally { Stop-WaitNotify $w }\n}\n'
    assert elevations_without_notice(bare) == [2]
    assert elevations_without_notice(other_fn) == [5]
    assert elevations_without_notice(commented) == [3]
    assert elevations_without_notice(good) == []
