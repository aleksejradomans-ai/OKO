"""sigma_live.py -- B33 v2 C1 (B32r H1; B32d O-M6; B32e E-L2): ОДНА точка записи в ТВ под шлюзом Σ.

Флаг боевого режима -- тот же, что у шлюза (sigma_gate.LIVE_ENV / tv_bot_handler._live_flag): OKO_SIGMA_LIVE=1 в
окружении процесса. В боевом режиме писать в ТВ можно только через tv_bot_handler._execute (вердикт Σ).

Точки записи в ТВ мимо шлюза и их отказ (B33 v2 попытка 2, ревизор G4 -- полный список по коду):
  клиент ТВ ТОЛЬКО через tv_client() (обёртка Guarded):
    /cam calib auto        -- bot._calib_auto, camera_watcher.calibrate_auto (refusal в начале);
    повтор пробуждения     -- bot._wol_again;
    мост подсветки         -- amb_music.start (отказ запуска), amb_music.run (процесс моста);
    мост звука             -- audio_bridge.run_bridge / run_soundcard;
    CLI                    -- tv_control.main, tools/cam_latency.py, tools/amb_off_probe.py;
  сырой HTTP / WoL без клиента -- refusal() первой строкой main(), модули не импортируются никем, кроме тестов:
    src/tv_probe.py (POST input/key, screenstate, ambilight, power, DIAL), src/tv_snapshot.py (POST power,
    currentconfiguration, audio/volume), src/tv_pair.py (POST pair/request, pair/grant), tools/tv_wol_probe.py (UDP WoL).
  Транспорт шлюза (tv_control.TVClient, tv_control.send_wol) -- сам путь шлюза, не точка обхода.
Сторож по AST (src/test_b33v2_sigma_single_point.py): клиент ТВ создаётся только в шлюзе, в tv_client и в
диагностике чтения tools/oko_selfcheck.py::c_tv; модуль с сырой записью в ТВ (вызов post / put / request / sendto /
urlopen при признаке ТВ: порт 1925 / 1926, /6/, input/key, ambilight, screenstate, магический пакет, HTTPDigestAuth)
-- только из списка, с refusal() первой строкой main() и без импортов из рабочего кода.

Ревизор G5: клиент из tv_client() -- обёртка Guarded: флаг проверяется перед КАЖДЫМ вызовом клиента, а не только при
создании. Долгий процесс (мосты) передаёт env_file: тогда флаг -- ИЛИ окружения процесса, ИЛИ строки
OKO_SIGMA_LIVE=1 в этом файле (.env перечитывается по изменению mtime / размера; ошибка чтения -- боевой режим,
fail-closed). Включили боевой Σ в .env во время работы моста -- следующая запись не уходит (BypassRefused).
Без боевого режима -- прежнее поведение. Только стандартная библиотека; ничего не делает при импорте.

B34 A3 (audit B33a M1 + addendum 1 "untrusted courier, checkpoint at the object"): at OKO_SIGMA_LIVE=1 the TV client
itself (tv_control.TVClient._request, before any bytes) calls check_write(): every write needs the one-shot pass the
gate (sigma_gate) issued for exactly this command and write kind; the courier only carries it (carry()). No pass,
forged, reused, expired or for another command -> BypassRefused. A client built by an alias import, importlib or
getattr reaches the same _request and is refused there."""
from __future__ import annotations

import contextlib
import contextvars
import logging
import os
from typing import Any, Callable, Optional

LIVE_ENV = "OKO_SIGMA_LIVE"
BYPASS_TEXT = "⏸ боевой Σ: действие мимо шлюза запрещено ({path}). Ничего не отправлено."
logger = logging.getLogger("oko.sigma_live")


class BypassRefused(PermissionError):
    """Боевой режим Σ: запись в ТВ мимо шлюза. text -- готовый ответ человеку."""

    def __init__(self, path: str):
        self.path = path
        self.text = BYPASS_TEXT.format(path=path)
        super().__init__(self.text)


def live() -> bool:
    """OKO_SIGMA_LIVE=1 (то же правило, что sigma_gate.live_enabled; модуль шлюза для чтения флага не нужен)."""
    return os.getenv(LIVE_ENV, "").strip() == "1"


def refusal(path: str) -> Optional[str]:
    """Текст отказа, если боевой режим включён (и строка WARNING в лог: только имя пути); иначе None."""
    if not live():
        return None
    logger.warning("[SIGMA_LIVE] запись в ТВ мимо шлюза отклонена: %s", path)
    try:
        import layer_events
        layer_events.record("L3", "catch", "SIGMA_HALT")
    except Exception as e:  # noqa: BLE001 - телеметрия не влияет на отказ, но сбой виден в логе
        logger.warning("[SIGMA_LIVE] telemetry SIGMA_HALT not recorded: %s", type(e).__name__)
    return BYPASS_TEXT.format(path=path)


