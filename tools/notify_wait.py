r"""B42 S0a: repeat an owner notification while a script waits for a human (UAC prompt, sign-in, signature).

  python tools/notify_wait.py --status ASK --text-file FILE --stop-file FILE [--env FILE] [--every S] [--max N] [--log FILE]

Why a separate process: Start-Process -Verb RunAs blocks the calling script until the prompt is answered, so the
script itself cannot repeat a message while the prompt is on screen. The block script starts this helper (hidden, not
waited for) right BEFORE the prompt and creates the stop file right after Start-Process returns (accepted, cancelled
or failed). A prompt on the secure desktop is not visible from the user session, so nothing here watches processes:
the signal comes from the script that asks.

Behaviour: first message at once (unless the stop file already exists), then one every --every seconds (30..600,
default 60) until the stop file appears or --max messages were sent (1..10, default 5). Each message is
"<text> [i/N]" through tools/notify.py (owner id only, masking, kill switch, OKO_NOTIFY_OFF -- all of it applies).
Every attempt appends one line "NOTIFY_WAIT i=<i>/<N> rc=<rc> <notify line>" to --log (default: no log). The text
file is read once at start, in any encoding a Windows script writes (B43 S0a-1, audit B42): UTF-8 with or without
BOM, UTF-16 with BOM (Out-File), otherwise cp1251 (Set-Content of Windows PowerShell 5.1); a file that cannot be read
or decodes to nothing -> exit 2 with a line on stdout, never a silent traceback. Exit code: 0 stopped by the stop file,
3 max reached, 2 argument / text error. Never raises."""
from __future__ import annotations

import argparse
import importlib.util
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVERY_MIN, EVERY_MAX, MAX_MAX = 30.0, 600.0, 10
STEP_S = 1.0


def _notify_mod():
    spec = importlib.util.spec_from_file_location("oko_notify_tool_w", Path(__file__).resolve().parent / "notify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read_text_any(path: Path) -> str:
    """B43 S0a-1: the text of the notice whatever encoding the block script used. Raises OSError only (unreadable)."""
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


def _log(path, line: str) -> None:
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(line.rstrip("\n") + "\n")
    except OSError as e:
        print(f"NOTIFY_WAIT log not written: {type(e).__name__}", file=sys.stderr)


def run(status: str, text: str, stop: Path, env: Path, every: float, max_n: int, log=None, send=None,
        sleep=time.sleep, clock=time.monotonic) -> int:
    """Loop; send(status, body) -> (rc, line). Returns 0 (stop file) or 3 (max reached)."""
    if send is None:
        mod = _notify_mod()
        send = lambda s, b: mod.notify(s, b, env)   # noqa: E731
    for i in range(1, max_n + 1):
        if stop.exists():
            return 0
        try:
            rc, line = send(status, f"{text} [{i}/{max_n}]")
        except Exception as e:  # noqa: BLE001 -- a failed push never stops the waiting script
            rc, line = 1, f"NOTIFY sent=no reason=error: {type(e).__name__}"
        _log(log, f"NOTIFY_WAIT i={i}/{max_n} rc={rc} {line}")
        if i == max_n:
            break
        end = clock() + every
        while clock() < end:
            if stop.exists():
                return 0
            sleep(STEP_S)
    return 0 if stop.exists() else 3


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="notify_wait")
    ap.add_argument("--status", required=True, choices=("ASK", "RED", "GREEN", "MANUAL"))
    ap.add_argument("--text-file", required=True)
    ap.add_argument("--stop-file", required=True)
    ap.add_argument("--env", default=str(ROOT / ".env"))
    ap.add_argument("--every", type=float, default=60.0)
    ap.add_argument("--max", type=int, default=5)
    ap.add_argument("--log", default="")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 2
    if not (EVERY_MIN <= a.every <= EVERY_MAX) or not (1 <= a.max <= MAX_MAX):
        print("NOTIFY_WAIT error: --every 30..600, --max 1..10")
        return 2
    try:
        text = read_text_any(Path(a.text_file)).replace("\x00", "").strip()
    except OSError:
        print("NOTIFY_WAIT error: text file unreadable")
        return 2
    if not text:
        print("NOTIFY_WAIT error: empty text")
        return 2
    return run(a.status, text, Path(a.stop_file), Path(a.env), a.every, a.max, log=a.log or None)


if __name__ == "__main__":
    sys.exit(main())
