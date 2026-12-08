"""beacon.py -- B35 part 7 (addendum1 sec 4-5): activity beacon. UX ONLY: not a security control, not audit evidence.

LED (tray of the Oko window, src/oko_shell.py TrayBeacon):
  steady   = heartbeat fresh AND active_jobs == 0
  blinking = heartbeat fresh AND active_jobs > 0 (real core jobs; the counter is decremented strictly in finally)
  alarm    = heartbeat age > freshness timeout, or no heartbeat at all -- computed from the AGE on every tick, never
             from a remembered state (a stale "on" in the jobs file never lights the LED).
Jobs file data/beacon_jobs.json is written by the bot (atomic temp -> os.replace); the window only reads it.

Push (Telegram), only on a significant change: job started / finished / failed (finished and failed carry the receipt
code and the receipt id, B35-ANTI-ECHO), heartbeat lost / restored. The same push key within 60 s = one message.
Heartbeat lost / restored is raised by an OUTSIDE watcher (OkoWatcher = src/run_system.py, HeartbeatWatch below),
never by the bot whose heartbeat is lost. Texts follow B35-TIME (zone label) via the shared receipt builder."""
from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import receipts as rc

logger = logging.getLogger("oko.beacon")

FRESH_S = 120.0            # = WATCHDOG_HEARTBEAT_TIMEOUT_SEC default (bot touches the heartbeat every 30 s)
COALESCE_S = 60.0
STEADY, BLINKING, ALARM = "steady", "blinking", "alarm"
COLORS = {STEADY: "#8FD3FF", "dim": "#2B3A4A", ALARM: "#FF6B6B"}
STATE_RU = {"started": "запущено", "finished": "завершено", "failed": "сбой", "lost": "heartbeat потерян",
            "restored": "heartbeat восстановлен"}
JOB_NAMES = ("selfrun", "run", "stage", "promote", "daily_report", "garmin_evening")


def jobs_path(base: Optional[Path] = None) -> Path:
    return Path(base or os.getenv("AI_BASE_DIR", "") or "data") / "beacon_jobs.json"


def heartbeat_path(base: Optional[Path] = None) -> Path:
    return Path(base or os.getenv("AI_BASE_DIR", "") or "data") / "bot.heartbeat"


def heartbeat_age(path: Path, now: Optional[float] = None) -> Optional[float]:
    try:
        m = Path(path).stat().st_mtime
    except OSError:
        return None
    return max(0.0, (time.time() if now is None else now) - m)


def led_state(age: Optional[float], active_jobs: int, fresh_s: float = FRESH_S) -> str:
    if age is None or age > fresh_s:
        return ALARM
    return BLINKING if active_jobs > 0 else STEADY


def tray_color(state: str, tick: int) -> str:
    if state == BLINKING:
        return COLORS[STEADY] if tick % 2 == 0 else COLORS["dim"]
    return COLORS.get(state, COLORS[ALARM])


def read_active(path: Path) -> int:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        n = d.get("active") if isinstance(d, dict) else None
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0
    except (OSError, ValueError):
        return 0


def beacon_now(base: Path, now: Optional[float] = None, fresh_s: float = FRESH_S) -> str:
    """The LED state as the window sees it: age of the heartbeat first; the jobs file only matters when fresh."""
    age = heartbeat_age(heartbeat_path(base), now)
    return led_state(age, read_active(jobs_path(base)) if age is not None and age <= fresh_s else 0, fresh_s)


