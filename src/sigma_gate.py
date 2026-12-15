"""sigma_gate.py -- подключение ядра Σ к исполнению команд ТВ (фаза 3, этап 3d).

Решения Оператора 16.11: 14:51 (fail-safe), 16:16 (λ_0), 18:21 (заморозка D при A_t = 1), 20:23 (Active Probing); реестр проверок
(R-01, R-09, защёлка A_t, длина серии, заморозка D при A_t = 1).

ГДЕ ВЫЗЫВАЕТСЯ. Единственная точка, через которую уходит ЛЮБАЯ команда ТВ, -- tv_bot_handler._execute (B33 v2:
пути мимо шлюза -- /cam calib auto, мост подсветки, audio_bridge, повтор пробуждения, CLI -- берут клиента только через
sigma_live.tv_client и при OKO_SIGMA_LIVE=1 не пишут ничего; сторож src/test_b33v2_sigma_single_point.py): туда
приходят и маршрут router.run_tv (свободный текст / голос), и /tv, и связки bind. Вызов только из router.run_tv
оставил бы /tv и bind без Σ (bot.py зовёт tv_bot_handler.handle напрямую), поэтому шлюз стоит перед отправкой
в _execute; router.py не меняется (шлюз в одной точке исполнения, а не в маршрутизаторе).

РЕЖИМЫ (флаг окружения службы OKO_SIGMA_LIVE, читается из os.environ; .env не правится):
  OKO_SIGMA_LIVE != "1" (по умолчанию, ТЕНЕВОЙ режим, решение 15:36 п.2): вердикт Σ считается и пишется в журнал
      (поля sigma / sigma_p / sigma_why / a_t / sigma_live строки outcome), команда исполняется ПО-СТАРОМУ:
      тот же ответ, те же вызовы ТВ. Active Probing в теневом режиме не читает ТВ (лишние вызовы изменили бы
      поведение); тревогу ведут исходы самих команд. Любой сбой шлюза глушится.
  OKO_SIGMA_LIVE == "1" (боевой, только после решения Оператора по Θ_intent / Θ_margin / Θ_goal):
      HALT / CLARIFY / OBSERVE -> команда не отправляется; A_t = 1 -> Active Probing: ни одной команды записи,
      только контрольное чтение признака в пределах R_t; удачное (d_∞ ≤ ε_norm) -> событие δ = 0, неудачное /
      расхождение / сбой чтения -> δ = 1 (решение 20:23).

СОБЫТИЯ ИНТЕГРАТОРА (event_id = seq журнала, строго растущий, п.5):
  исход команды FAIL -> δ = 1; PASS (verified) и WARN «предел» -> δ = 0; слепая команда (WARN blind) и
  изолированный признак volume (изолированный volume) -> события нет (сверки нет). Событие команды k учитывается
  guarded_decide_event ПЕРЕД командой k+1 (одно событие -- один импульс, дубль -> DUPLICATE_EVENT, R-09);
  событие readback Active Probing -- сразу.

СОСТОЯНИЕ СЛУЖБЫ (локально): JSON рядом с журналом -- <папка журнала>\\sigma_state.json (logs\\ gitignored) или
OKO_SIGMA_STATE_PATH. Хранит: A_t-автомат (DissonanceIntegrator.to_state), последний seq, отложенное событие,
счётчики переходов n(x', a, y) и остатков m(r) (п.5, теневой режим), последнее наблюдение признака, счётчики
метрики gate A. Восстанавливается при старте; повреждено / параметры изменились -> HALT с меткой (fail-closed).

ВХОДЫ РЕШЕНИЯ:
  C_state -- вера до действия: b⁻ = predict_belief(e_{x'}, T_Dirichlet(n, m), π_0, Δt, τ_b) -- ОДИН вызов на действие
      (R-01); C_state = Σ_y b⁻(y)·1[min(1, |y − x_target|/κ) ≤ ε_norm + 1e-9]; нет x' / признака вне шкал
      params -> NO_DATA -> HALT;
  q_best / q_second / C_goal / N_hyp -- источник оценки намерения NO_DATA (Θ_intent, Θ_margin, Θ_goal = NO_DATA в
      params) -> сквозной decide = HALT; sigma_p -- вердикт с ПРЕДЛОЖЕНИЕМ «Ока» (INTENT_PROPOSAL ниже), только
      телеметрия для решения Оператора;
  Authorization = 1 (права уже проверил handle), SafetyGate = 1 (подтверждение опасной команды уже пройдено
      handle: до _execute доходит только подтверждённая), R_t -- из params.

Только stdlib + abstraction_layer. Строку теневого журнала пишет tv_bot_handler.shadow_write по белому списку
SHADOW_FIELDS: значения признаков (s_exp, s_obs, s_raw), узлы меню (node_from, node_to), время (ts) и коды вердикта
Σ (sigma, sigma_p, sigma_why, a_t, sigma_live) в журнал пишутся; текст ввода/ответа, id пользователя/чата, ключи,
сырой ответ API -- нет. Состояние службы хранит последнее наблюдение признака (obs) -- значение и время.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import abstraction_layer as AL

logger = logging.getLogger("oko.sigma_gate")

LIVE_ENV = "OKO_SIGMA_LIVE"
STATE_ENV = "OKO_SIGMA_STATE_PATH"
PARAMS_ENV = "OKO_SIGMA_PARAMS_PATH"
STATE_NAME = "sigma_state.json"
STATE_SCHEMA = "sigma_gate/3d-v1"
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PARAMS = ROOT / "config" / "sigma_params.json"
ISOLATED = frozenset({"volume"})          # изолированный volume / внешний аудиовыход, сверки нет
OUTCOMES = ("EXECUTE", "OBSERVE", "CLARIFY", "HALT")
PROBE_PAUSE_S = 0.25                       # пауза между контрольными чтениями (боевой режим)

# Предложение «Ока» по оценке намерения (этап 3d) -- ТОЛЬКО для поля sigma_p (телеметрия). Решение Оператора --
# до него в params Θ_intent / Θ_margin / Θ_goal = NO_DATA и сквозной decide = HALT.
#   rule  -- команда разобрана правилами (tv_nav / menu_syntax / tv_commands, закрытый каталог): гипотезы
#            {команда, «ничего не делать»}: N_hyp = 2, q_best = 1, q_second = 0;
#   model -- смысл извлекла модель tv_intent («Понял как …»), оценок вероятности модель не даёт:
#            q_best = 0,7, q_second = 0,3 -> зазор 0,4 < Θ_margin -> CLARIFY (переспросить, не исполнять);
#   C_goal -- verified-команда (ТВ подтверждает чтением) 1,0; слепая (blind) 0,5.
INTENT_PROPOSAL = {"theta_intent": 0.75, "theta_margin": 0.5, "theta_goal": 0.5}
INTENT_CLASSES = {"rule": (1.0, 0.0, 2), "model": (0.7, 0.3, 2)}
C_GOAL = {"verified": 1.0, "blind": 0.5}
# B27 (T4): сбой внутреннего пути шлюза -- не молчаливый pass, а явный исход HALT с кодом причины. Коды -- только здесь.
# В журнал службы и в счётчик (metric["faults"], metric[<код>]) идут код и класс исключения (или метка ядра), без
# текста исключения и без ввода пользователя. OKO_SIGMA_LIVE=0: вердикт HALT только пишется (команда
# идёт по-старому); OKO_SIGMA_LIVE=1: команда не отправляется.
FAULT_SCALES = "SIGMA_SCALES_ERROR"          # шкалы признаков (kappa_j / eps_norm) из params не прочитаны
FAULT_PI0 = "SIGMA_PI0_ERROR"                # π_0 признака из params не прочитан (вера считалась бы по равномерному)
FAULT_EVENT = "SIGMA_EVENT_REJECTED"         # отложенное событие отвергнуто интегратором (шаг не учтён)
FAULT_COUNT = "SIGMA_COUNT_ERROR"            # счётчики n / m по исходу команды не обновлены -> HALT следующего решения
FAULT_PROBE = "SIGMA_PROBE_EVENT_ERROR"      # событие readback Active Probing не учтено -> пробинг остановлен
FAULT_CODES = (FAULT_SCALES, FAULT_PI0, FAULT_EVENT, FAULT_COUNT, FAULT_PROBE)
FAULT_LATCH_MISSING = "SIGMA_LATCH_MISSING"   # B34 attempt 3 (D3): alarm latch file missing (state / journal exist)
FAULT_LATCH_CORRUPT = "SIGMA_LATCH_CORRUPT"   # latch chain broken / unreadable
FAULT_LATCH_MISMATCH = "SIGMA_LATCH_MISMATCH"  # restored A_t differs from the latched A_t
FAULT_LATCH_TRUNCATED = "SIGMA_LATCH_TRUNCATED"  # B34b M-3: latch shorter than (or forked from) what the state recorded
FAULT_STATE_MISSING = "SIGMA_STATE_MISSING"    # B34b M-3: the journal exists, the state file does not
STICKY_FAULTS = ("SIGMA_LATCH_MISSING", "SIGMA_LATCH_CORRUPT", "SIGMA_LATCH_MISMATCH", "SIGMA_LATCH_TRUNCATED",
                 "SIGMA_STATE_MISSING")         # written into the state by save(); a restart keeps the HALT
LATCH_NAME = "sigma_latch.jsonl"
LATCH_GENESIS = "0" * 16
CARRY_MAX = 8                                # сбоев after(), переносимых на следующее решение (потолок)


def live_enabled() -> bool:
    """B41: one body of the flag rule -- sigma_live.live (also read by tv_bot_handler._live_flag and the bridges).
    The module not importable -> True (fail closed: the gate acts as live)."""
    try:
        import sigma_live
    except ImportError:
        return True
    return sigma_live.live()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def journal_max_seq(paths: "list[Path]") -> Optional[int]:
    """Наибольший seq в журнале (текущий + ротированный .1). Только поле seq; битые строки пропускаются."""
    best = None
    for p in paths:
        try:
            raw = p.read_bytes()
        except OSError:
            continue
        for b in raw.splitlines():
            if b"\"seq\"" not in b:
                continue
            try:
                s = json.loads(b.decode("utf-8")).get("seq")
            except (ValueError, UnicodeDecodeError, AttributeError):
                continue
            if _is_int(s) and s >= 0 and (best is None or s > best):
                best = s
    return best


@dataclass(frozen=True)
class Verdict:
    outcome: str                  # вердикт Σ по params (EXECUTE / OBSERVE / CLARIFY / HALT)
    why: Optional[str]            # первая причина (код)
    proposal: Optional[str]       # вердикт с предложением INTENT_PROPOSAL (телеметрия)
    alarm: bool                   # A_t на момент решения (неизвестно -> True, fail-closed)
    live: bool
    feature: Optional[str] = None
    c_state: Optional[float] = None
    ticket: Any = None            # B34 A3: one-shot TV pass (TVPass) -- only for EXECUTE in the live mode

    @property
    def execute(self) -> bool:
        return self.outcome == "EXECUTE"


# ------------------------------------------------------------------ B34 A3 (addendum 1, ARCH_RULE R1/R2/R4)
# The gate is the only issuer of a TV write pass. A pass names exactly one command (cmd_hash of action + kind + d_cmd +
# v_set), the write kinds that command may produce (by the feature of the action), a write budget, issued_at, a short
# TTL and a nonce; it is sealed with HMAC-SHA256 by a process-random key that lives only in the closure below (not a
# module constant). tv_control.TVClient at OKO_SIGMA_LIVE=1 asks consume_pass() on EVERY write request: forged / unknown
# / reused / expired / other write kind -> a reason (the client refuses, 0 bytes). The courier (tv_bot_handler) only
# carries the sealed pass; it cannot make one.
PASS_TTL_S = 5.0
PASS_RETRY = 1                                   # B41 (Operator R4=1): the ONE named write is sent at most once; a
                                                 # retry after a rediscovery of the TV needs a new decision of the gate


@dataclass(frozen=True)
class TVPass:
    """B34 attempt 2 (review F2): the pass names the EXACT writes of one command (spec tuples, see write_specs);
    tv_control.TVClient compares every real request with them (sigma_live.request_spec)."""
    cmd_hash: str
    specs: tuple
    budget: int
    issued_at: float
    ttl_s: float
    nonce: str
    mac: str


def cmd_hash_of(action: Optional[str], kind: Optional[str], d_cmd: Any, v_set: Any) -> str:
    return hashlib.sha256(json.dumps([action, kind, d_cmd, v_set], sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


# B34b M-1: the FULL shape of a setting write is pinned per node (key sets, types and the fixed fields string_id /
# context / type / Controllable / Available of the item, the fixed keys of data). A node that is not pinned here gets NO
# write spec at OKO_SIGMA_LIVE=1 (fail-closed). Empty today: the TV item shapes are NO_DATA until the Operator pins them
# from a real read (one entry per node: {"item": {<fixed item fields>}, "data": {<fixed data fields>}}).
SETTING_SHAPES: dict = {}


def setting_payload(node: int, value: int) -> Optional[dict]:
    """The ONE canonical body of `POST menuitems/settings/update` for (node, value), or None for an unpinned node."""
    sh = SETTING_SHAPES.get(node)
    if not isinstance(sh, dict):
        return None
    item = {"Nodeid": node, **dict(sh.get("item") or {}), "data": {**dict(sh.get("data") or {}), "value": value}}
    return {"values": [{"value": item}]}


def write_specs(feature: Optional[str], d_cmd: Any, v_set: Any, obs: Optional[Mapping] = None,
                scales: Optional[Mapping] = None) -> tuple:
    """The ONE write a decided command may make, from the gate's own decision inputs (feature, STEP d / SET v) and the
    gate's OWN last observation (never a value held by the TV client).
    B34 attempt 3 (stall rule, review 4.2 N3-N11): values must be int (bool and float refused, no truncation); a STEP
    is resolved by the gate into an absolute SET from its own observation obs[feature] (clamped to its own scale);
    no own observation -> no spec. Mapped: volume SET v -> ('volume', v); setting_<node> SET v -> ('setting', node, v);
    setting_<node> STEP d -> ('setting', node, obs + d). Volume STEP (isolated feature, the gate never observes it),
    keys, power, ambilight, unknown feature -> () = no write at OKO_SIGMA_LIVE=1 (fail-closed, B34 Q6)."""
    if v_set is not None and not _is_int(v_set):
        return ()
    if d_cmd is not None and not _is_int(d_cmd):
        return ()
    if feature == "volume":
        return (("volume", int(v_set)),) if v_set is not None else ()
    if feature and feature.startswith("setting_") and feature[8:].isdigit():
        node = int(feature[8:])
        if node not in SETTING_SHAPES:                     # B34b M-1: unpinned node shape -> no write at live
            return ()
        if v_set is not None:
            return (("settings_read", node), ("setting", node, int(v_set)))
        if d_cmd is not None:
            prev = (obs or {}).get(feature)
            if not prev or not _is_num(prev[0]) or float(prev[0]) != int(prev[0]):
                return ()
            tgt = int(prev[0]) + int(d_cmd)
            sc = (scales or {}).get(feature)
            if sc:
                tgt = max(int(sc[0]), min(int(sc[1]), tgt))
            return (("settings_read", node), ("setting", node, tgt))
    return ()


def _pass_book():
    key = os.urandom(32)
    book: dict = {}
    lock = threading.Lock()

    def body(cmd_hash, specs, budget, issued_at, ttl_s, nonce) -> bytes:
        return json.dumps([cmd_hash, [list(s) for s in specs], budget, round(float(issued_at), 6), float(ttl_s), nonce],
                          sort_keys=True).encode("utf-8")

    def mint(cmd_hash: str, specs: tuple, now: float, ttl_s: float = PASS_TTL_S) -> "TVPass":
        specs = tuple(tuple(s) for s in specs)
        budget = PASS_RETRY * len(specs)
        nonce = os.urandom(16).hex()
        mac = hmac.new(key, body(cmd_hash, specs, budget, now, ttl_s, nonce), hashlib.sha256).hexdigest()
        with lock:
            book[nonce] = [budget, now + ttl_s, mac]
        return TVPass(cmd_hash, specs, budget, round(float(now), 6), float(ttl_s), nonce, mac)

    def consume(p: Any, spec: tuple, now: Optional[float] = None) -> Optional[str]:
        """spec = what the request REALLY writes (sigma_live.request_spec); it must equal one spec of the pass."""
        now = time.time() if now is None else now
        if not isinstance(p, TVPass):
            return "no_pass"
        want = hmac.new(key, body(p.cmd_hash, p.specs, p.budget, p.issued_at, p.ttl_s, p.nonce), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, str(p.mac)):
            return "forged_pass"
        with lock:
            e = book.get(p.nonce)
            if e is None or e[2] != p.mac:
                return "pass_used_or_unknown"
            if now > e[1]:
                book.pop(p.nonce, None)
                return "pass_expired"
            if tuple(spec) not in p.specs:
                return "pass_for_another_write"
            if e[0] <= 0:                               # B42 NOTE-20: the budget is spent (PASS_RETRY = 1) -- a
                book.pop(p.nonce, None)                 # repeat of the SAME write is refused under its own name
                return "retry_needs_new_pass"
            e[0] -= 1
        return None

    def close(p: Any) -> None:
        if isinstance(p, TVPass):
            with lock:
                book.pop(p.nonce, None)
    return mint, consume, close


def _latch_hash(e: dict) -> str:
    return hashlib.sha256(json.dumps({k: e[k] for k in ("n", "ts", "alarm", "prev")}, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _fault_tag(e: BaseException) -> str:
    """Метка ядра (INVALID_TIMESTAMP ...) или имя класса исключения -- без текста исключения."""
    lab = getattr(e, "label", None)
    return lab.value if isinstance(lab, AL.Label) else type(e).__name__


def _code(reason: Optional[str]) -> Optional[str]:
    if not reason:
        return None
    c = "".join(ch if (ch.isascii() and (ch.isalnum() or ch == "_")) else "_" for ch in reason)[:48]
    return c or None


class Gate:
    """Состояние службы + шлюз решения. Потокобезопасен (один RLock). Методы наружу не бросают."""

    def __init__(self, state_path: Path, params_path: Path, journal_paths: "list[Path]") -> None:
        self.state_path = Path(state_path)
        self.params_path = Path(params_path)
        self.journal_paths = list(journal_paths)
        self.lock = threading.RLock()
        self.params: Optional[AL.AbstractionParams] = None
        self.doc: dict = {}
        self.param_error: Optional[str] = None
        self.integ: Optional[AL.DissonanceIntegrator] = None
        self.state_error: Optional[str] = None
        self.last_seq: Optional[int] = None
        self.pending: list = []             # [[seq, ts, delta]] события, ещё не учтённые guarded_decide_event
        self.n: dict = {}                   # n[feature][action][x'][y]
        self.m: dict = {}                   # m[feature][r]
        self.obs: dict = {}                 # obs[feature] = [value, ts]
        self.feat_of: dict = {}             # action -> feature (по исходам)
        self.metric: dict = {"sent": 0, "verified": 0, "fail": 0, "events": 0, "probe_ok": 0, "probe_fail": 0,
                             "probe_runs": 0, "writes_blocked": 0, "faults": 0}
        self.probe_ok_run = 0
        self._faults: list = []             # B27: сбои текущего вызова ("<код>:<метка|класс>")
        self.carry: list = []               # B27: сбои after() -> HALT следующего решения (один раз)
        self.latch_path = self.state_path.with_name(LATCH_NAME)
        self._latch_last: Optional[tuple] = None      # (n, alarm, h) of the last latch line
        state_existed = self.state_path.exists()
        self._state_latch: Optional[tuple] = None    # (n, h) of the latch head the last saved state saw (B34b M-3)
        self._load_params()
        self._load_state()
        self._load_latch(state_existed)
        if not state_existed and self.state_error is None and journal_max_seq(self.journal_paths) is not None:
            self.state_error = FAULT_STATE_MISSING      # B34b M-3: a deleted state is never a clean start
            self.integ = None

    # ------------------------------------------------------------------ загрузка
    def _load_params(self) -> None:
        try:
            self.doc = json.loads(self.params_path.read_text(encoding="utf-8"))
            self.params = AL.params_from_doc(self.doc)
        except Exception as e:  # noqa: BLE001 -- нет параметров -> HALT
            self.params, self.param_error = None, type(e).__name__
            return
        try:
            self.integ = AL.DissonanceIntegrator(self.params)
        except Exception as e:  # noqa: BLE001
            self.integ, self.param_error = None, type(e).__name__

    def _load_state(self) -> None:
        try:
            raw = self.state_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as e:
            self.state_error = "STATE_UNREADABLE_" + type(e).__name__
            return
        try:
            st = json.loads(raw)
            if not isinstance(st, dict) or st.get("schema") != STATE_SCHEMA:
                raise AL.InvalidStateError("schema")
            if _is_int(st.get("last_seq")):
                self.last_seq = st["last_seq"]
            for k in ("n", "m", "obs", "feat_of"):
                if isinstance(st.get(k), dict):
                    setattr(self, k, st[k])
            if isinstance(st.get("metric"), dict):
                self.metric.update({k: v for k, v in st["metric"].items() if _is_int(v)})
            if st.get("state_error") in STICKY_FAULTS:          # B34b M-3: a latch / state HALT survives the restart
                self.state_error = st["state_error"]
            if _is_int(st.get("latch_n")) and isinstance(st.get("latch_h"), str):
                self._state_latch = (st["latch_n"], st["latch_h"])
            if _is_int(st.get("probe_ok_run")):
                self.probe_ok_run = st["probe_ok_run"]
            carry = st.get("carry")
            if isinstance(carry, list):
                self.carry = [c for c in carry if isinstance(c, str) and c.split(":", 1)[0] in FAULT_CODES][:CARRY_MAX]
            pend = st.get("pending")
            if isinstance(pend, list):
                self.pending = [p for p in pend if isinstance(p, list) and len(p) == 3]
            ist = st.get("integrator")
            if ist is not None and self.params is not None:
                self.integ = AL.DissonanceIntegrator.from_state(self.params, ist)
        except AL.InvalidConfigError:
            self.state_error = AL.Label.INVALID_CONFIG.value     # параметры изменились с прошлого запуска
            self.integ = None
        except Exception:  # noqa: BLE001 -- повреждённое состояние -> fail-closed
            self.state_error = AL.Label.INVALID_STATE.value
            self.integ = None

    # ------------------------------------------------------------------ B34 attempt 3 (D3): the alarm latch
    def _load_latch(self, state_existed: bool) -> None:
        """D3: the alarm latch A_t lives in the gate's OWN append-only file with a hash chain (sigma_latch.jsonl next
        to the state). Missing latch while a state or a journal exists -> HALT SIGMA_LATCH_MISSING (a deleted latch is
        never a clean start); broken chain / bad line -> HALT SIGMA_LATCH_CORRUPT; last latched alarm differs from the
        restored integrator -> HALT SIGMA_LATCH_MISMATCH. Only a new install (no state, no journal, no latch) starts
        clean (genesis line alarm 0). An earlier state error keeps its own code.
        B34b M-3: the state records the latch head it saw (latch_n, latch_h); a latch that is shorter, longer or forked
        -> HALT SIGMA_LATCH_TRUNCATED (also the crash window between the latch and the state write: fail-closed); a missing state while the journal exists -> HALT SIGMA_STATE_MISSING.
        Not closed here (B36, same-account writer): the chain is an unkeyed sha16 chain (_latch_hash), so a process of
        the same account can rebuild a consistent latch + state + journal; a keyed chain needs a key the bot process
        does not share (separate Sigma process)."""
        try:
            raw = self.latch_path.read_bytes()
        except FileNotFoundError:
            raw = None
        except OSError:
            self.state_error = self.state_error or FAULT_LATCH_CORRUPT
            return
        if raw is None:
            if state_existed or journal_max_seq(self.journal_paths) is not None:
                self.state_error = self.state_error or FAULT_LATCH_MISSING
                self.integ = None if self.state_error == FAULT_LATCH_MISSING else self.integ
                return
            self._latch_append(False)
            return
        last, prev, hashes = None, LATCH_GENESIS, {}
        try:
            for i, b in enumerate(raw.splitlines(), start=1):
                e = json.loads(b.decode("utf-8"))
                h = e.pop("h")
                if e.get("n") != i or e.get("prev") != prev or e.get("alarm") not in (0, 1) or h != _latch_hash(e):
                    raise ValueError("chain")
                prev, last = h, (i, bool(e["alarm"]), h)
                hashes[i] = h
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError):
            self.state_error = self.state_error or FAULT_LATCH_CORRUPT
            self.integ = None if self.state_error == FAULT_LATCH_CORRUPT else self.integ
            return
        if last is None:
            self.state_error = self.state_error or FAULT_LATCH_CORRUPT
            self.integ = None if self.state_error == FAULT_LATCH_CORRUPT else self.integ
            return
        self._latch_last = last
        sl = self._state_latch                            # B34b M-3: the state saw a latch head -> it must still be there
        if self.state_error is None and sl is not None and (hashes.get(sl[0]) != sl[1] or last[0] != sl[0]):
            self.state_error = FAULT_LATCH_TRUNCATED
            self.integ = None
            return
        if self.state_error is None and self.integ is not None and bool(self.integ.alarm) != last[1]:
            self.state_error = FAULT_LATCH_MISMATCH
            self.integ = None
        elif self.state_error is None and self.integ is None and last[1]:
            self.state_error = FAULT_LATCH_MISMATCH       # alarm latched, integrator state gone -> not a clean start

    def _latch_append(self, alarm: bool) -> None:
        n, prev = (self._latch_last[0] + 1, self._latch_last[2]) if self._latch_last else (1, LATCH_GENESIS)
        e = {"n": n, "ts": _now_ms(), "alarm": int(bool(alarm)), "prev": prev}
        e["h"] = _latch_hash(e)
        self.latch_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.latch_path, "ab") as fh:
            fh.write(json.dumps(e, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._latch_last = (n, bool(alarm), e["h"])

    def save(self) -> None:
        """Атомарная запись состояния (tmp + replace). Сбой записи не влияет на команду."""
        try:
            if self.integ is not None and self.state_error is None and self._latch_last is not None \
                    and bool(self.integ.alarm) != self._latch_last[1]:
                self._latch_append(bool(self.integ.alarm))      # D3: the latch moves BEFORE the state is written
            st = {"schema": STATE_SCHEMA, "last_seq": self.last_seq, "pending": self.pending,
                  "integrator": self.integ.to_state() if self.integ is not None and self.state_error is None else None,
                  "state_error": self.state_error, "live": live_enabled(), "n": self.n, "m": self.m,
                  "obs": self.obs, "feat_of": self.feat_of, "metric": self.metric, "probe_ok_run": self.probe_ok_run,
                  "carry": self.carry,
                  "latch_n": self._latch_last[0] if self._latch_last else None,
                  "latch_h": self._latch_last[2] if self._latch_last else None}
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps(st, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
            for i in range(3):
                try:
                    os.replace(tmp, self.state_path)
                    break
                except PermissionError:
                    if i == 2:
                        raise
                    time.sleep(0.05)
        except Exception as e:  # noqa: BLE001
            logger.warning("[SIGMA_GATE] состояние не записано: %s", type(e).__name__)

    def _fault(self, code: str, e: BaseException) -> None:
        """B27 (T4): сбой пути шлюза -> код в текущем вызове, счётчик, строка журнала (код + класс, без текста)."""
        tag = _fault_tag(e)
        self._faults.append(code + ":" + tag)
        self.metric["faults"] = int(self.metric.get("faults", 0)) + 1
        self.metric[code] = int(self.metric.get(code, 0)) + 1
        logger.warning("[SIGMA_GATE] HALT code=%s (%s)", code, tag)

    # ------------------------------------------------------------------ seq (п.5)
    def next_seq(self) -> int:
        """Строго растущий seq: max(последний + 1, текущие мс). Переживает перезапуск (состояние + журнал),
        перевод часов назад (последний + 1) и ротацию журнала (seq не берётся из одного файла)."""
        with self.lock:
            if self.last_seq is None:
                self.last_seq = journal_max_seq(self.journal_paths)
            last = self.last_seq if self.last_seq is not None else -1
            s = max(last + 1, _now_ms())
            self.last_seq = s
            self.save()
            return s

    # ------------------------------------------------------------------ признаки
    def scales(self) -> dict:
        """Шкала признака [0, κ_j] (κ_j = max − min API ТВ, нижняя граница 0) и ε_norm_j -- из params."""
        out = {}
        try:
            kap = self.doc["params"]["kappa_j"]["value"]
            eps = self.doc["eps_norm"]["per_feature"]
            if kap is None or eps is None:            # NO_DATA в params: шкал нет -> C_state NO_DATA -> HALT (не сбой)
                return out
            for f, k in kap.items():
                if _is_num(k) and k > 0 and _is_num(eps.get(f)) and f not in ISOLATED:
                    out[f] = (0.0, float(k), float(eps[f]))
        except Exception as e:  # noqa: BLE001 -- B27: HALT SIGMA_SCALES_ERROR
            self._fault(FAULT_SCALES, e)
        return out

    def _pi0(self, f: str, states: tuple) -> tuple:
        try:
            node = self.doc["params"]["pi_0"]
            if node.get("value") is None:             # NO_DATA (n = 0, синтетический дефолт): равномерный π_0 -- штатно
                return tuple(1.0 for _ in states)
            v = node["value"][f]
            seen, unseen = v.get("seen", {}), v.get("unseen")
            p = tuple(float(seen.get(str(int(s)), unseen)) for s in states)
            if all(_is_num(x) and x > 0 for x in p):
                return p
        except Exception as e:  # noqa: BLE001 -- B27: HALT SIGMA_PI0_ERROR (вера по равномерному не исполняется)
            self._fault(FAULT_PI0, e)
        return tuple(1.0 for _ in states)

    def _budget(self) -> AL.Budget:
        r = self.doc["params"]["R_t"]["value"]
        return AL.Budget(n_obs=int(r["N_obs"]), n_route=int(r["N_route"]), n_reflect=int(r["N_reflect"]))

    @staticmethod
    def action_key(mode: str, v: Any) -> str:
        return f"{mode}:{int(v) if float(v).is_integer() else v}"

    # ------------------------------------------------------------------ C_state (R-01: один predict_belief)
    def c_state(self, feature: Optional[str], mode: Optional[str], v: Any, now: float) -> float:
        sc = self.scales()
        if feature not in sc or mode not in ("SET", "STEP") or v is None:
            raise AL.NoDataError("C_state: признак/действие без шкалы или без величины")
        lo, hi, eps = sc[feature]
        prev = self.obs.get(feature)
        if not prev or not _is_num(prev[0]):
            raise AL.NoDataError("C_state: нет прошлого наблюдения x'")
        xp, t_prev = AL.check_observation(prev[0], lo, hi), float(prev[1])
        states = tuple(float(s) for s in range(int(lo), int(hi) + 1))
        cm = AL.CmdMode.SET if mode == "SET" else AL.CmdMode.STEP
        tgt = AL.transition_target(cm, lo, hi, x_prev=xp, v_cmd=v if mode == "SET" else None,
                                   d_cmd=v if mode == "STEP" else None)
        key = self.action_key(mode, v)
        cnt = self.n.get(feature, {}).get(key, {}).get(str(int(xp)) if float(xp).is_integer() else str(xp), {})
        row_counts = [float(cnt.get(str(int(y)), 0)) for y in states]
        res = {float(k): float(c) for k, c in self.m.get(feature, {}).items()}
        g = AL.residual_backoff(states, tgt, res)
        row = AL.dirichlet_row(row_counts, g).probs
        # b_{t−1} = e_{x'} (последнее наблюдение) -> b⁻ использует только строку x'; матрица из одинаковых строк даёт
        # тот же результат при одном вызове predict_belief (R-01) без построения всех |S| строк.
        b_prev = tuple(1.0 if s == xp else 0.0 for s in states)
        if sum(b_prev) != 1.0:
            raise AL.NoDataError("C_state: x' вне сетки состояний")
        b_minus = AL.predict_belief(b_prev, [row] * len(states), self._pi0(feature, states),
                                    max(0.0, now - t_prev), self.params.tau_b)
        return AL.state_admissibility_inf(b_minus, [(s,) for s in states], (tgt,), (hi - lo,), (eps,), ())

    # ------------------------------------------------------------------ решение перед командой
    def _inputs(self, feature, mode, v, kind, src, now) -> AL.DecisionInputs:
        c = self.c_state(feature, mode, v, now)
        qb, qs, nh = INTENT_CLASSES.get(src, INTENT_CLASSES["model"])
        return AL.DecisionInputs(c_state=c, q_best=qb, q_second=qs, c_goal=C_GOAL.get(kind, 0.5), d_t=0.0,
                                 authorization=1, safety_gate=1, budget_remaining=self._budget().remaining,
                                 dissonance_alarm=False, n_hyp=nh)

    def _decide(self, params: AL.AbstractionParams, build: Callable[[], AL.DecisionInputs]) -> AL.Decision:
        """Отложенные события: все, кроме последнего, -- шаг интегратора; последнее -- через guarded_decide_event."""
        if self.state_error is not None:
            return AL.Decision(AL.Outcome.HALT, (self.state_error,))
        if self.integ is None:
            return AL.Decision(AL.Outcome.HALT, ("NO_DATA:kernel" if self.param_error is None
                                                 else "PARAMS_" + self.param_error,))
        pend, self.pending = self.pending, []
        for eid, ts, dl in pend[:-1]:
            try:
                self.integ.step(int(eid), float(ts), [float(dl)])
            except Exception as e:  # noqa: BLE001 -- INVALID_TIMESTAMP: событие отвергнуто, состояние прежнее;
                self._fault(FAULT_EVENT, e)   # B27: HALT SIGMA_EVENT_REJECTED (не молча)
        if pend:
            eid, ts, dl = pend[-1]
            return AL.guarded_decide_event(params, self.integ, int(eid), float(ts), [float(dl)], build)
        integ = self.integ
        return AL.guarded_decide(params, lambda: integ.decision_inputs(build()))

    def before(self, action: Optional[str], kind: Optional[str], d_cmd: Optional[int], v_set: Any,
               src: str = "rule", now: Optional[float] = None) -> Verdict:
        now = time.time() if now is None else now
        live = live_enabled()
        with self.lock:
            self._faults, self.carry = list(self.carry), []        # B27: сбои прошлого after() -> HALT этого решения
            feature = self.feat_of.get(action) if action else None
            mode, v = ("STEP", d_cmd) if d_cmd is not None else (("SET", v_set) if v_set is not None else (None, None))
            memo: dict = {}

            def build() -> AL.DecisionInputs:
                # R-01: входы (и predict_belief) считаются ОДИН раз на действие; повторный запрос -- тот же итог
                if "x" not in memo:
                    try:
                        memo["x"] = self._inputs(feature, mode, v, kind, src, now)
                    except Exception as e:  # noqa: BLE001
                        memo["x"] = e
                if isinstance(memo["x"], Exception):
                    raise memo["x"]
                return memo["x"]
            try:
                if self.params is None:
                    raise AL.NoDataError("params")
                dec = self._decide(self.params, build)
                prop = AL.guarded_decide(replace(self.params, **INTENT_PROPOSAL),
                                         lambda: self.integ.decision_inputs(build())) if self.integ is not None else dec
                x = memo.get("x")
                cs = x.c_state if isinstance(x, AL.DecisionInputs) else None
            except Exception as e:  # noqa: BLE001
                dec = prop = AL.Decision(AL.Outcome.HALT, ("KERNEL_ERROR:" + type(e).__name__,))
                cs = None
            if self._faults:                                      # B27 (T4): сбой пути шлюза -> HALT с его кодом
                dec = prop = AL.Decision(AL.Outcome.HALT, (self._faults[0],))
            alarm = True if (self.integ is None or self.state_error) else bool(self.integ.alarm)
            self.save()
            return Verdict(outcome=dec.outcome.value, why=_code(dec.reasons[0] if dec.reasons else None),
                           proposal=prop.outcome.value, alarm=alarm, live=live, feature=feature, c_state=cs)

    # ------------------------------------------------------------------ исход команды -> событие
    def after(self, seq: Optional[int], *, action: Optional[str], kind: Optional[str], outcome: Optional[str],
              err: Optional[str], feature: Optional[str], expected: Any, observed: Any, d_cmd: Any,
              sent: bool, now: Optional[float] = None) -> Optional[int]:
        """Исход команды: метрика gate A, счётчики n / m, событие δ (отложенное). Возвращает δ или None.
        expected -- s_exp строки outcome (цель записи), observed -- s_obs (чтение после записи)."""
        now = time.time() if now is None else now
        with self.lock:
            self._faults = []
            try:
                if feature and action:
                    self.feat_of[action] = feature
                if feature in ISOLATED:
                    return None
                if sent and kind == "verified":
                    self.metric["sent"] += 1
                    if outcome == "PASS" and _is_num(observed):
                        self.metric["verified"] += 1
                if outcome == "FAIL":
                    self.metric["fail"] += 1
                self._count(feature, expected, observed, d_cmd, now)
                if outcome == "FAIL":
                    delta = 1
                elif outcome == "PASS" and kind == "verified":
                    delta = 0
                elif outcome == "WARN" and err == "warn":
                    delta = 0
                else:
                    return None                          # слепая команда / нет исхода -- сверки нет, события нет
                if not _is_int(seq):
                    return None
                self.pending.append([seq, now, delta])
                self.metric["events"] += 1
                return delta
            finally:
                if self._faults:                                  # B27: HALT следующего решения (один раз)
                    self.carry = (self.carry + self._faults)[:CARRY_MAX]
                self.save()

    def _count(self, feature, expected, observed, d_cmd, now) -> None:
        """п.5: n(x', a, y) и m(r) по исходу (теневой режим; только локальное состояние)."""
        sc = self.scales()
        if feature not in sc or not _is_num(observed):
            return
        lo, hi, _ = sc[feature]
        if not (lo <= observed <= hi):
            return                                       # INVALID_OBSERVATION: в модель не идёт (наблюдение вне шкалы)
        prev = self.obs.get(feature)
        if prev and _is_num(prev[0]):
            xp = prev[0]
            if _is_int(d_cmd):
                mode, v = "STEP", d_cmd
            elif _is_num(expected):
                mode, v = "SET", expected
            else:
                mode = v = None
            if mode is not None:
                try:
                    cm = AL.CmdMode.SET if mode == "SET" else AL.CmdMode.STEP
                    r = AL.transition_residual(cm, observed, lo, hi, x_prev=xp, v_cmd=v if mode == "SET" else None,
                                               d_cmd=v if mode == "STEP" else None)
                    key = self.action_key(mode, v)
                    row = self.n.setdefault(feature, {}).setdefault(key, {}).setdefault(_k(xp), {})
                    row[_k(observed)] = row.get(_k(observed), 0) + 1
                    mm = self.m.setdefault(feature, {})
                    mm[_k(r.residual)] = mm.get(_k(r.residual), 0) + 1
                except Exception as e:  # noqa: BLE001 -- B27: HALT SIGMA_COUNT_ERROR (следующее решение)
                    self._fault(FAULT_COUNT, e)
        self.obs[feature] = [observed, now]

    # ------------------------------------------------------------------ Active Probing (боевой режим, п.3)
    def probe(self, tv: Any, feature: Optional[str], next_seq: Callable[[], int],
              pause: float = PROBE_PAUSE_S) -> dict:
        """Только чтение признака (get_*), не больше R_t чтений. Удачное (d_∞ ≤ ε_norm к последнему наблюдению) ->
        событие δ = 0; расхождение / сбой чтения -> δ = 1, счёт удачных подряд сбрасывается. Каждое чтение --
        отдельное событие seq. Остановка: тревога снята (D < Θ_reset) или бюджет исчерпан."""
        res = {"reads": 0, "ok": 0, "fail": 0, "cleared": False, "reason": None, "halt": None}
        with self.lock:
            self._faults = []
            self.metric["probe_runs"] += 1
            sc = self.scales()
            if self._faults:                                      # B27: шкалы не прочитаны -> HALT, чтений нет
                res["reason"], res["halt"] = "HALT", _code(self._faults[0])
                self.save()
                return res
            f = feature if feature in sc else next((x for x in sorted(self.obs) if x in sc), None)
            if f is None or self.integ is None or self.params is None or self.state_error:
                res["reason"] = "PROBE_NO_REF"
                self.save()
                return res
            lo, hi, eps = sc[f]
            try:
                budget = self._budget()
            except Exception:  # noqa: BLE001
                res["reason"] = "NO_DATA_R_t"
                self.save()
                return res
            kinds = ("obs", "route", "reflect")
            while self.integ.alarm:
                kind = next((k for k in kinds if getattr(budget, "n_" + k) > 0), None)
                if kind is None:
                    res["reason"] = "BUDGET_EXHAUSTED"
                    break
                budget = budget.spend(kind)
                ref = self.obs.get(f)
                val = None
                rp = self._probe_pass(int(f[8:])) if f.startswith("setting_") and f[8:].isdigit() else None
                try:
                    with _carry_read(rp):                     # B34b M-1: the probe read carries its read pass
                        val = read_feature(tv, f)
                except Exception:  # noqa: BLE001
                    val = None
                res["reads"] += 1
                ok = False
                if _is_num(val) and ref and _is_num(ref[0]):
                    try:
                        AL.check_observation(val, lo, hi)
                        ok = AL.state_admissible_inf((val,), (ref[0],), (hi - lo,), (eps,))
                    except Exception:  # noqa: BLE001
                        ok = False
                delta = 0 if ok else 1
                now = time.time()
                try:
                    self.pending.append([next_seq(), now, delta])
                    self._decide(self.params, _probe_inputs)    # событие readback -> guarded_decide_event
                except Exception as e:  # noqa: BLE001 -- B27: HALT SIGMA_PROBE_EVENT_ERROR, пробинг остановлен
                    self._fault(FAULT_PROBE, e)
                if ok:
                    res["ok"] += 1
                    self.probe_ok_run += 1
                    self.metric["probe_ok"] += 1
                else:
                    res["fail"] += 1
                    self.probe_ok_run = 0
                    self.metric["probe_fail"] += 1
                if _is_num(val) and lo <= val <= hi:
                    self.obs[f] = [val, now]             # карта синхронизирована с прочитанным
                if self._faults:                         # B27 (T4): событие не учтено -> HALT, дальше не читаем
                    res["reason"], res["halt"] = "HALT", _code(self._faults[0])
                    break
                if self.integ.alarm and pause > 0:
                    time.sleep(pause)
            res["cleared"] = not self.integ.alarm
            res["feature"] = f
            self.save()
            return res


def _carry_read(ticket):
    """Context of the gate's own read pass (sigma_live.carry); no ticket -> nothing carried."""
    import contextlib
    import sigma_live
    return sigma_live.carry(ticket) if ticket is not None else contextlib.nullcontext()


def _probe_inputs() -> AL.DecisionInputs:
    """Входы решения на шаге readback: исполнения нет (решение нужно только для учёта события и A_t)."""
    return AL.DecisionInputs(c_state=0.0, q_best=0.0, q_second=0.0, c_goal=0.0, d_t=0.0, authorization=1,
                             safety_gate=1, budget_remaining=1, dissonance_alarm=False, n_hyp=0)


def _k(v: Any) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def read_feature(tv: Any, feature: str) -> Optional[float]:
    """Контрольное чтение признака -- ТОЛЬКО методы get_* клиента ТВ."""
    if feature.startswith("setting_"):
        v = tv.get_setting_value(int(feature.split("_", 1)[1]))
        return float(v) if _is_num(v) else None
    if feature == "lounge_brightness":
        r = tv.get_lounge_color()
        c = r.get("color", r) if isinstance(r, Mapping) else None
        b = c.get("brightness") if isinstance(c, Mapping) else None
        return float(b) if _is_num(b) else None
    return None


_GATES: dict = {}
_GATES_LOCK = threading.Lock()


def params_path_now() -> Path:
    """B42 NOTE-17 (audit B41): the thresholds of a LIVE gate come only from the guarded file config/sigma_params.json
    (K-4, GUARDED_FILES); OKO_SIGMA_PARAMS_PATH moves them only in shadow mode (tests, calibration). At live an
    override is logged and ignored -- an environment variable cannot take the thresholds out from under the guard."""
    env = os.getenv(PARAMS_ENV, "").strip()
    if not env:
        return DEFAULT_PARAMS
    if live_enabled():
        if Path(env).resolve() != DEFAULT_PARAMS.resolve():
            logger.warning("[SIGMA] %s ignored at live: thresholds only from the guarded params file", PARAMS_ENV)
        return DEFAULT_PARAMS
    return Path(env)


def get_gate(journal_path: Path) -> Gate:
    """Шлюз для текущих путей окружения (кэш по путям: тесты меняют окружение, служба -- нет)."""
    jp = Path(journal_path)
    sp = Path(os.getenv(STATE_ENV, "").strip() or jp.with_name(STATE_NAME))
    pp = params_path_now()
    key = (str(sp), str(pp), str(jp))
    with _GATES_LOCK:
        g = _GATES.get(key)
        if g is None:
            g = Gate(sp, pp, [jp.with_name(jp.name + ".1"), jp])
            _GATES[key] = g
        return g


def reset() -> None:
    """Сброс кэша (тесты; эмуляция перезапуска службы)."""
    with _GATES_LOCK:
        _GATES.clear()


# ------------------------------------------------------------------ B34 attempt 2: the issuing path (no module-level mint)
def _install_gate_passes():
    """Gate.before = the decision (_before_core) + the one-shot pass of exactly this command for a live EXECUTE without
    alarm. The mint function exists only in this closure (not a module attribute). Honest limit (review M3): in-process
    Python code can still reach a closure (``__closure__``, gc); the AST guard of src/test_b34_tv_single_object.py
    flags such introspection, a real lock needs the gate in its own process (Q to the Operator)."""
    mint, consume, close = _pass_book()
    core = Gate.before                              # the decision of the class body, captured (not looked up on self)

    def before(self, action, kind, d_cmd, v_set, src="rule", now=None):
        v = core(self, action, kind, d_cmd, v_set, src, now)
        # B34 attempt 3 (review H-A N1/N2): a pass only for an object that IS a Gate (no stand-in self, no subclass)
        # and only from the captured class decision (patching Gate._before_core changes nothing here)
        if type(self) is Gate and v.live and v.outcome == "EXECUTE" and not v.alarm:
            with self.lock:
                specs = write_specs(v.feature, d_cmd, v_set, dict(self.obs), self.scales())
            v = replace(v, ticket=mint(cmd_hash_of(action, kind, d_cmd, v_set), specs, time.time()) if specs else None)
        return v
    def probe_pass(self, node):
        """B34b M-1: settings/current is never an anonymous read; the gate's own probe reads carry a read-only pass."""
        if type(self) is not Gate:
            return None
        return mint(cmd_hash_of("probe_read", "settings_read", None, int(node)), (("settings_read", int(node)),), time.time())
    Gate._probe_pass = probe_pass
    Gate._before_core = core                        # kept for readers; the wrapper never calls it through self
    before.__doc__ = core.__doc__
    Gate.before = before
    return consume, close


consume_pass, close_pass = _install_gate_passes()
