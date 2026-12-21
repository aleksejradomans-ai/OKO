"""daily_report.py -- B35 part 8 (addendum2 R1-R7 "Отчёт за сутки"; addendum3 sec 2 Garmin evening misfire).

ONE entry build_daily_report() (no user arguments; keyword-only test seams). Deterministic, no LLM. Sources are
adapters "number or нет данных": services (sc query, read-only), Ollama /api/version + /api/ps (ollama_probe, only
127.0.0.1:11434), the bot log (config.OKO_LOG_FILE, read-only, own window; the sleep_digest cursor in ops.db is never
touched), GPU now (nvidia-smi, 3 s timeout with kill) + GPU peak (gpu_sample rows in ops.db, numbers only).
Imports no tv_*, camera_*, lamps, Garmin; turns nothing on or off. Network: 127.0.0.1:11434 here, Telegram in the bot.

Honest zeros (R4): "0" only when the log covers the WHOLE 24 h window; missing / unreadable / unparsable log ->
"нет данных"; log starting inside the window -> "частично (с HH:MM <zone>)" (no zeros, only "не менее N").
Text goes through the shared receipt builder (receipts.build kind "report"): whitelist, zone labels, no paths / ids /
exception texts (R7 / CAP C-1).

Shared misfire helper (R5 + Garmin evening): Marker(job) keeps last_sent_date / last_sent_utc of that job in
data/daily_report_state.json (atomic temp -> flush + fsync -> os.replace), written ONLY after Telegram answered ok;
run_due() is called at bot start and every 5 min (APScheduler run_daily is not the source of truth); after 21:00 in
the Operator zone and not sent today -> ONE message ("опоздала ..." when late, "пропущено N дней" when days were
missed, no backfill). Each job has its own entry ("daily_report", "garmin_evening")."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import hud_state as hs
import ollama_probe
import receipts as rc
import sleep_digest as sd

logger = logging.getLogger("oko.daily_report")

BTN_REPORT = "📋 Отчёт за сутки"
CB_REPORT = "dr:report"
CB_PREFIX = "dr:"
JOBS = ("daily_report", "garmin_evening")
HOUR, MINUTE = 21, 0
CHECK_INTERVAL_S = 5 * 60
LATE_AFTER_S = 15 * 60          # sent later than 21:15 local = "опоздала"
CACHE_S = 5 * 60               # R3: repeat within 5 min -> the same built report, no rebuild
BURST_S = 60.0                 # R3: queued identical presses within 60 s -> one message
OLD_PRESS_S = 10 * 60          # R3: press older than 10 min -> "запрос от HH:MM <zone>"
WINDOW_S = 24 * 3600
GPU_TIMEOUT_S = 3.0
# fix3, Operator 02.12 17:03: the discrete GPU (laptop card) is OUT of the stand (display on the AMD iGPU).
# OKO_GPU_EXPECTED unset / "" / "0" (default) = GPU out of the contour: no nvidia-smi / error / timeout / no devices =
# the NORMAL state of the stand -- the line says so, "gpu" is NOT a no_data field, the code is not lowered; the
# journal still records the fact (gpu=no_data_expected), never "ok by GPU". "1" = GPU expected: the old rule (no data
# -> "gpu" in no_data -> partial). Any other value is treated as "1" (the stricter rule, never a silent pass).
GPU_EXPECTED_ENV = "OKO_GPU_EXPECTED"
T_GPU_OUT = "нет данных (штатно: ГП вне контура)"


def gpu_expected(env: Optional[dict] = None) -> bool:
    v = str((os.environ if env is None else env).get(GPU_EXPECTED_ENV, "") or "").strip()
    return v not in ("", "0")
GPU_SAMPLES_24H = 288
BUILDER_VERSION = 1
LOG_MAX_BYTES = 64 * 1024 * 1024
EXPECTED_SERVICES = ("OkoBot", "OkoWatcher", "ollama")
NO_DATA = "нет данных"
T_TAIL_REFUSED = "📋 Отчёт за сутки -- только кнопкой, без дополнений. Ничего не выполнено."

_SVC_NAME_RE = re.compile(r"^SERVICE_NAME:\s*(\S+)\s*$", re.MULTILINE)
_SVC_OK_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_MODEL_OK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_ROUTED_RE = re.compile(r"^Response routed to \S+: len=\d+ sha16=[0-9a-f]{16}(?: elapsed_ms=(\d{1,9}))?")
_BOOT_RE = re.compile(r"^\[BOOT\] pid=\d+ sha=")


# ============================================================================================ adapters
def _sc_all(run: Optional[Callable] = None) -> Optional[str]:
    if run is None:
        if sys.platform != "win32":
            return None

        def run(cmd):
            cp = subprocess.run(cmd, capture_output=True, timeout=5, shell=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return cp.stdout.decode("cp866", errors="replace")
    try:
        return run(["sc", "query", "type=", "service", "state=", "all"])
    except Exception:  # noqa: BLE001
        return None


def services(run: Optional[Callable] = None) -> Optional[dict]:
    """{name: state} for every service Oko* + ollama (enumerated: a new OkoXxx shows up without a code change);
    expected but missing -> "нет службы". None = no data (not Windows / sc failed)."""
    out = _sc_all(run)
    if out is None:
        return None
    names = [n for n in _SVC_NAME_RE.findall(out) if (n.startswith("Oko") or n.lower() == "ollama") and _SVC_OK_RE.match(n)]
    res = {}
    for block in re.split(r"(?=^SERVICE_NAME:)", out, flags=re.MULTILINE):
        m = _SVC_NAME_RE.search(block)
        if m and m.group(1) in names:
            st = hs.parse_sc_query(block)
            res[m.group(1)] = "ok" if st == "RUNNING" else (st.lower() if st else NO_DATA)
    for e in EXPECTED_SERVICES:
        if not any(n.lower() == e.lower() for n in res):
            res[e] = "нет службы"
    return res


@dataclass
class LogStats:
    state: str                  # full | partial | none
    since: Optional[float] = None
    llm_timeout: int = 0
    cb_open: int = 0
    permission: int = 0
    restarts: int = 0
    requests: int = 0
    elapsed: list = field(default_factory=list)


def log_stats(path: Optional[Path], now: float, window_s: float = WINDOW_S) -> LogStats:
    """Own read of the bot log (read-only, no cursor). Coverage: first parsable line <= window start -> full."""
    if path is None:
        return LogStats("none")
    try:
        p = Path(path)
        size = p.stat().st_size
        with open(p, "rb") as f:
            if size > LOG_MAX_BYTES:
                f.seek(size - LOG_MAX_BYTES)
                f.readline()
            raw = f.read()
    except OSError:                     # missing, no rights, locked
        return LogStats("none")
    start = now - window_s
    first = None
    st = LogStats("none")
    for line in raw.decode("utf-8", errors="replace").splitlines():
        parsed = sd.parse_line(line)
        if parsed is None:
            continue
        ts, _lvl, _lg, msg = parsed
        if first is None:
            first = ts
        if ts < start or ts > now + 60:
            continue
        st.llm_timeout += sum(1 for c in sd._ERR_RE.findall(msg) if c == "LLM_TIMEOUT")
        st.permission += sum(1 for c in sd._ERR_RE.findall(msg) if c == "PERMISSION_DENIED")
        st.cb_open += sum(1 for g in hs._GATE_RE.findall(msg) if g == "OPEN")
        if _BOOT_RE.match(msg):
            st.restarts += 1
        m = _ROUTED_RE.match(msg)
        if m:
            st.requests += 1
            if m.group(1) is not None:
                st.elapsed.append(int(m.group(1)))
    if first is None:
        return LogStats("none")
    st.state = "full" if first <= start else "partial"
    st.since = None if st.state == "full" else first
    return st


def gpu_query(timeout: float = GPU_TIMEOUT_S, which: Callable = shutil.which, launcher: tuple = ()) -> Optional[dict]:
    """nvidia-smi once: path via shutil.which, no shell, timeout 3 s with kill (subprocess.run kills on timeout).
    No binary / timeout / empty / unparsable -> None.
    `launcher` (fix3 D-19): argv prefix put before the resolved path; production passes nothing (the binary itself
    is argv[0]). Tests pass (sys.executable, "-I") so one fake nvidia-smi (a .py file) runs as a single real child
    process on Windows and POSIX alike -- no shell shim, no .cmd wrapper (a .cmd would leave a grandchild that
    holds the pipes after the timeout kill)."""
    exe = which("nvidia-smi")
    if not exe:
        return None
    try:
        cp = subprocess.run([*launcher, exe, "--query-gpu=memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"],
                            capture_output=True, timeout=timeout, shell=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (subprocess.TimeoutExpired, OSError):
        return None
    line = cp.stdout.decode("ascii", errors="replace").strip().splitlines()[:1]
    if cp.returncode != 0 or not line:
        return None
    parts = [x.strip() for x in line[0].split(",")]
    try:
        used, total, temp = float(parts[0]), float(parts[1]), float(parts[2])
    except (ValueError, IndexError):
        return None
    if not (0 <= used <= total <= 1e6 and -50 < temp < 150):
        return None
    return {"used_mb": used, "total_mb": total, "temp_c": temp}


GPU_DDL = "CREATE TABLE IF NOT EXISTS gpu_sample (ts REAL NOT NULL, used_mb REAL NOT NULL, total_mb REAL NOT NULL, " \
          "temp_c REAL NOT NULL)"


def record_gpu(ops_path: Path, sample: Optional[dict], now: Optional[float] = None) -> bool:
    """Sampler row (numbers only) in ops.db; rows older than 48 h are dropped."""
    if not sample:
        return False
    now = time.time() if now is None else now
    try:
        c = sqlite3.connect(str(ops_path), timeout=2.0)
        try:
            c.execute(GPU_DDL)
            c.execute("INSERT INTO gpu_sample VALUES (?, ?, ?, ?)",
                      (now, float(sample["used_mb"]), float(sample["total_mb"]), float(sample["temp_c"])))
            c.execute("DELETE FROM gpu_sample WHERE ts < ?", (now - 2 * WINDOW_S,))
            c.commit()
        finally:
            c.close()
        return True
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError):
        return False


def gpu_peak(ops_path: Path, now: float) -> Optional[tuple]:
    """-> (peak used MB, samples in the 24 h window) read-only; None = no table / no file."""
    p = Path(ops_path)
    if not p.is_file():
        return None
    try:
        c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
        try:
            r = c.execute("SELECT MAX(used_mb), COUNT(*) FROM gpu_sample WHERE ts >= ? AND ts <= ?",
                          (now - WINDOW_S, now + 60)).fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        return None
    if not r or not r[1]:
        return None
    return float(r[0]), int(r[1])


def code_sha7(repo: Optional[Path] = None) -> Optional[str]:
    """Commit of the running code from .git files (read-only, no subprocess, no network)."""
    g = Path(repo or Path(__file__).resolve().parent.parent) / ".git"
    try:
        head = (g / "HEAD").read_text(encoding="ascii").strip()
        if head.startswith("ref: "):
            ref = head[5:].strip()
            rf = g / ref
            if rf.is_file():
                sha = rf.read_text(encoding="ascii").strip()
            else:
                sha = ""
                for line in (g / "packed-refs").read_text(encoding="ascii").splitlines():
                    if line.endswith(" " + ref):
                        sha = line.split()[0]
        else:
            sha = head
    except (OSError, UnicodeDecodeError):
        return None
    return sha[:7] if re.match(r"^[0-9a-f]{40}$", sha) else None


# ============================================================================================ the report
@dataclass
class Sources:
    log_path: Optional[Path] = None
    ops_path: Optional[Path] = None
    sc_run: Optional[Callable] = None
    ollama_fetch: Optional[Callable] = None
    gpu: Callable = gpu_query
    repo: Optional[Path] = None
    gpu_expected: Optional[bool] = None       # fix3: None = OKO_GPU_EXPECTED from the environment (default 0)


def default_sources() -> Sources:
    import config
    return Sources(log_path=getattr(config, "OKO_LOG_FILE", None), ops_path=getattr(config, "OPS_DB_PATH", None))


@dataclass
class Report:
    text: str
    code: str                     # ok | partial | internal
    no_data: list
    built_at: float
    gpu: str = "-"                # fix3: data | no_data (expected GPU, counted) | no_data_expected (GPU out, normal)


def _gb(mb: float) -> str:
    return f"{mb / 1024:.1f} GB"


def build_daily_report(*, now: Optional[float] = None, src: Optional[Sources] = None, zone: Optional[rc.Zone] = None,
                       trigger: str = "кнопка", labels: tuple = ()) -> Report:
    """The ONE entry: no user arguments (keyword-only seams for the tests / the timer label)."""
    now = time.time() if now is None else now
    src = src or default_sources()
    zone = rc.operator_zone() if zone is None else zone
    when = dt.datetime.fromtimestamp(now, dt.timezone.utc)
    no_data = []

    def hm(ts):
        return rc.hm(dt.datetime.fromtimestamp(ts, dt.timezone.utc), zone)

    svc = services(src.sc_run)
    if svc is None:
        s_services = NO_DATA
        no_data.append("services")
    else:
        s_services = " · ".join(f"{n} {svc[n]}" for n in sorted(svc, key=str.lower))
    ver = ollama_probe.version(fetch=src.ollama_fetch)
    models = ollama_probe.loaded(fetch=src.ollama_fetch) if ver is not None else None
    if ver is None or models is None:
        s_model = f"{NO_DATA} · Ollama {NO_DATA}"
        no_data.append("model")
    else:
        names = [n for n, _v in models if _MODEL_OK_RE.match(n)] or (["имя скрыто"] if models else [])
        s_model = (", ".join(names) if names else "модель выгружена") + f" · Ollama {ver if _MODEL_OK_RE.match(ver) else NO_DATA}"
    ls = log_stats(src.log_path, now)
    if ls.state == "none":
        s_faults, s_requests = NO_DATA, NO_DATA
        no_data += ["faults", "requests"]
    else:
        counts = [("LLM_TIMEOUT", ls.llm_timeout), ("CB OPEN", ls.cb_open), ("PERMISSION", ls.permission),
                  ("рестарты", ls.restarts)]
        times = ""
        if ls.elapsed:
            times = f" · ответ ср. {sum(ls.elapsed) / len(ls.elapsed) / 1000:.1f} s / макс {max(ls.elapsed) / 1000:.0f} s"
        if ls.state == "full":
            s_faults = " · ".join(f"{k} {v}" for k, v in counts)
            s_requests = f"{ls.requests}{times}"
        else:
            part = f"частично (с {hm(ls.since)})"
            nz = [f"{k} не менее {v}" for k, v in counts if v]
            s_faults = part + (": " + " · ".join(nz) if nz else "")
            s_requests = part + (f": не менее {ls.requests}{times}" if ls.requests else "")
            no_data.append("window")
    g = src.gpu() if src.gpu else None
    peak = gpu_peak(src.ops_path, now) if src.ops_path else None
    expect_gpu = gpu_expected() if src.gpu_expected is None else bool(src.gpu_expected)
    if g is None and peak is None and expect_gpu:
        s_gpu = NO_DATA
        no_data.append("gpu")
        gpu_state = "no_data"
    elif g is None and peak is None:
        s_gpu = T_GPU_OUT                      # fix3 (Operator 02.12 17:03): normal state of the stand, not a fault
        gpu_state = "no_data_expected"
    else:
        gpu_state = "data"
        bits = [f"сейчас {_gb(g['used_mb'])} / {_gb(g['total_mb'])}" if g else f"сейчас {NO_DATA}"]
        bits.append(f"пик {_gb(peak[0])} (по {peak[1]} из {GPU_SAMPLES_24H} замеров)" if peak else f"пик {NO_DATA}")
        if g:
            bits.append(f"{g['temp_c']:.0f} C")
        s_gpu = " · ".join(bits)
    sha = code_sha7(src.repo)
    s_footer = f"oko-live {sha or NO_DATA} · сборщик {BUILDER_VERSION} · LLM: не участвовал"
    code = "ok" if not no_data else "partial"
    head = f"Око · отчёт за сутки · {rc.show(when, zone, '%d.%m %H:%M')}"
    fields = {"services": s_services, "model": s_model, "faults": s_faults, "gpu": s_gpu, "requests": s_requests,
              "footer": s_footer, "code": code}
    lines = [head.replace("{", "(").replace("}", ")")] + [x.replace("{", "(").replace("}", ")") for x in labels] + [
        "Службы: {services}", "Модель: {model}", "Сбои 24ч: {faults}", "GPU: {gpu}", "Запросы: {requests}", "{footer}"]
    try:
        text = rc.build("report", fields, when=when, zone=zone, lines=lines, time_label="собран")
    except rc.ReceiptError as e:
        logger.warning("[REPORT] assembly refused field=%s", e.args[0] if e.args else "-")
        text = rc.build("report", {"code": "internal"}, when=when, zone=zone,
                        lines=["Око · отчёт за сутки · не собран (внутренняя ошибка сборки)"], time_label="время")
        code = "internal"
    return Report(str(text), code, no_data, now, gpu_state)


# ============================================================================================ journal (sec 8)
def journal(trigger: str, rep: Report, *, initiated_by: str, tg_time=None, consent_db: Optional[Path] = None,
            job: str = "daily_report") -> Optional[str]:
    """One consent.db row + one signed line: trigger, Telegram + PC time, fields "нет данных", result code, LLM none."""
    import consent as cs
    db = Path(consent_db) if consent_db else cs.default_db()
    pc = dt.datetime.now(dt.timezone.utc)   # B44-2: recorded_at in UTC
    try:
        body = rc.journal_body("report", rep.code, initiated_by=initiated_by, checked_by_model="none",
                               confirmed_by_human="no",
                               fields={"job": job, "trigger": trigger, "no_data": ",".join(rep.no_data) or "-",
                                       "gpu": rep.gpu, "llm": "none"},
                               tg_time=tg_time)
        ts = (rc.as_utc(tg_time) if tg_time is not None else dt.datetime.now(dt.timezone.utc)).replace(tzinfo=None)
        r = cs.add({"ts": ts.isoformat(), "ts_exact": tg_time is not None, "source": "telegram",
                    "question_id": f"report.{job}.{trigger_code(trigger)}", "answer": 1 if rep.code == "ok" else 0,
                    "question_sha16": rc.body_sha16(body), "question_code": "report_" + rep.code, "task": None,
                    "origin": "live"}, db, now=pc)
        rc.append_journal(rc.journal_for(db), {**body, "entry_id": r["entry_id"]})
        return r["entry_id"]
    except Exception as e:  # noqa: BLE001 -- the report is delivered; a journal failure is logged by code only
        logger.warning("[REPORT] journal failed: %s", type(e).__name__)
        return None


def trigger_code(trigger: str) -> str:
    return {"кнопка": "button", "таймер": "timer", "опоздала": "late"}.get(trigger, "other")


# ============================================================================================ shared misfire helper
_STATE_LOCK = threading.Lock()


def state_path(base: Optional[Path] = None) -> Path:
    if base is None:
        import config
        base = config.BASE_DIR
    return Path(base) / "daily_report_state.json"


def _load(path: Path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write(path: Path, data: dict) -> None:
    """TS-5: temp in the same dir -> flush + fsync -> os.replace. A crash before replace leaves the old file intact."""
    path = Path(path)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


@dataclass
class Due:
    job: str
    date: str
    late: bool
    missed_days: int


class Marker:
    """Per-job marker (own entry in daily_report_state.json): last_sent_date (Operator-zone date) + last_sent_utc."""

    def __init__(self, job: str, path: Path, hour: int = HOUR, minute: int = MINUTE):
        if job not in JOBS:
            raise ValueError("job")
        self.job, self.path, self.hour, self.minute = job, Path(path), hour, minute

    def last(self) -> Optional[str]:
        e = _load(self.path).get(self.job)
        v = e.get("last_sent_date") if isinstance(e, dict) else None
        return v if isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", v) else None

    def due(self, now: float, zone: rc.Zone) -> Optional[Due]:
        """The most recent 21:00 (Operator zone) at or before now; due when its date is after last_sent_date.
        Lid closed 20:50, opened 07:00 next day -> yesterday's report, labelled late. First run without a marker:
        only today's 21:00 counts (no backfill of days before the block was installed)."""
        local = dt.datetime.fromtimestamp(now, dt.timezone.utc).astimezone(zone.tz)
        fire = local.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        last = self.last()
        if local < fire:
            if last is None:
                return None
            fire -= dt.timedelta(days=1)
        fdate = fire.date()
        missed = 0
        if last is not None:
            try:
                gap = (fdate - dt.date.fromisoformat(last)).days
            except ValueError:
                gap = 1
            if gap <= 0:              # already sent for this date (also after a zone switch): never twice
                return None
            missed = max(0, gap - 1)
        late = (local - fire).total_seconds() > LATE_AFTER_S
        return Due(self.job, fdate.isoformat(), late, missed)

    def mark(self, d: Due, now: float) -> None:
        with _STATE_LOCK:
            data = _load(self.path)
            data[self.job] = {"last_sent_date": d.date,
                              "last_sent_utc": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat()}
            _atomic_write(self.path, data)