_PASS: contextvars.ContextVar = contextvars.ContextVar("oko_sigma_pass", default=None)
# B34 attempt 2 (review L5): reads are an explicit allowlist of (method, path) without a payload; all else is a write
READS = frozenset({("GET", p) for p in ("powerstate", "audio/volume", "activities/current", "applications",
                                        "activities/tv", "ambilight/power", "ambilight/currentconfiguration",
                                        "ambilight/supportedstyles", "ambilight/mode", "ambilight/topology",
                                        "ambilight/cached", "ambilight/lounge", "ambilight/processed", "system",
                                        "context")})
# B34b M-1: POST menuitems/settings/current is NOT a read any more (a write-capable verb); it needs a pass naming
# ("settings_read", node) and the exact body {"nodes": [{"nodeid": node}]}.


@contextlib.contextmanager
def carry(ticket):
    """B34 A3: the courier (tv_bot_handler._execute) carries the sealed pass of the gate for one command."""
    tok = _PASS.set(ticket)
    try:
        yield
    finally:
        _PASS.reset(tok)


def is_read(method: str, path: str, payload) -> bool:
    m, p = str(method).upper(), str(path).lstrip("/")
    return (m, p) in READS and m == "GET" and payload is None


def _int(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


_NODE_KEYS = ("nodeid",)
SETTING_VALUE_KEYS = frozenset({"Nodeid", "Controllable", "Available", "data", "string_id", "context", "type"})


def _same(a, b) -> bool:
    """Exact structural equality: same types at every level (bool is not int, an int subclass is not int), same keys."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return set(a) == set(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def request_specs(method: str, path: str, payload, last_reads: dict = None) -> tuple:
    """What a write request REALLY writes, as ONE spec tuple of sigma_gate.write_specs, from the WHOLE payload.
    B34 attempt 3 + B34b M-1: the path must be exactly the API path (no slash / query / dot forms), the method POST, and
    the payload EXACTLY the canonical body: audio/volume {"muted": False, "current": <int>}; menuitems/settings/update =
    sigma_gate.setting_payload(node, value) of a PINNED node (exact key sets and types at every level, fixed item fields,
    one node); menuitems/settings/current {"nodes": [{"nodeid": <int>}]} -> ("settings_read", node). The client's own
    reads (last_reads) are not used. Anything else -> (('other', path),) = no pass fits."""
    p = str(path)
    other = (("other", p.lstrip("/")),)
    if str(method).upper() != "POST" or type(payload) is not dict or p.startswith("/") and p.lstrip("/") != p[1:]:
        return other
    p = p[1:] if p.startswith("/") else p
    if p == "audio/volume":
        if set(payload) == {"muted", "current"} and payload["muted"] is False and type(payload["current"]) is int:
            return (("volume", payload["current"]),)
        return other
    if p == "menuitems/settings/current":
        nodes = payload.get("nodes")
        if set(payload) == {"nodes"} and type(nodes) is list and len(nodes) == 1 and type(nodes[0]) is dict \
                and set(nodes[0]) == {"nodeid"} and type(nodes[0]["nodeid"]) is int:
            return (("settings_read", nodes[0]["nodeid"]),)
        return other
    if p == "menuitems/settings/update":
        try:
            import sigma_gate
            v = payload["values"][0]["value"]
            node, val = v["Nodeid"], v["data"]["value"]
        except (KeyError, IndexError, TypeError, ImportError):
            return other
        if type(node) is not int or type(val) is not int:
            return other
        want = sigma_gate.setting_payload(node, val)
        if want is None or not _same(payload, want):
            return other
        return (("setting", node, val),)
    return other


def check_write(method: str, path: str, payload=None, last_reads: dict = None) -> None:
    """B34 A3, called by tv_control.TVClient._request before ANY bytes: OKO_SIGMA_LIVE=1 and anything but an
    allowlisted read -> the gate must accept the carried pass for EXACTLY this write (kind + value); else BypassRefused."""
    if not live():
        return
    if is_read(method, path, payload):
        return
    try:
        import sigma_gate
        (spec,) = request_specs(method, path, payload)
        why = sigma_gate.consume_pass(_PASS.get(), spec)
    except ImportError:
        why = "sigma_module_missing"
    if why:
        refusal(f"TV write {path}: {why}")
        raise BypassRefused(f"TV write {path}: {why}")


def check_wake() -> None:
    """B34 attempt 3 (stall rule): Wake-on-LAN at OKO_SIGMA_LIVE=1 only through the gate -- the carried pass must name
    ('wake',). The gate maps no command to a wake today (Q6/Q10: power stays refused at live), so it is refused;
    tv_control.wol_packet asks the same check, so the packet helper cannot be used around send_wol."""
    if not live():
        return
    try:
        import sigma_gate
        why = sigma_gate.consume_pass(_PASS.get(), ("wake",))
    except ImportError:
        why = "sigma_module_missing"
    if why:
        refusal("wake on LAN")
        raise BypassRefused(f"wake on LAN: {why}")


_FILE_CACHE: dict = {}


def file_flag(env_file) -> bool:
    """OKO_SIGMA_LIVE=1 в файле .env (последнее присваивание). Нет файла -- False; не читается -- True (fail-closed).
    B41 (selfrun B41, класс C-4): решение о флаге никогда не берётся из кэша, ключ которого не покрывает содержимое --
    файл читается при каждом вызове, кэшируется только разбор, ключ = (путь, sha256 байтов). Правка того же размера в
    пределах разрешения mtime (две записи за один тик NTFS) больше не даёт старого ответа."""
    import hashlib
    from pathlib import Path
    f = Path(env_file)
    try:
        raw = f.read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    key = (str(f), hashlib.sha256(raw).hexdigest())
    if key in _FILE_CACHE:
        return _FILE_CACHE[key]
    text = raw.decode("utf-8-sig", errors="replace")
    val = ""
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("export "):
            s = s[7:].lstrip()
        if s.startswith(LIVE_ENV) and s[len(LIVE_ENV):].lstrip().startswith("="):
            val = s.split("=", 1)[1].split(" #", 1)[0].strip().strip("'\"").strip()
    _FILE_CACHE.clear()
    _FILE_CACHE[key] = val == "1"
    return _FILE_CACHE[key]


def live_now(env_file=None) -> bool:
    """Флаг для долгого процесса: окружение ИЛИ файл env_file (если задан)."""
    return live() or (env_file is not None and file_flag(env_file))


# B41 K-3: the one private name a holder of the guarded client may use -- the transport call of the bridge
# (amb_music: tv._call(...) for ambilight/processed and ambilight/cached); it is wrapped by the flag check like any method.
GUARDED_PRIVATE = frozenset({"_call"})


class Guarded:
    """Клиент ТВ пути мимо шлюза: перед КАЖДЫМ вызовом метода -- проверка боевого режима (ревизор G5)."""

    __slots__ = ("_client", "_path", "_env_file")   # B41 K-3: no __dict__; the slots are closed below

    def __getattribute__(self, name: str):
        if name in ("_client", "_path", "_env_file", "__dict__"):    # B41 K-3: the raw client is not handed out
            raise AttributeError(f"{name}: not available through the guarded TV client")
        return object.__getattribute__(self, name)

    def __init__(self, client: Any, path: str, env_file=None):
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_path", path)
        object.__setattr__(self, "_env_file", env_file)

    def __getattr__(self, name: str):
        if name.startswith("_") and name not in GUARDED_PRIVATE:   # B41 K-3: no internals (session, pair, finder)
            raise AttributeError(f"{name}: not available through the guarded TV client")
        attr = getattr(object.__getattribute__(self, "_client"), name)
        if not callable(attr):
            return attr
        path, env_file = object.__getattribute__(self, "_path"), object.__getattribute__(self, "_env_file")

        def call(*a, **k):
            if live_now(env_file):
                if refusal(path) is None:                 # флаг только в файле: та же строка лога
                    logger.warning("[SIGMA_LIVE] запись в ТВ мимо шлюза отклонена (флаг в файле .env): %s", path)
                raise BypassRefused(path)
            return attr(*a, **k)
        return call


def tv_client(path: str, factory: Optional[Callable[[], Any]] = None, env_file=None) -> Any:
    """Клиент ТВ для пути мимо шлюза. Боевой режим -> BypassRefused ДО создания клиента (0 записей); иначе --
    обёртка Guarded (проверка перед каждым вызовом; env_file -- для долгих процессов, см. live_now)."""
    if refusal(path) is not None or (env_file is not None and file_flag(env_file)):
        raise BypassRefused(path)
    if factory is None:
        from tv_control import TVClient
        factory = TVClient.from_env
    return Guarded(factory(), path, env_file)
