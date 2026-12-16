"""B35 step 1 (addendum 5): one-shot migration of the Sigma alarm latch for an EXISTING install.

Why: an install made before B34 attempt 3 has logs/sigma_state.json and logs/sigma_shadow.jsonl but no
logs/sigma_latch.jsonl; src/sigma_gate.py (rule NOT changed here) then gives HALT SIGMA_LATCH_MISSING on the first
get_gate(). This tool, called only from the block run, writes the genesis line of the latch for that install after the
Operator signed exactly this migration in Telegram. The Gate keeps its rule: there is no "create if missing" path.

  python tools/sigma_latch_genesis.py fingerprint --block SHA [--state P] [--journal P] [--params P]
      read only: prints the three fingerprints and the question line for consent_pending/questions_<task>.txt
      (code | key | reason | day | version) -- the Operator answers it with /consent in Telegram.
  python tools/sigma_latch_genesis.py apply --block SHA --day YYYY-MM-DD --seals F [--db P] [--pub F]
                                     [--state P] [--journal P] [--params P] [--task B35]
      checks, then writes: state (latch_n / latch_h) -> latch genesis line -> receipt line.

Checks of apply (all before any write; the first failing one is the result code):
  latch absent; state present and readable (schema, no sticky fault, integrator restorable with the current params);
  the Gate itself reports exactly SIGMA_LATCH_MISSING (nothing else wrong); journal lines intact (every line a JSON
  object with step / ts, the file ends with a newline); state last_seq >= max journal seq;
  consent: the consent journal chain intact (src/consent.py verify), the public key (.github/consent_pub.txt) parses
  and its fingerprint was confirmed live in Telegram (consent_handler.key_confirmed), the LAST journal entry of the
  key is bound to exactly this line (tools/consent_lines.entry_problem: answer 1, question_id = key, question_sha16 =
  sha16 of the core line, code, telegram / live, task, TTL), and the Ed25519 seal of the live handler (pending file of
  the task) verifies over this line and version with that key, names the task and is fresh.
  The key of the line carries sha16(state) + sha16(journal tail) + block sha, so a "yes" for another state, another
  journal or another block fits nothing. The tool never signs (it never reads the private key).

Write order (crash safety; temp in the same folder -> flush -> fsync -> os.replace for both files):
  1. state with latch_n = 1, latch_h = h(genesis line)  -- a crash here leaves the state recording a latch head that
     does not exist -> next start HALT SIGMA_LATCH_MISSING (sticky after the first save), never a clean start;
  2. latch genesis line (n = 1, prev = GENESIS, alarm = integrator alarm of the state);
  3. receipt line in sigma_latch_genesis.jsonl next to the state (who / when UTC + zone / before / after).
  The reverse order (latch first) would give a CLEAN start after a crash before the state write (the state names no
  latch head, the latch alarm equals the integrator) -- see src/test_b35_latch_migration.py.
After the writes a fresh Gate must load without a state error (else VERIFY_FAILED).

Output: one ASCII line "SIGMA_LATCH_GENESIS <RESULT> code=<CODE> ..." -- codes and hex fingerprints only, no paths,
no exception texts. Exit codes: 0 done / fingerprint printed; 2 usage; 3 refused (precondition); 4 consent missing or
not bound; 5 write or verify failure (expect HALT on next start); 6 migration done, receipt not written.
Standard library + src modules only."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import abstraction_layer as AL  # noqa: E402
import consent as cs  # noqa: E402
import consent_handler as ch  # noqa: E402
import consent_sig as sg  # noqa: E402
import sigma_gate as G  # noqa: E402

CODE = "sigma_latch_genesis"
KEY_KIND = "sigma_latch_genesis"
REASON = "B35 sigma latch genesis for an existing install"
RECEIPT_NAME = "sigma_latch_genesis.jsonl"
TAIL_BYTES = 65536
DEFAULT_TASK = "B35"
_BLOCK_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

EXIT_OK, EXIT_USAGE, EXIT_REFUSED, EXIT_CONSENT, EXIT_WRITE, EXIT_RECEIPT = 0, 2, 3, 4, 5, 6


class Refused(Exception):
    def __init__(self, code: str, rc: int = EXIT_REFUSED) -> None:
        super().__init__(code)
        self.code, self.rc = code, rc


def _consent_lines():
    """tools/consent_lines.py (entry_problem is reused, not copied)."""
    spec = importlib.util.spec_from_file_location("oko_consent_lines", ROOT / "tools" / "consent_lines.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def say(s: str) -> None:
    sys.stdout.buffer.write((s + "\n").encode("ascii", "replace"))
    sys.stdout.buffer.flush()


def sha16_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


# ------------------------------------------------------------------ paths (journal / state: defaults of sigma_gate.get_gate;
# params: sigma_gate.params_path_now -- at live only the guarded file, B43 NOTE-17a)
def default_journal() -> Path:
    env = os.getenv("OKO_SIGMA_SHADOW_PATH", "").strip()
    return Path(env) if env else ROOT / "logs" / "sigma_shadow.jsonl"


def paths(state: str = "", journal: str = "", params: str = "") -> tuple:
    jp = Path(journal) if journal else default_journal()
    sp = Path(state) if state else Path(os.getenv(G.STATE_ENV, "").strip() or jp.with_name(G.STATE_NAME))
    pp = Path(params) if params else G.params_path_now()   # B43 NOTE-17a: at live only the guarded params file
    return sp, pp, [jp.with_name(jp.name + ".1"), jp]


# ------------------------------------------------------------------ fingerprints
def journal_tail_sha16(journal_paths: list) -> str:
    """sha16 of the last TAIL_BYTES bytes of the newest non-empty journal file (current, else rotated .1);
    no journal -> sha16 of b"" (the line still names that the journal was empty)."""
    for p in reversed(journal_paths):
        try:
            with open(p, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                if size == 0:
                    continue
                fh.seek(max(0, size - TAIL_BYTES))
                return sha16_bytes(fh.read())
        except FileNotFoundError:
            continue
    return sha16_bytes(b"")


def question_key(state16: str, journal16: str, block: str) -> str:
    return f"{KEY_KIND}:state={state16};journal={journal16};block={block}"


def version_of(key: str) -> str:
    """32 hex bound to the key (the seal format needs a version field; here it repeats the three fingerprints)."""
    return hashlib.sha256(("oko-sigma-latch-genesis-v1|" + key).encode("ascii")).hexdigest()[:32]


# ------------------------------------------------------------------ preconditions
def _journal_check(journal_paths: list) -> Optional[int]:
    """Every line a JSON object with step + ts, file ends with a newline. -> max seq (or None)."""
    for p in journal_paths:
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            continue
        except OSError:
            raise Refused("JOURNAL_UNREADABLE")
        if not raw:
            continue
        if not raw.endswith(b"\n"):
            raise Refused("JOURNAL_TORN_TAIL")
        for b in raw.splitlines():
            if not b.strip():
                raise Refused("JOURNAL_EMPTY_LINE")
            try:
                e = json.loads(b.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise Refused("JOURNAL_BAD_LINE")
            if not isinstance(e, dict) or "step" not in e or not G._is_int(e.get("ts")):
                raise Refused("JOURNAL_BAD_LINE")
    return G.journal_max_seq(journal_paths)


def inspect(state_path: Path, params_path: Path, journal_paths: list) -> dict:
    """All read-only preconditions. -> {state_bytes, st, alarm, state16, journal16}. Raises Refused."""
    latch = state_path.with_name(G.LATCH_NAME)
    if latch.exists():
        raise Refused("LATCH_EXISTS")
    if not state_path.is_file():
        raise Refused("STATE_MISSING")
    try:
        state_bytes = state_path.read_bytes()
        st = json.loads(state_bytes.decode("utf-8"))
    except OSError:
        raise Refused("STATE_UNREADABLE")
    except (ValueError, UnicodeDecodeError):
        raise Refused("STATE_INVALID")
    if not isinstance(st, dict) or st.get("schema") != G.STATE_SCHEMA:
        raise Refused("STATE_INVALID")
    if st.get("state_error") is not None:
        raise Refused("STATE_STICKY_FAULT")
    ln = st.get("latch_n")
    if ln is not None and ln != 1:                      # a latch history (n > 1) was there: never re-genesis it
        raise Refused("STATE_HAS_LATCH_HISTORY")
    max_seq = _journal_check(journal_paths)
    gate = G.Gate(state_path, params_path, journal_paths)          # latch absent + state present: Gate writes nothing
    if latch.exists():
        raise Refused("LATCH_EXISTS")
    if gate.param_error is not None or gate.params is None:
        raise Refused("PARAMS_ERROR")
    if gate.state_error != G.FAULT_LATCH_MISSING:
        raise Refused("GATE_NOT_LATCH_MISSING")
    ist = st.get("integrator")
    if ist is None:
        raise Refused("STATE_NO_INTEGRATOR")
    try:
        integ = AL.DissonanceIntegrator.from_state(gate.params, ist)
    except AL.InvalidConfigError:
        raise Refused("STATE_PARAMS_CHANGED")
    except Exception:  # noqa: BLE001
        raise Refused("STATE_INVALID")
    last_seq = st.get("last_seq")
    if max_seq is not None and not (G._is_int(last_seq) and last_seq >= max_seq):
        raise Refused("JOURNAL_AHEAD_OF_STATE")
    return {"state_bytes": state_bytes, "st": st, "alarm": bool(integ.alarm),
            "state16": sha16_bytes(state_bytes), "journal16": journal_tail_sha16(journal_paths)}


# ------------------------------------------------------------------ consent (the Operator's signed line)
def check_consent(*, db: Path, pub_file: Path, seals: Path, task: str, key: str, day: str,
                  now: Optional[dt.datetime] = None) -> str:
    """-> entry_sha16 of the bound journal entry; raises Refused(code, EXIT_CONSENT)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if not cs.verify(db)["ok"]:
        raise Refused("CONSENT_CHAIN_BROKEN", EXIT_CONSENT)
    try:
        pub, _ = sg.parse_pub(pub_file.read_text(encoding="utf-8-sig").splitlines())
    except OSError:
        pub = None
    if pub is None:
        raise Refused("CONSENT_KEY_MISSING", EXIT_CONSENT)
    if not ch.key_confirmed(db, pub):
        raise Refused("CONSENT_KEY_NOT_CONFIRMED", EXIT_CONSENT)
    rows = [r for r in cs.list_entries(db) if r["question_id"] == key and r["question_code"] == CODE]
    if not rows:
        raise Refused("CONSENT_NO_ENTRY", EXIT_CONSENT)
    row = sorted(rows, key=lambda r: (r["ts"], r["seq"]))[-1]
    v = (REASON, day, CODE, row["entry_sha16"])
    why = _consent_lines().entry_problem(key, v, row, task, now.astimezone(dt.timezone.utc).replace(tzinfo=None))
    if why:
        raise Refused("CONSENT_" + why.upper()[:40], EXIT_CONSENT)
    try:
        sigs, _ = sg.parse_sigs(seals.read_text(encoding="utf-8-sig").splitlines())
    except OSError:
        sigs = {}
    s = sigs.get(key)
    if s is None:
        raise Refused("CONSENT_NO_SEAL", EXIT_CONSENT)
    block, issued, ver, sig = s
    if not sg.verify(pub, sg.payload(block, issued, key, v, ver), sig):
        raise Refused("CONSENT_BAD_SEAL", EXIT_CONSENT)
    if block != task:
        raise Refused("CONSENT_SEAL_OTHER_TASK", EXIT_CONSENT)
    if ver != version_of(key):
        raise Refused("CONSENT_SEAL_OTHER_VERSION", EXIT_CONSENT)
    age = (now - sg._ts(issued)).total_seconds()
    if age > sg.TTL_DAYS * 86400:
        raise Refused("CONSENT_SEAL_EXPIRED", EXIT_CONSENT)
    if -age > sg.FUTURE_SKEW_S:
        raise Refused("CONSENT_SEAL_IN_FUTURE", EXIT_CONSENT)
    return row["entry_sha16"]