def due_labels(d: Due, since: Optional[float], zone: rc.Zone) -> list:
    out = []
    if d.late:
        when = rc.hm(dt.datetime.fromtimestamp(since, dt.timezone.utc), zone) if since else "время неизвестно"
        out.append(f"опоздала: ПК спал / был выключен с {when}")
    if d.missed_days:
        out.append(f"пропущено {d.missed_days} дн.")
    return out


async def run_due(job: str, marker: Marker, build: Callable[[list], "object"], send: Callable, *, now: Optional[float]
                  = None, since: Optional[float] = None, zone: Optional[rc.Zone] = None) -> Optional[str]:
    """ONE code path for both jobs. build(labels) -> text (sync, runs in a thread); send(text) -> awaitable truthy only
    when Telegram answered ok. Marker written only after ok; failure -> no marker, retried at the next check."""
    now = time.time() if now is None else now
    zone = rc.operator_zone() if zone is None else zone
    d = marker.due(now, zone)
    if d is None:
        return None
    labels = due_labels(d, since, zone)
    text = await asyncio.to_thread(build, labels)
    ok = False
    try:
        ok = bool(await send(text))
    except Exception as e:  # noqa: BLE001
        logger.warning("[DAILY] %s send failed: %s", job, type(e).__name__)
    if not ok:
        logger.warning("[DAILY] %s not sent, marker kept (retry at next check)", job)
        return "send_failed"
    try:
        marker.mark(d, now)
    except OSError as e:
        logger.warning("[DAILY] %s marker not written: %s", job, type(e).__name__)
    logger.info("[DAILY] %s sent date=%s late=%d missed=%d", job, d.date, int(d.late), d.missed_days)
    return "late" if d.late else "sent"


