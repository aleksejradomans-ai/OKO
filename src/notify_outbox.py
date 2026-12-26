"""B42 S0b: outbox of short owner notifications -- a file request turned into one Telegram message by the watcher.

Who writes: anything that has no Telegram token (a helper outside the PC, a block script). Who sends: OkoWatcher
(run_system.py), through the same sender as the heartbeat alert (beacon.notify_sender -> tools/notify.py: owner id
only, masking, kill switch <data>/net/KILL, OKO_NOTIFY_OFF). The writer is an untrusted courier: from a request only
the status word and a short plain text are taken -- no commands, paths to open, buttons, links or addressees.

Folder: <data>/notify_outbox (config.BASE_DIR; no environment override). A request = one regular file
<name>.json directly in it, name [A-Za-z0-9_-]{1,64}, at most MAX_BYTES bytes, UTF-8 JSON object with EXACTLY the
keys {"status", "text"}: status in STATUSES, text a string of 1..MAX_TEXT characters without control characters
(except line feed), without links ("://", "www."), without anything Telegram itself turns into a link (a bare domain
`name.zone`, so also a file name like x.py; an IP address), without invisible or text-reversing characters, without
the words of a KPP receipt and without token-shaped strings. The owner sees LABEL before the text: the outbox cannot
prove who wrote it (S0b-1, B46). Look-alike letters are not recognised; the label is there for them. Anything else ->
moved to
rejected/ with the reason in the new name; the file is never executed, never deleted.

Rate: at most RATE_MAX sent per RATE_WINDOW_S (monotonic clock of this process; a restart starts a new window).
Over the limit -> rejected (rate), not queued. At most PER_TICK requests are sent per tick, the oldest file first;
refused ones do not use up these places (OB-2, B46), at most REJECT_PER_TICK of them are moved per tick.
Outcome of one request: sent/ (Telegram accepted), failed/ (sender said no: network, kill, off) or rejected/.
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from collections import deque
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("notify_outbox")

STATUSES = ("ASK", "GREEN", "RED", "MANUAL")
KEYS = frozenset({"status", "text"})
MAX_TEXT = 400
MAX_BYTES = 2048
RATE_MAX = 10
RATE_WINDOW_S = 3600.0
PER_TICK = 3
REJECT_PER_TICK = 200
LABEL = "[из ящика, отправитель не проверен] "
TICK_S = 30
DIR_NAME = "notify_outbox"
SUBDIRS = ("sent", "failed", "rejected")

_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.json")
_CTRL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
_LINK = re.compile(r"(?i)://|\bwww\.|\w\.(?:[a-z]{2,}|xn--[a-z0-9-]+|рф|бел|укр)(?![\w])|\b\d{1,3}(?:\.\d{1,3}){3}\b")
_RECEIPT = re.compile(r"квитанц|\bкпп\b|\bkpp\b|\bsignal\s*:")      # over the NFKC + casefold text
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})         # control, invisible / RLO, half pairs, separators
_TOKEN_SHAPE = re.compile(r"\d{5,12}:[A-Za-z0-9_-]{20,}")


class Rejected(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def outbox_dir(base: Path) -> Path:
    return Path(base) / DIR_NAME


def parse_request(raw: bytes) -> tuple[str, str]:
    """(status, text) of a valid request; anything else -> Rejected(code). Pure."""
    if len(raw) > MAX_BYTES:
        raise Rejected("too_big")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Rejected("bad_json")
    if not isinstance(obj, dict):
        raise Rejected("not_object")
    if set(obj) != KEYS:
        raise Rejected("keys")
    status, text = obj["status"], obj["text"]
    if not isinstance(status, str) or status not in STATUSES:
        raise Rejected("status")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise Rejected("text_len")
    if _CTRL.search(text):
        raise Rejected("control_chars")
    if any(unicodedata.category(c) in _HIDDEN for c in text if c != "\n"):
        raise Rejected("hidden_chars")
    flat = unicodedata.normalize("NFKC", text).casefold()
    if _RECEIPT.search(flat):
        raise Rejected("receipt_words")
    if _LINK.search(text) or _LINK.search(flat):
        raise Rejected("link")
    if _TOKEN_SHAPE.search(text):
        raise Rejected("token_shape")
    return status, text


class RateLimit:
    def __init__(self, limit: int = RATE_MAX, window_s: float = RATE_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic):
        self.limit, self.window_s, self.clock = limit, window_s, clock
        self._sent: deque = deque()

    def allow(self) -> bool:
        now = self.clock()
        while self._sent and now - self._sent[0] >= self.window_s:
            self._sent.popleft()
        return len(self._sent) < self.limit

    def note(self) -> None:
        self._sent.append(self.clock())


def _move(p: Path, box: Path, sub: str, code: str = "") -> Path:
    d = box / sub
    d.mkdir(exist_ok=True)
    stem = p.stem + (("." + code) if code else "")
    dst = d / (stem + p.suffix)
    i = 1
    while dst.exists():
        dst = d / (f"{stem}.{i}{p.suffix}")
        i += 1
    p.replace(dst)
    return dst


def _age(p: Path) -> tuple:
    """Oldest file first (its own time, a link is not followed); the name decides between equal times."""
    try:
        return p.lstat().st_mtime_ns, p.name
    except OSError:                                      # gone meanwhile
        return 0, p.name


def process(box: Path, send: Callable[[str, str], bool], rate: RateLimit, per_tick: int = PER_TICK) -> list[tuple[str, str]]:
    """One pass over the outbox. Returns [(file name, outcome)] with outcome sent | failed:<why> | rejected:<code>.
    Never raises for a bad request; the sender's exception counts as failed."""
    box = Path(box)
    if not box.is_dir() or box.is_symlink():
        return []
    out: list[tuple[str, str]] = []
    entries = sorted((p for p in box.iterdir() if p.name not in SUBDIRS), key=_age)
    for p in entries:
        refused = sum(1 for _n, r in out if r.startswith("rejected"))
        if len(out) - refused >= per_tick or refused >= REJECT_PER_TICK:
            break
        if p.is_symlink() or not p.is_file():
            # a link (to a file or a folder) is moved aside as itself (the target is never read); a plain folder or
            # other object is skipped without reading it (it is not a request and must not block the queue)
            if p.is_symlink():
                _move(p, box, "rejected", "not_regular")
                out.append((p.name, "rejected:not_regular"))
            continue
        if not _NAME.fullmatch(p.name):
            _move(p, box, "rejected", "name")
            out.append((p.name, "rejected:name"))
            continue
        try:
            status, text = parse_request(p.read_bytes()[: MAX_BYTES + 1])
        except Rejected as e:
            _move(p, box, "rejected", e.code)
            out.append((p.name, "rejected:" + e.code))
            continue
        if not rate.allow():
            _move(p, box, "rejected", "rate")
            out.append((p.name, "rejected:rate"))
            continue
        try:
            ok = bool(send(status, LABEL + text))
        except Exception as e:  # noqa: BLE001 -- recorded as failed, the watcher never dies of a push
            logger.warning("[OUTBOX] sender error: %s", type(e).__name__)
            ok = False
        if ok:
            rate.note()
            _move(p, box, "sent")
            out.append((p.name, "sent"))
        else:
            _move(p, box, "failed", "send")
            out.append((p.name, "failed:send"))
    for name, res in out:
        logger.info("[OUTBOX] %s -> %s", name, res)
    return out


class OutboxWatch:
    """Watcher-side wrapper: the folder is created on start; tick() never raises."""

    def __init__(self, base: Path, send: Callable[[str, str], bool], rate: Optional[RateLimit] = None):
        self.box = outbox_dir(base)
        self.box.mkdir(parents=True, exist_ok=True)
        self.send = send
        self.rate = rate or RateLimit()

    def tick(self) -> list[tuple[str, str]]:
        try:
            return process(self.box, self.send, self.rate)
        except OSError as e:
            logger.warning("[OUTBOX] tick failed: %s", type(e).__name__)
            return []