# ------------------------------------------------------------------ writes
def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".genesis.tmp")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:                                              # directory fsync where the OS supports it (not on Windows)
        fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def write_state(path: Path, st: dict) -> bytes:
    data = json.dumps(st, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    _atomic_write(path, data)
    return data


def write_latch(path: Path, line: dict) -> bytes:
    if path.exists():                                 # last look before the replace (no second genesis)
        raise Refused("LATCH_EXISTS")
    data = json.dumps(line, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    _atomic_write(path, data)
    return data


def _zone() -> str:
    off = dt.datetime.now().astimezone().utcoffset() or dt.timedelta(0)
    m = int(off.total_seconds() // 60)
    return "UTC%s%02d:%02d" % ("+" if m >= 0 else "-", abs(m) // 60, abs(m) % 60)


def write_receipt(path: Path, rec: dict) -> None:
    data = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
    with open(path, "ab") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def apply(*, state_path: Path, params_path: Path, journal_paths: list, block: str, day: str, db: Path,
          pub_file: Path, seals: Path, task: str = DEFAULT_TASK, now: Optional[dt.datetime] = None) -> dict:
    """The migration. -> {code, alarm, latch_h, state16_after, latch16}. Raises Refused."""
    info = inspect(state_path, params_path, journal_paths)
    key = question_key(info["state16"], info["journal16"], block)
    e16 = check_consent(db=db, pub_file=pub_file, seals=seals, task=task, key=key, day=day, now=now)
    latch_path = state_path.with_name(G.LATCH_NAME)
    line = {"n": 1, "ts": G._now_ms(), "alarm": int(info["alarm"]), "prev": G.LATCH_GENESIS}
    line["h"] = G._latch_hash(line)
    st = dict(info["st"])
    st["latch_n"], st["latch_h"] = 1, line["h"]
    try:
        if state_path.read_bytes() != info["state_bytes"]:          # nothing moved since the fingerprint
            raise Refused("STATE_CHANGED_DURING_RUN")
        state_after = write_state(state_path, st)                    # 1. state names the latch head first
        latch_bytes = write_latch(latch_path, line)                  # 2. then the latch
    except Refused as r:
        raise Refused(r.code, EXIT_WRITE)
    except OSError:
        raise Refused("WRITE_FAILED", EXIT_WRITE)
    g = G.Gate(state_path, params_path, journal_paths)
    if g.state_error is not None or g._latch_last != (1, info["alarm"], line["h"]):
        raise Refused("VERIFY_FAILED", EXIT_WRITE)
    out = {"code": "DONE", "alarm": int(info["alarm"]), "latch_h": line["h"],
           "state16_after": sha16_bytes(state_after), "latch16": sha16_bytes(latch_bytes), "entry": e16}
    now_utc = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    rec = {"event": "sigma_latch_genesis", "ts_utc": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "zone": _zone(),
           "initiated_by": "block_run", "tool": "tools/sigma_latch_genesis.py", "task": task, "block": block,
           "confirmed_by": "operator_telegram_live", "consent_entry": e16,
           "before": {"state16": info["state16"], "journal16": info["journal16"], "latch": "absent"},
           "after": {"state16": out["state16_after"], "latch16": out["latch16"], "latch_n": 1,
                     "latch_h": line["h"], "alarm": out["alarm"]}}
    try:
        write_receipt(state_path.with_name(RECEIPT_NAME), rec)
    except OSError:
        out["code"] = "DONE_NO_RECEIPT"
    return out


# ------------------------------------------------------------------ CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sigma_latch_genesis", add_help=True)
    ap.add_argument("cmd", choices=("fingerprint", "apply"))
    ap.add_argument("--block", default="")
    ap.add_argument("--day", default="")
    ap.add_argument("--task", default=DEFAULT_TASK)
    ap.add_argument("--state", default="")
    ap.add_argument("--journal", default="")
    ap.add_argument("--params", default="")
    ap.add_argument("--db", default="")
    ap.add_argument("--pub", default=str(ROOT / sg.PUB_FILE))
    ap.add_argument("--seals", default="")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        say("SIGMA_LATCH_GENESIS ERROR code=USAGE")
        return EXIT_USAGE
    block = a.block.strip().lower()
    if not _BLOCK_SHA_RE.match(block) or not sg._BLOCK_RE.match(a.task):
        say("SIGMA_LATCH_GENESIS ERROR code=USAGE")
        return EXIT_USAGE
    sp, pp, jps = paths(a.state, a.journal, a.params)
    try:
        if a.cmd == "fingerprint":
            info = inspect(sp, pp, jps)
            key = question_key(info["state16"], info["journal16"], block)
            day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
            say(f"SIGMA_LATCH_GENESIS FINGERPRINT code=READY state={info['state16']} journal={info['journal16']} "
                f"block={block} alarm={int(info['alarm'])}")
            say(f"QUESTION {CODE} | {key} | {REASON} | {day} | {version_of(key)}")
            return EXIT_OK
        if not _DAY_RE.match(a.day) or not a.seals:
            say("SIGMA_LATCH_GENESIS ERROR code=USAGE")
            return EXIT_USAGE
        db = Path(a.db) if a.db else cs.default_db()
        out = apply(state_path=sp, params_path=pp, journal_paths=jps, block=block, day=a.day, db=db,
                    pub_file=Path(a.pub), seals=Path(a.seals), task=a.task)
    except Refused as r:
        say(f"SIGMA_LATCH_GENESIS {'FAILED' if r.rc == EXIT_WRITE else 'REFUSED'} code={r.code}")
        return r.rc
    except Exception as e:  # noqa: BLE001 -- class name only, never the text
        say(f"SIGMA_LATCH_GENESIS FAILED code=UNEXPECTED_{type(e).__name__}"[:120])
        return EXIT_WRITE
    say(f"SIGMA_LATCH_GENESIS {out['code']} code={out['code']} n=1 alarm={out['alarm']} latch_h={out['latch_h']} "
        f"state={out['state16_after']} entry={out['entry']}")
    return EXIT_RECEIPT if out["code"] == "DONE_NO_RECEIPT" else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