# ============================================================================================ press gate (R1-R3)
class PressGate:
    """Owner only (R2), idempotent (R3): presses within 60 s -> one message; within 5 min -> the same built report."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.last_sent: Optional[float] = None
        self.cached: Optional[Report] = None
        self._lock = asyncio.Lock() if sys.version_info >= (3, 10) else None

    @staticmethod
    def owner_ok(user_id, chat_id, chat_type, owner: Optional[int]) -> bool:
        return (type(owner) is int and owner > 0 and user_id == owner and chat_type == "private" and chat_id == owner)

    async def handle(self, *, user_id, chat_id, chat_type, owner, msg_date, build: Callable, send: Callable,
                     zone: Optional[rc.Zone] = None, now_wall: Optional[float] = None) -> str:
        if not self.owner_ok(user_id, chat_id, chat_type, owner):
            return "refused"
        async with self._lock:
            t = self.clock()
            if self.last_sent is not None and t - self.last_sent < BURST_S:
                return "coalesced"
            zone = rc.operator_zone() if zone is None else zone
            now_wall = time.time() if now_wall is None else now_wall
            labels = []
            md = rc.as_utc(msg_date) if msg_date is not None else None
            if md is not None and now_wall - md.timestamp() > OLD_PRESS_S:
                labels.append(f"запрос от {rc.hm(md, zone)}")
            if self.cached is not None and t - self.cached.built_at < CACHE_S and not labels:
                rep, how = self.cached, "cached"
            else:
                rep = await asyncio.to_thread(build, labels)
                rep.built_at = t
                self.cached, how = rep, "built"
            ok = bool(await send(rep.text))
            if ok:
                self.last_sent = t
            return how if ok else "send_failed"
