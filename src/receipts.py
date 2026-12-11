"""receipts.py -- B35 part 6: ONE receipt builder, B35-TIME, B35-ANTI-ECHO and the signed journal line.

Used by the KPP (src/kpp.py build_receipt), by the daily report (src/daily_report.py) and by the activity push
(src/beacon.py). Nothing here sends, launches or decides anything; standard library only, nothing runs at import.

Receipt (task_b35 sec 5, CAP C-1): a kind has a WHITELIST of field names, every value is checked by its own rule,
the code comes from a CLOSED list of that kind; the time is stored as UTC and shown in the Operator zone WITH its
label (B35-TIME). Assembly fails (ReceiptError) on: an unknown field, a value outside its rule, a code outside the
list, a naive time, a zone without a label, any clock time in the text without the zone label, or anything that
looks like a path, URL, IP / MAC, chat id, token, file name or exception text (last-layer scan of the whole text).

Zone (B35-TIME): explicit setting OKO_TZ, else the home / road topology (data/net_context.json: the current network
is in the Operator's home list -> OKO_TZ_HOME, otherwise OKO_TZ_ROAD). Nothing set -> UTC, labelled "UTC". The zone
is never guessed (no system local time, no default city).

ANTI-ECHO (addendum1 sec 3): a text that claims a finished action (sdelano / sohranil / zapisal / zapustil ...) is
confirmed only by a known receipt id (journal) or by a path + sha256 that matches the file now; otherwise it is
tagged T_UNCONFIRMED and must not be written to memory as a fact (the caller skips the memory write).

Journal line: every line carries initiated_by / checked_by_model / confirmed_by_human; a missing or empty one ->
JournalError (a nameless line is a defect); verify_journal() reports nameless lines found in the file."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional


class ReceiptError(ValueError):
    pass


class JournalError(ValueError):
    pass


UTC = dt.timezone.utc
T_UNCONFIRMED = "не подтверждено (со слов)"

# ------------------------------------------------------------------------------------------------ closed lists
KPP_CODES = ("ok", "nonce_used", "nonce_expired", "wrong_user", "pkg_changed", "precondition", "busy", "script_red",
             "uac_needed", "internal")
REPORT_CODES = ("ok", "partial", "internal")
PUSH_CODES = KPP_CODES + ("started", "failed", "heartbeat_lost", "heartbeat_restored")
CODES = {"kpp": KPP_CODES, "report": REPORT_CODES, "push": PUSH_CODES}

_SHA16 = re.compile(r"^[0-9a-f]{16}$")
_BLOCK = re.compile(r"^(-|B\d{2}[a-z]?)$")
_ACTION = re.compile(r"^(-|SELFRUN|RUN|STAGE|PROMOTE|MIND_ASK)$")
_JOB = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_RESULT = ("GREEN", "RED", "ОТКАЗ")
_STATE = ("started", "finished", "failed", "lost", "restored")
# report values: words, numbers, separators; "/" only between spaces ("3.1 GB / 8 GB"), never inside a token
_REPORT_VAL = re.compile(r"^[0-9A-Za-zА-Яа-яЁё .,·:()%/+<>=_-]{0,240}$")

FIELDS = {
    "kpp": {"block": lambda v: _BLOCK.match(v), "action": lambda v: _ACTION.match(v),
            "result": lambda v: v in _RESULT, "code": None, "pkg_sha16": lambda v: v == "-" or _SHA16.match(v),
            "duration_s": lambda v: re.match(r"^\d{1,6}$", v)},
    "push": {"job": lambda v: _JOB.match(v), "state": lambda v: v in _STATE, "code": None,
             "block": lambda v: _BLOCK.match(v), "action": lambda v: _ACTION.match(v),
             "age_s": lambda v: re.match(r"^\d{1,7}$", v)},
    "report": {k: (lambda v: _REPORT_VAL.match(v)) for k in
               ("trigger", "late", "services", "model", "faults", "gpu", "requests", "footer", "code")},
}
LABELS = {"block": "блок", "action": "действие", "result": "итог", "code": "код", "pkg_sha16": "пакет",
          "duration_s": "длительность, с", "job": "задача", "state": "состояние", "age_s": "возраст heartbeat, с"}
RID_PREFIX = {"kpp": "KPP-", "push": "PUSH-"}

# last-layer scan (whole text). sha16 / receipt ids are masked first (hex runs are not chat ids).
_FORBIDDEN = re.compile(
    r"\\|[A-Za-z0-9_.~-]/[A-Za-z0-9_.~-]|(^|\s)/[A-Za-z]|://|rtsp|traceback|exception|error\b|errno"
    r"|\b\d{1,3}(\.\d{1,3}){3}\b|\b[0-9a-f]{2}([:-][0-9a-f]{2}){5}\b|-?\b\d{7,}\b|\b\d{6,}:[A-Za-z0-9_-]{20,}"
    r"|\b[\w-]+\.(py|pyw|log|db|json|jsonl|txt|cmd|ps1|exe|csv|sqlite3|env|md|wav|jpg|png)\b",
    re.IGNORECASE)
_MASK = re.compile(r"\b(?:(?:KPP|PUSH)-)?[0-9a-f]{16}\b")
_CLOCK = re.compile(r"(?<![\w.:])(\d{1,2}:\d{2}(?::\d{2})?)(?![\d:])(?: ([A-Z][A-Z0-9+-]{1,6}))?")


# ------------------------------------------------------------------------------------------------ B35-TIME
@dataclass(frozen=True)
class Zone:
    tz: dt.tzinfo
    source: str            # setting | topology_home | topology_road | utc_unset | utc_nozonedb

    def label(self, when: dt.datetime) -> str:
        return str(when.astimezone(self.tz).tzname() or "")


UTC_ZONE = Zone(UTC, "utc_unset")


def _zone_named(name: str) -> Optional[dt.tzinfo]:
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 -- no zone db / bad name: never fall back to the system local zone
        return None


def default_net_state() -> Path:
    base = os.getenv("AI_BASE_DIR", "").strip()
    return (Path(base) if base else Path(__file__).resolve().parent.parent / "data") / "net_context.json"


def operator_zone(env: Optional[dict] = None, net_state: Optional[Path] = None) -> Zone:
    """Explicit setting OKO_TZ -> topology (home / road) -> UTC. Never the PC local zone, never a default city."""
    env = os.environ if env is None else env
    name = str(env.get("OKO_TZ", "") or "").strip()
    source = "setting"
    if not name:
        try:
            st = json.loads(Path(net_state or default_net_state()).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        cur = st.get("current") if isinstance(st, dict) else None
        if cur:
            home = cur in (st.get("home") or [])
            name = str(env.get("OKO_TZ_HOME" if home else "OKO_TZ_ROAD", "") or "").strip()
            source = "topology_home" if home else "topology_road"
    if not name:
        return UTC_ZONE
    tz = _zone_named(name)
    return Zone(tz, source) if tz is not None else Zone(UTC, "utc_nozonedb")


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC)


def as_utc(t) -> dt.datetime:
    """Stored time: aware UTC. A naive time is refused (its zone would be a guess)."""
    if isinstance(t, str):
        s = t.strip()
        if s.endswith(" UTC"):
            s = s[:-4]
        try:
            t = dt.datetime.fromisoformat(s.replace(" ", "T"))
        except ValueError as e:
            raise ReceiptError("time") from e
        if t.tzinfo is None:
            t = t.replace(tzinfo=UTC)
    if not isinstance(t, dt.datetime):
        raise ReceiptError("time")
    if t.tzinfo is None or t.utcoffset() is None:
        raise ReceiptError("naive_time")
    return t.astimezone(UTC)


def show(t, zone: Optional[Zone], fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    """UTC -> Operator zone, always with the zone label; no zone / no label -> ReceiptError."""
    if zone is None:
        raise ReceiptError("zone_missing")
    u = as_utc(t)
    lab = zone.label(u)
    if not re.match(r"^[A-Z][A-Z0-9+-]{1,6}$", lab):
        raise ReceiptError("zone_label")
    return f"{u.astimezone(zone.tz).strftime(fmt)} {lab}"


def hm(t, zone: Optional[Zone]) -> str:
    return show(t, zone, "%H:%M")


def check_clock_labels(text: str, labels: Iterable[str]) -> None:
    ok = set(labels)
    for m in _CLOCK.finditer(text):
        if m.group(2) not in ok:
            raise ReceiptError("zone_label")


def scan(text: str) -> None:
    if _FORBIDDEN.search(_MASK.sub("#", text)):
        raise ReceiptError("forbidden")


# ------------------------------------------------------------------------------------------------ the builder
class Receipt(str):
    """Receipt text; .rid = receipt id (sha16 of kind + fields + UTC time), .kind, .fields, .when_utc."""
    rid: str = ""
    kind: str = ""
    when_utc: str = ""


def rid_of(kind: str, fields: dict, when_utc: dt.datetime) -> str:
    body = json.dumps({"kind": kind, "fields": fields, "utc": when_utc.isoformat()}, ensure_ascii=False,
                      sort_keys=True, separators=(",", ":")).encode("utf-8")
    return RID_PREFIX.get(kind, "R-") + hashlib.sha256(body).hexdigest()[:16]


def build(kind: str, fields: dict, *, when, zone: Optional[Zone], title: str = "", lines: Optional[list] = None,
          labels: Optional[dict] = None, time_label: str = "время", extra: Iterable[str] = ()) -> Receipt:
    """kind in FIELDS; fields = {name: value} (whitelist); lines = templates over the checked fields
    ("блок {block} · {action}"; default: "<label> <value>" per field). The time line and, for kpp / push, the
    receipt id line are added here; the whole text is scanned last."""
    if kind not in FIELDS:
        raise ReceiptError("kind")
    rules = FIELDS[kind]
    clean = {}
    for k, v in fields.items():
        if k not in rules:
            raise ReceiptError(f"field:{k}")
        if isinstance(v, bool) or not isinstance(v, (str, int)):
            raise ReceiptError(k)
        s = str(v)
        if "\n" in s or "\r" in s:
            raise ReceiptError(k)
        if k == "code":
            if s not in CODES[kind]:
                raise ReceiptError("code")
        elif not rules[k](s):
            raise ReceiptError(k)
        clean[k] = s
    if "code" not in clean:
        raise ReceiptError("code")
    u = as_utc(when)
    shown = show(u, zone)
    lab = shown.rsplit(" ", 1)[1]
    out = [title] if title else []
    names = labels or LABELS
    if lines is None:
        lines = [f"{names.get(k, k)} {{{k}}}" for k in clean]
    for tpl in lines:
        try:
            out.append(tpl.format(**clean))
        except (KeyError, IndexError, ValueError) as e:
            raise ReceiptError("template") from e
    out.extend(extra)
    out.append(f"{time_label} {shown}")
    rid = rid_of(kind, clean, u) if kind in RID_PREFIX else ""
    if rid:
        out.append(f"квитанция {rid}")
    text = "\n".join(out)
    check_clock_labels(text, {lab, "UTC"})
    scan(text)
    r = Receipt(text)
    r.rid, r.kind, r.when_utc = rid, kind, u.isoformat()
    return r


# ------------------------------------------------------------------------------------------------ journal
INITIATORS = ("operator", "mind", "oko", "timer", "watcher", "bot")
HUMAN = ("operator", "no")
_MODEL = re.compile(r"^(none|[a-z0-9][a-z0-9_.:-]{0,47})$")
SIGNERS = ("initiated_by", "checked_by_model", "confirmed_by_human")
_JKEY = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_JVAL = re.compile(r"^[0-9A-Za-zА-Яа-яЁё .,·:()%+=_-]{0,120}$")


def signers_ok(line: dict) -> Optional[str]:
    """-> None if the three signers are named and valid, else the name of the first bad one."""
    if not isinstance(line, dict):
        return "line"
    if line.get("initiated_by") not in INITIATORS:
        return "initiated_by"
    m = line.get("checked_by_model")
    if not isinstance(m, str) or not _MODEL.match(m):
        return "checked_by_model"
    if line.get("confirmed_by_human") not in HUMAN:
        return "confirmed_by_human"
    return None


def default_journal() -> Path:
    env = os.getenv("OKO_JOURNAL_B35", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "data" / "state" / "journal_b35.jsonl"


def journal_for(consent_db: Optional[Path]) -> Path:
    """The signed journal lives next to consent.db (its own file; consent.db schema is not changed)."""
    return Path(consent_db).with_name("journal_b35.jsonl") if consent_db else default_journal()


def _tail_sha(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return "0" * 16
    for raw in reversed(lines):
        if raw.strip():
            try:
                return str(json.loads(raw).get("sha16") or "0" * 16)
            except ValueError:
                return "x" * 16
    return "0" * 16


def journal_body(event: str, code: str, *, initiated_by, checked_by_model, confirmed_by_human, fields: dict,
                 tg_time=None, pc_time=None, rid: str = "") -> dict:
    """The canonical journal line (without chain). Nameless / unknown values -> JournalError."""
    line = {"initiated_by": initiated_by, "checked_by_model": checked_by_model, "confirmed_by_human": confirmed_by_human}
    bad = signers_ok(line)
    if bad:
        raise JournalError(f"nameless:{bad}")
    if not _JKEY.match(str(event)) or not re.match(r"^[a-z][a-z0-9_]{0,31}$", str(code)):
        raise JournalError("event")
    clean = {}
    for k, v in (fields or {}).items():
        if not _JKEY.match(str(k)) or isinstance(v, bool) or not isinstance(v, (str, int)) or not _JVAL.match(str(v)):
            raise JournalError(f"field:{k}")
        clean[k] = v
    if rid and not re.match(r"^(KPP|PUSH|R)-[0-9a-f]{16}$", rid):
        raise JournalError("rid")
    pc = as_utc(pc_time) if pc_time is not None else utc_now()
    return {"event": event, "code": code, **line, "fields": clean, "rid": rid or "",
            "tg_utc": as_utc(tg_time).isoformat() if tg_time is not None else "", "pc_utc": pc.isoformat()}


def body_sha16(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                          .encode("utf-8")).hexdigest()[:16]


def append_journal(path: Path, body: dict) -> str:
    """Append-only, chained (prev -> sha16), flush + fsync. -> sha16 of the line."""
    bad = signers_ok(body)
    if bad:
        raise JournalError(f"nameless:{bad}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    prev = _tail_sha(path)
    sha = body_sha16({**body, "prev": prev})
    raw = json.dumps({**body, "prev": prev, "sha16": sha}, ensure_ascii=False, sort_keys=True) + "\n"
    with open(path, "a", encoding="utf-8") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    return sha


def verify_journal(path: Path) -> dict:
    """-> {"lines": n, "nameless": [line numbers], "broken": [line numbers]} -- a nameless line is a defect."""
    out = {"lines": 0, "nameless": [], "broken": []}
    prev = "0" * 16
    try:
        rows = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return out
    for n, raw in enumerate(rows, 1):
        if not raw.strip():
            continue
        out["lines"] += 1
        try:
            d = json.loads(raw)
        except ValueError:
            out["broken"].append(n)
            prev = "x" * 16
            continue
        if signers_ok(d):
            out["nameless"].append(n)
        sha = d.pop("sha16", None)
        if d.get("prev") != prev or body_sha16(d) != sha:
            out["broken"].append(n)
        prev = sha or "x" * 16
    return out


def known_rids(path: Path) -> set:
    out = set()
    try:
        for raw in Path(path).read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("rid") and not signers_ok(d):
                out.add(d["rid"])
    except OSError:
        pass
    return out


# ------------------------------------------------------------------------------------------------ ANTI-ECHO
_CLAIM = re.compile(
    r"(?<![\w-])(сделан[оаы]?|сделал[аи]?|сохранил[аи]?|сохранен[оаы]?|записал[аи]?|записан[оаы]?"
    r"|запустил[аи]?|запущен[оаы]?|выполнил[аи]?|выполнен[оаы]?"
    r"|sdelano|sdelal|sohranil|sohraneno|zapisal|zapisano|zapustil|zapushcheno|vypolnil|vypolneno"
    r"|saved|launched|executed)(?![\w-])", re.IGNORECASE)
_NEG = re.compile(r"(?:^|[\s,.;:!?«(])(не|ни|not|never|ne|net)\s+(?:\S+\s+)?$", re.IGNORECASE)
_RID = re.compile(r"\b((?:KPP|PUSH|R)-[0-9a-f]{16})\b")
# B35 fix6 (D-24): every pattern below is BOUNDED -- a path is at most _PATH_MAX characters (Windows MAX_PATH 260 minus
# the NUL; a `\\?\` prefix may add its 4), a separator run at most 8, the blanks after `sha256` at most 8 -- and only
# the first ANTI_ECHO_SCAN_MAX characters of an answer are searched for evidence. The fix5 spaced form is a linear scan
# (no regex lookahead from every position): find each `sha256` marker, walk back over its separator run, then back at
# most _PATH_MAX characters to the absolute path starts. The check runs synchronously in the bot's async handler.
ANTI_ECHO_SCAN_MAX = 8192           # chars searched for receipt ids / path+sha (claim word: whole text); the bot shows
                                    # at most MAX_MSG_LEN = 4000 chars of an answer
_PATH_MAX = 259
_SEP_CH = " \t\r\n\f\v,;:·()[]-"
_SEP = r"[\s,;:·()\[\]-]{1,8}"
_HEX = r"([0-9a-f]{64})\b"
_PATH_SHA = re.compile(r"((?:[A-Za-z]:\\|\.{0,2}/|[A-Za-z0-9_.-]{1,255}[\\/])[^\s\"'«»<>|]{0,%d}?)" % _PATH_MAX + _SEP
                       + r"(?:sha256[:= ]\s{0,8})?" + _HEX, re.IGNORECASE)
# B35 fix5: paths with spaces (Windows profile "C:\Users\Имя Фамилия", Program Files, OneDrive). Two extra forms,
# never a guess: (1) a quoted path -- "...", «...» or '...' -- the whole quoted run is the path; (2) an ABSOLUTE path
# (X:\, \\?\X:\, UNC \\server\share\, POSIX /) that starts after a separator and is followed by an EXPLICIT
# `sha256` marker + 64 hex -- the whole run from the path start to the separators before `sha256` is the path. Every
# candidate is still checked the same way (under roots, file exists, sha256 equal); without the marker an unquoted path
# with a space is parsed as before (no guessing). UNC candidates are parsed only to be refused (`check`, D-25).
_Q = _PATH_MAX
_QUOTED_SHA = re.compile(r"(?:\"([^\"\r\n]{1,%d})\"|«([^«»\r\n]{1,%d})»|'([^'\r\n]{1,%d})')" % (_Q, _Q, _Q) + _SEP
                         + r"(?:sha256[:= ]\s{0,8})?" + _HEX, re.IGNORECASE)
_ANY_HEX = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
_MARKER = re.compile(r"sha256[:= ]\s{0,8}" + _HEX, re.IGNORECASE)
_ABS_START = re.compile(r"\\\\\?\\[A-Za-z]:\\"                                   # \\?\X:\
                        r"|\\\\[^\\\s/\"'«»<>|?*]{1,255}\\[^\\/\r\n\t\"'«»<>|?*]{1,255}\\"  # UNC \\server\share name\
                        r"|[A-Za-z]:\\|/")                                         # X:\ or POSIX /
_PATH_BAD = "\r\n\t\"'«»<>|"
_START_AFTER = set(",;:·([=")


def _spaced_pairs(s: str) -> list:
    """Absolute paths (spaces allowed) ending at the separator run before an explicit `sha256` marker. Linear: each
    marker looks back at most _PATH_MAX + 4 characters, and never past the previous marker."""
    out, lo = [], 0
    for m in _MARKER.finditer(s):
        e = m.start()
        k = 0
        while k < 9 and e - k > lo and s[e - k - 1] in _SEP_CH:
            k += 1
        if 1 <= k <= 8:
            e -= k
            i = e
            while i > max(lo, e - _PATH_MAX - 4) and s[i - 1] not in _PATH_BAD:
                i -= 1
            for j in range(i, e):
                if j > 0 and not (s[j - 1].isspace() or s[j - 1] in _START_AFTER):
                    continue
                st = _ABS_START.match(s, j, e)
                if not st:
                    continue
                n = e - j - (4 if s.startswith("\\\\?\\", j) else 0)
                if n <= _PATH_MAX:
                    out.append((s[j:e], m.group(1), j, e))
        lo = m.end()
    return out


def path_sha_pairs(text: str) -> list:
    r"""All (path, sha, quoted) candidates of a claim, in order: quoted paths, absolute paths with spaces before an
    explicit `sha256` marker, then the plain (no-space) form. Parsing only -- `check` decides what a candidate proves.
    Only the first ANTI_ECHO_SCAN_MAX characters are parsed. fix6: a plain match that is only a FRAGMENT of a spaced
    candidate (its tail after a space, D-27) is not a candidate of its own; a plain match right after `\\` or `/`
    keeps those slashes (`\\host\s\f.txt` stays a UNC path, D-25)."""
    s = str(text or "")[:ANTI_ECHO_SCAN_MAX]
    out = []
    if not _ANY_HEX.search(s):        # every form ends with 64 hex: no hex -> no candidate, nothing else is scanned
        return out
    for m in _QUOTED_SHA.finditer(s):
        out.append((m.group(1) or m.group(2) or m.group(3), m.group(4), True))
    starts = {}                       # end of a spaced candidate -> its earliest start
    for raw, sha, a, b in _spaced_pairs(s):
        out.append((raw, sha, False))
        starts[b] = min(a, starts.get(b, a))
    for m in _PATH_SHA.finditer(s):
        a, b = m.start(1), m.end(1)
        while a > 0 and s[a - 1] in "\\/" and m.start(1) - a < 4:
            a -= 1
        if starts.get(b, a) < a:      # the tail of a spaced path that ends at the same marker
            continue
        out.append((s[a:b], m.group(2), False))
    seen, uniq = set(), []
    for raw, sha, quoted in out:
        key = (raw, sha.lower())
        if key not in seen:
            seen.add(key)
            uniq.append((raw, sha, quoted))
    return uniq


@dataclass
class Echo:
    claim: str = ""
    confirmed: bool = True
    reason: str = "no_claim"          # no_claim | receipt | path_sha256 | no_evidence | unknown_receipt | sha_mismatch
                                       # | path_missing | path_outside
    truncated: bool = False           # the answer is longer than ANTI_ECHO_SCAN_MAX: the rest was not searched


def claim_word(text: str) -> str:
    low = str(text or "").replace("ё", "е").replace("Ё", "Е")
    for m in _CLAIM.finditer(low):
        if _NEG.search(low[max(0, m.start() - 24):m.start()]):
            continue
        return m.group(1)
    return ""


def _file_sha256(p: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except (OSError, ValueError):           # B36 D-29: NUL in the path ("embedded null character") -> no file
        return None
    return h.hexdigest()


def _is_unc(raw: str) -> bool:
    r"""`\\server\share`, `//host/...`, `\\?\UNC\...`, `\\.\...` (any mix of slashes): a network / device path. Decided
    from the text alone -- never resolved, stat-ed or opened (D-25: on Windows that is an SMB call to a host named by
    the model's text). A local long path `\\?\X:\` is not UNC."""
    return len(raw) >= 2 and raw[0] in "\\/" and raw[1] in "\\/"


def _lex(p) -> str:
    """Lexical absolute form, no file-system access: normpath (.. collapsed) + the OS case rule."""
    return os.path.normcase(os.path.normpath(str(p)))


def _lex_under(c: str, roots: list) -> bool:
    for r in roots:
        if c == r or c.startswith(r if r.endswith(os.sep) else r + os.sep):
            return True
    return False


# reason of an unconfirmed claim with several candidates: the most specific evidence wins, never "the last candidate"
# (D-27). sha_mismatch = a real file under the roots was hashed; path_missing = a candidate passed the roots rule but
# no file; path_outside = refused by the roots rule -- also what a no-space FRAGMENT of a spaced path tends to hit.
REASON_PRIORITY = ("sha_mismatch", "path_missing", "path_outside")


def check(text: str, *, rids: Callable[[], set] = set, roots: Iterable[Path] = ()) -> Echo:
    """B35-ANTI-ECHO: a finished-action claim needs a KNOWN receipt id or a path + sha256 that matches the file now
    (the path must lie under one of `roots`). Unconfirmed -> Echo(confirmed=False): tag the text, no memory write.
    Order per candidate (fix6, D-25): UNC -> refused from the text; lexical roots check (no file system); only then
    resolve() + the roots check again (symlinks) + sha256. Evidence is searched in the first ANTI_ECHO_SCAN_MAX chars."""
    word = claim_word(text)
    if not word:
        return Echo()
    s = str(text)
    cut = len(s) > ANTI_ECHO_SCAN_MAX
    head = s[:ANTI_ECHO_SCAN_MAX]
    ids = _RID.findall(head)
    if ids:
        known = rids() or set()
        if any(i in known for i in ids):
            return Echo(word, True, "receipt")
        return Echo(word, False, "unknown_receipt", cut)
    pairs = path_sha_pairs(head)
    if not pairs:
        return Echo(word, False, "no_evidence", cut)
    roots = list(roots)
    lex_roots = [_lex(os.path.abspath(str(r))) for r in roots]
    real_roots = None                     # resolved lazily: a text with only UNC / outside paths touches no file
    seen = set()
    for raw, sha, quoted in pairs:
        raw = raw if quoted else raw.rstrip(".,;:")
        if _is_unc(raw) and not re.match(r"\\\\\?\\[A-Za-z]:\\", raw):
            seen.add("path_outside")
            continue
        if raw.startswith("\\\\?\\"):
            raw = raw[4:]                 # \\?\X:\... is the local X:\...
        p = Path(raw)
        if p.is_absolute() or not roots:
            cands = [p] if p.is_absolute() else []
        else:
            cands = [Path(r) / p for r in lex_roots]
        for c in cands:
            if roots:
                if not _lex_under(_lex(c), lex_roots):
                    if real_roots is None:
                        real_roots = [Path(r).resolve() for r in roots]
                    if not _lex_under(_lex(c), [_lex(r) for r in real_roots]):
                        seen.add("path_outside")
                        continue
                if real_roots is None:
                    real_roots = [Path(r).resolve() for r in roots]
            try:
                rc = c.resolve()
            except (OSError, ValueError):     # B36 D-29: NUL in the path -> ValueError, never out of check()
                seen.add("path_missing")
                continue
            if roots and not any(rc == r or r in rc.parents for r in real_roots):
                seen.add("path_outside")
                continue
            got = _file_sha256(rc)
            if got is None:
                seen.add("path_missing")
                continue
            if got == sha.lower():
                return Echo(word, True, "path_sha256")
            seen.add("sha_mismatch")
    reason = next((r for r in REASON_PRIORITY if r in seen), "path_missing")
    return Echo(word, False, reason, cut)


def tag(text: str, echo: Echo) -> str:
    if echo.confirmed:
        return text
    more = f" (проверены первые {ANTI_ECHO_SCAN_MAX} символов)" if echo.truncated else ""
    return f"⚠️ {T_UNCONFIRMED}: «{echo.claim}» без квитанции или пути+sha256{more}\n{text}"