class Jobs:
    """Active core jobs of the bot process; reset to 0 at start (a dead process' count never survives)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._n: dict = {}
        self._lock = threading.Lock()
        self._write()

    @property
    def active(self) -> int:
        return sum(self._n.values())

    def _write(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"active": self.active, "pid": os.getpid()}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as e:          # UX only: a failed write never breaks the job
            logger.warning("[BEACON] jobs file not written: %s", type(e).__name__)

    @contextlib.contextmanager
    def job(self, name: str):
        with self._lock:
            self._n[name] = self._n.get(name, 0) + 1
            self._write()
        try:
            yield self
        finally:
            with self._lock:
                self._n[name] = max(0, self._n.get(name, 0) - 1)
                if not self._n[name]:
                    self._n.pop(name, None)
                self._write()


class Coalescer:
    def __init__(self, window_s: float = COALESCE_S, clock: Callable[[], float] = time.monotonic):
        self.window_s, self.clock = window_s, clock
        self._last: dict = {}

    def due(self, key) -> bool:
        now = self.clock()
        t = self._last.get(key)
        if t is not None and now - t < self.window_s:
            return False
        self._last[key] = now
        return True


def push_text(job: str, state: str, code: str, *, when=None, zone: Optional[rc.Zone] = None, block: str = "-",
              action: str = "-", age_s: Optional[int] = None) -> rc.Receipt:
    """Push text through the shared receipt builder. finished / failed need a receipt code (ANTI-ECHO)."""
    if state in ("finished", "failed") and code not in rc.KPP_CODES:
        raise rc.ReceiptError("code")
    if state == "finished" and code != "ok":
        raise rc.ReceiptError("result_code")
    fields = {"job": job, "state": state, "code": code}
    if block != "-":
        fields["block"] = block
    if action != "-":
        fields["action"] = action
    if age_s is not None:
        fields["age_s"] = int(age_s)
    lines = ["Око · {job} · " + STATE_RU[state], "код {code}"] + (["блок {block} · {action}"] if block != "-" else []) \
        + (["возраст heartbeat {age_s} с"] if age_s is not None else [])
    return rc.build("push", fields, when=when or rc.utc_now(), zone=rc.operator_zone() if zone is None else zone,
                    lines=lines)


class BotPusher:
    """Bot side: job started / finished / failed -> owner chat only, coalesced. send(text) is an async callable."""

    def __init__(self, send, coalescer: Optional[Coalescer] = None, journal: Optional[Path] = None):
        self.send, self.co = send, coalescer or Coalescer()
        self.journal = journal

    async def push(self, job: str, state: str, code: str, **kw) -> bool:
        if not self.co.due((job, state, code)):
            return False
        try:
            text = push_text(job, state, code, **kw)
        except rc.ReceiptError as e:
            logger.warning("[BEACON] push refused field=%s", e.args[0] if e.args else "-")
            return False
        ok = bool(await self.send(text))
        if ok and self.journal is not None and text.rid:
            try:
                rc.append_journal(self.journal, rc.journal_body(
                    "push", code, initiated_by="bot", checked_by_model="none", confirmed_by_human="no",
                    fields={"job": job, "state": state}, rid=text.rid))
            except (rc.JournalError, OSError) as e:
                logger.warning("[BEACON] push journal failed: %s", type(e).__name__)
        return ok


class HeartbeatWatch:
    """OUTSIDE watcher (OkoWatcher service): heartbeat lost / restored -> one push each (coalesced 60 s).
    The bot whose heartbeat is lost is never asked; state per tick from the file age."""

    def __init__(self, hb: Path, send: Callable[[str, str], bool], fresh_s: float = FRESH_S,
                 clock: Callable[[], float] = time.time, coalescer: Optional[Coalescer] = None,
                 zone: Optional[rc.Zone] = None):
        self.hb, self.send, self.fresh_s, self.clock = Path(hb), send, fresh_s, clock
        self.co = coalescer or Coalescer(clock=clock)
        self.lost: Optional[bool] = None
        self.zone = zone

    def tick(self) -> Optional[str]:
        now = self.clock()
        age = heartbeat_age(self.hb, now)
        lost = age is None or age > self.fresh_s
        prev, self.lost = self.lost, lost
        if lost and prev is not True:
            event = "lost"
        elif not lost and prev is True:
            event = "restored"
        else:
            return None
        code = "heartbeat_lost" if event == "lost" else "heartbeat_restored"
        if not self.co.due(code):
            return None
        import datetime as _dt
        text = push_text("okobot", event, code, when=_dt.datetime.fromtimestamp(now, _dt.timezone.utc), zone=self.zone,
                         age_s=None if age is None else int(age))
        try:
            ok = self.send("RED" if event == "lost" else "GREEN", text)
        except Exception as e:  # noqa: BLE001 -- the watcher never dies of a push
            logger.warning("[BEACON] watcher push failed: %s", type(e).__name__)
            ok = False
        logger.info("[BEACON] heartbeat %s sent=%s", event, "yes" if ok else "no")
        return event


def notify_sender(env_path: Path) -> Callable[[str, str], bool]:
    """Watcher sender = tools/notify.py (owner id only, masked, kill switch, OKO_NOTIFY_OFF)."""
    import importlib.util
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("oko_notify_tool", root / "tools" / "notify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def send(status: str, text: str) -> bool:
        code, _line = mod.notify(status, str(text), Path(env_path))
        return code == 0
    return send
