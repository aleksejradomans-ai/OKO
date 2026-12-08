"""B35 step 1 (addendum 5): liar tests of tools/sigma_latch_genesis.py -- migration of the Sigma alarm latch.

Operator set (task_b35_FINAL_5ad372a.md section 2, step 1):
  1  no signature                       -> RED, latch not created
  2  signature for a foreign fingerprint (state / journal / block) -> RED
  3  repeat run with an existing latch  -> refused, latch bytes untouched
  4  crash between the two writes       -> next Gate start is a HALT, never a clean start
  5  mutation: signature check removed  -> test 1 goes red (proved below, plus seal / order mutations)
  +  old state + journal without latch and without the step -> SIGMA_LATCH_MISSING
  +  state with alarm = 1 -> genesis alarm = 1; after a valid step the shadow-mode gate decides without LATCH_MISSING
The Gate rule is not touched (no "create if missing" path). The signature is made by the real live handler
(consent_handler.answer_live) with a test key; only temp folders, nothing touches the network or the PC."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import consent as cs
import consent_handler as ch
import consent_sig as sg
import sigma_gate as G

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
TOOL = ROOT / "tools" / "sigma_latch_genesis.py"
SECRET = bytes(range(101, 133))
COURIER = bytes(range(7, 39))
BLOCK = "5ad372aefb1e69cf302d830f905e881fa6a3e231"
OTHER_BLOCK = "ed10936" + "0" * 33
TASK = "B35"
HALT_CODES = (G.FAULT_LATCH_TRUNCATED, G.FAULT_LATCH_MISMATCH, G.FAULT_LATCH_MISSING, G.FAULT_LATCH_CORRUPT)


def _load(text: str = None, name: str = "sigma_latch_genesis_t"):
    """The tool as a module; text = a mutated copy (ROOT pinned to this repo)."""
    if text is None:
        spec = importlib.util.spec_from_file_location(name, TOOL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    text = text.replace("ROOT = Path(__file__).resolve().parent.parent", f"ROOT = Path({str(ROOT)!r})")
    tmp = Path(tempfile.mkdtemp(prefix="b35_latch_mut_")) / (name + ".py")
    tmp.write_text(text, encoding="utf-8", newline="")
    spec = importlib.util.spec_from_file_location(name, tmp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = _load()


# ===================================================================== fixtures
def _old_install(tmp_path, alarm: bool = False, journal: bool = True) -> dict:
    """An install made before B34 attempt 3: state + journal, NO latch, no latch_n / latch_h in the state."""
    logs = tmp_path / "logs"
    logs.mkdir()
    sp, jp = logs / "sigma_state.json", logs / "sigma_shadow.jsonl"
    jps = [jp.with_name(jp.name + ".1"), jp]
    g = G.Gate(sp, G.DEFAULT_PARAMS, jps)
    seq = g.next_seq()
    st = json.loads(sp.read_text(encoding="utf-8"))
    st.pop("latch_n", None)
    st.pop("latch_h", None)
    if alarm:
        st["integrator"].update({"alarm": True, "d": 1.0, "k_high": 1})
    sp.write_text(json.dumps(st, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8",
                  newline="")
    (logs / G.LATCH_NAME).unlink()
    if journal:
        jp.write_text("".join(json.dumps({"step": s, "ts": 1763600000000 + i, "seq": seq}) + "\n"
                              for i, s in enumerate(("send", "readback", "outcome"))), encoding="utf-8", newline="")
    G.reset()
    return {"state": sp, "journal": jp, "jps": jps, "latch": logs / G.LATCH_NAME, "logs": logs}


def _fp(inst) -> tuple:
    return T.sha16_bytes(inst["state"].read_bytes()), T.journal_tail_sha16(inst["jps"])


def _consent(tmp_path, key: str, *, answer: int = 1, task: str = TASK, signer: bytes = SECRET,
             confirm: bool = True, day: str = None) -> dict:
    """The Operator's live answer through the REAL handler (consent_handler.answer_live), key confirmed live."""
    c = tmp_path / "consent"
    c.mkdir(exist_ok=True)
    db, pend = c / "consent.db", c / "pending"
    pub = c / "consent_pub.txt"
    pub.write_text(sg.render_pub(sg.public_key(SECRET)), encoding="ascii", newline="")
    day = day or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    if confirm:
        p = sg.public_key(SECRET)
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None)
        cs.add({"ts": (now - dt.timedelta(minutes=5)).isoformat(), "source": "telegram",
                "question_id": "consent_pub:" + ch.fingerprint(p), "answer": 1,
                "question_sha16": sg.sha16(p.hex().encode("ascii")), "question_code": ch.KEY_FP_CODE, "task": task,
                "origin": "live"}, db, now=now)
    if answer is not None:
        ch.answer_live(secret=signer, db=db, pending_dir=pend, key=key, reason=T.REASON, day=day, code=T.CODE,
                       block=task, answer=answer, version=T.version_of(key))
    return {"db": db, "pub": pub, "seals": ch.pending_path(pend, TASK), "day": day}


def _apply(inst, con, block: str = BLOCK, mod=None):
    m = mod or T
    try:
        return 0, m.apply(state_path=inst["state"], params_path=G.DEFAULT_PARAMS, journal_paths=inst["jps"],
                          block=block, day=con["day"], db=con["db"], pub_file=con["pub"], seals=con["seals"], task=TASK)
    except m.Refused as r:
        return r.rc, r.code


def _good(tmp_path, alarm: bool = False):
    inst = _old_install(tmp_path, alarm=alarm)
    s16, j16 = _fp(inst)
    con = _consent(tmp_path, T.question_key(s16, j16, BLOCK))
    return inst, con


def _gate(inst):
    return G.Gate(inst["state"], G.DEFAULT_PARAMS, inst["jps"])


# ===================================================================== the problem (without the step)
def test_b35s1_old_install_without_the_step_is_latch_missing(tmp_path):
    inst = _old_install(tmp_path)
    g = _gate(inst)
    assert g.state_error == G.FAULT_LATCH_MISSING and not inst["latch"].exists()
    v = g.before("amb_brighter", "verified", 1, None)
    assert v.outcome == "HALT" and v.why == G.FAULT_LATCH_MISSING and not inst["latch"].exists()


def test_b35s1_valid_step_then_shadow_gate_decides_without_latch_missing(tmp_path, monkeypatch):
    monkeypatch.delenv(G.LIVE_ENV, raising=False)
    inst, con = _good(tmp_path)
    rc, out = _apply(inst, con)
    assert rc == 0 and out["code"] == "DONE" and out["alarm"] == 0, out
    line = json.loads(inst["latch"].read_text(encoding="utf-8").splitlines()[0])
    assert line["n"] == 1 and line["prev"] == G.LATCH_GENESIS and line["alarm"] == 0 and line["h"] == out["latch_h"]
    st = json.loads(inst["state"].read_text(encoding="utf-8"))
    assert st["latch_n"] == 1 and st["latch_h"] == out["latch_h"]
    for _ in range(2):                                         # decision + restart: clean both times
        g = _gate(inst)
        assert g.state_error is None
        v = g.before("amb_brighter", "verified", 1, None)
        assert v.why not in HALT_CODES and v.live is False and v.alarm is False, v
    rec = json.loads((inst["logs"] / T.RECEIPT_NAME).read_text(encoding="ascii").splitlines()[-1])
    assert rec["ts_utc"].endswith("Z") and rec["zone"].startswith("UTC") and rec["before"]["latch"] == "absent"
    assert rec["consent_entry"] == out["entry"] and rec["after"]["latch_h"] == out["latch_h"]
    assert rec["initiated_by"] and rec["confirmed_by"] == "operator_telegram_live"


def test_b35s1_alarm_1_state_gives_genesis_alarm_1(tmp_path):
    inst, con = _good(tmp_path, alarm=True)
    rc, out = _apply(inst, con)
    assert rc == 0 and out["alarm"] == 1
    assert json.loads(inst["latch"].read_text(encoding="utf-8"))["alarm"] == 1
    g = _gate(inst)
    assert g.state_error is None and g.integ.alarm is True and g._latch_last[1] is True


# ===================================================================== 1. no signature
def _case_no_signature(tmp_path, mod=None):
    inst = _old_install(tmp_path)
    before = inst["state"].read_bytes()
    con = _consent(tmp_path, "unused", answer=None)            # key confirmed, but no answer, no seal
    rc, code = _apply(inst, con, mod=mod)
    assert rc == T.EXIT_CONSENT and code == "CONSENT_NO_ENTRY", (rc, code)
    assert not inst["latch"].exists() and inst["state"].read_bytes() == before
    assert _gate(inst).state_error == G.FAULT_LATCH_MISSING


def test_b35s1_liar_1_no_signature_is_red_and_no_latch(tmp_path):
    _case_no_signature(tmp_path)


@pytest.mark.parametrize("case,want", [
    ("answer_0", "CONSENT_ANSWER_0"),                          # the Operator said no: entry, no seal
    ("no_seal", "CONSENT_NO_SEAL"),                            # entry 1 but the seal file is gone
    ("courier_seal", "CONSENT_BAD_SEAL"),                      # seal made with another key
    ("key_not_confirmed", "CONSENT_KEY_NOT_CONFIRMED"),
    ("other_task", "CONSENT_ENTRY_OF_ANOTHER_BLOCK"),
    ("other_day", "CONSENT_QUESTION_SHA16_IS_NOT_THE_LINE"),
])
def test_b35s1_liar_1b_no_valid_signature_classes_are_red(tmp_path, case, want):
    inst = _old_install(tmp_path)
    before = inst["state"].read_bytes()
    key = T.question_key(*_fp(inst), BLOCK)
    kw = {"answer_0": dict(answer=0), "courier_seal": dict(signer=COURIER), "key_not_confirmed": dict(confirm=False),
          "other_task": dict(task="B34")}.get(case, {})
    con = _consent(tmp_path, key, **kw)
    if case == "no_seal":
        con["seals"].unlink()
    if case == "other_day":
        con["day"] = "2026-01-01"
    rc, code = _apply(inst, con)
    assert rc == T.EXIT_CONSENT and code == want, (rc, code)
    assert not inst["latch"].exists() and inst["state"].read_bytes() == before


# ===================================================================== 2. foreign fingerprint
@pytest.mark.parametrize("which", ["state", "journal", "block"])
def test_b35s1_liar_2_signature_for_a_foreign_fingerprint_is_red(tmp_path, which):
    inst = _old_install(tmp_path)
    s16, j16 = _fp(inst)
    before = inst["state"].read_bytes()
    signed = T.question_key("f" * 16 if which == "state" else s16, "e" * 16 if which == "journal" else j16,
                            OTHER_BLOCK if which == "block" else BLOCK)
    con = _consent(tmp_path, signed)
    rc, code = _apply(inst, con)
    assert rc == T.EXIT_CONSENT and code == "CONSENT_NO_ENTRY", (rc, code)
    assert not inst["latch"].exists() and inst["state"].read_bytes() == before


@pytest.mark.parametrize("move", ["state", "journal"])
def test_b35s1_liar_2b_state_or_journal_moved_after_the_signature_is_red(tmp_path, move):
    inst, con = _good(tmp_path)
    if move == "state":
        st = json.loads(inst["state"].read_text(encoding="utf-8"))
        st["last_seq"] += 1
        inst["state"].write_text(json.dumps(st, separators=(",", ":"), sort_keys=True), encoding="utf-8", newline="")
    else:
        with open(inst["journal"], "ab") as fh:
            fh.write(b'{"step":"send","ts":1763600000999}\n')
    rc, code = _apply(inst, con)
    assert rc == T.EXIT_CONSENT and code == "CONSENT_NO_ENTRY" and not inst["latch"].exists()


# ===================================================================== 3. repeat
def test_b35s1_liar_3_repeat_with_an_existing_latch_is_refused_untouched(tmp_path):
    inst, con = _good(tmp_path)
    assert _apply(inst, con)[0] == 0
    latch, state = inst["latch"].read_bytes(), inst["state"].read_bytes()
    con2 = _consent(tmp_path, T.question_key(*_fp(inst), BLOCK))   # even a fresh valid signature for the new state
    rc, code = _apply(inst, con2)
    assert rc == T.EXIT_REFUSED and code == "LATCH_EXISTS"
    assert inst["latch"].read_bytes() == latch and inst["state"].read_bytes() == state


def test_b35s1_liar_3b_new_install_or_history_or_sticky_is_refused(tmp_path):
    t = tmp_path / "a"
    t.mkdir()
    con = _consent(t, "x", answer=None)
    rc, code = _apply({"state": t / "sigma_state.json", "jps": [t / "j.1", t / "j"]}, con)
    assert rc == T.EXIT_REFUSED and code == "STATE_MISSING" and not (t / G.LATCH_NAME).exists()
    for name, patch, want in [("b", {"latch_n": 3, "latch_h": "a" * 16}, "STATE_HAS_LATCH_HISTORY"),
                              ("c", {"state_error": G.FAULT_LATCH_MISSING, "integrator": None}, "STATE_STICKY_FAULT")]:
        d = tmp_path / name
        d.mkdir()
        inst = _old_install(d)
        st = json.loads(inst["state"].read_text(encoding="utf-8"))
        st.update(patch)
        inst["state"].write_text(json.dumps(st, sort_keys=True), encoding="utf-8", newline="")
        rc, code = _apply(inst, _consent(d, T.question_key(*_fp(inst), BLOCK)))
        assert rc == T.EXIT_REFUSED and code == want and not inst["latch"].exists(), (name, code)


def test_b35s1_liar_3c_torn_journal_is_refused(tmp_path):
    inst = _old_install(tmp_path)
    with open(inst["journal"], "ab") as fh:
        fh.write(b'{"step":"send","ts":17')
    rc, code = _apply(inst, _consent(tmp_path, T.question_key(*_fp(inst), BLOCK)))
    assert rc == T.EXIT_REFUSED and code == "JOURNAL_TORN_TAIL" and not inst["latch"].exists()


# ===================================================================== 4. crash between the writes
def _crash_after_first_write(inst, con, mod):
    calls = []
    real_state, real_latch = mod.write_state, mod.write_latch

    def boom(*a, **k):
        raise OSError("injected")

    def first_state(*a, **k):
        calls.append("state")
        r = real_state(*a, **k)
        mod.write_latch = boom
        return r

    def first_latch(*a, **k):
        calls.append("latch")
        r = real_latch(*a, **k)
        mod.write_state = boom
        return r
    mod.write_state, mod.write_latch = first_state, first_latch
    try:
        return _apply(inst, con, mod=mod), calls
    finally:
        mod.write_state, mod.write_latch = real_state, real_latch


def _case_crash(tmp_path, mod):
    inst, con = _good(tmp_path)
    (rc, code), calls = _crash_after_first_write(inst, con, mod)
    assert rc == mod.EXIT_WRITE and code == "WRITE_FAILED" and len(calls) == 1, (rc, code, calls)
    for _ in range(2):                                         # restart twice: never a clean start
        g = _gate(inst)
        v = g.before("amb_brighter", "verified", 1, None)     # before() saves: the HALT becomes sticky
        assert g.state_error in HALT_CODES and v.outcome == "HALT" and v.why in HALT_CODES and v.alarm is True, v
    return inst


def test_b35s1_liar_4_crash_between_latch_and_state_write_is_halt(tmp_path):
    inst = _case_crash(tmp_path, T)
    st = json.loads(inst["state"].read_text(encoding="utf-8"))
    assert st["state_error"] == G.FAULT_LATCH_MISSING           # the state named the head, the latch never came


def test_b35s1_liar_4b_torn_latch_write_is_halt(tmp_path, monkeypatch):
    inst, con = _good(tmp_path)

    def torn(path, line):
        path.write_bytes(json.dumps(line, sort_keys=True).encode("utf-8")[:20])
        raise OSError("torn")
    monkeypatch.setattr(T, "write_latch", torn)
    assert _apply(inst, con)[0] == T.EXIT_WRITE
    v = _gate(inst).before("amb_brighter", "verified", 1, None)
    assert v.outcome == "HALT" and v.why == G.FAULT_LATCH_CORRUPT


def test_b35s1_4c_crashed_genesis_can_be_redone_only_with_a_new_signature(tmp_path):
    """After the crash (state names head n=1, no latch, no bot start in between) the old 'yes' fits nothing; a new
    signature for the NEW state fingerprint completes the migration."""
    inst, con = _good(tmp_path)
    _crash_after_first_write(inst, con, T)
    G.reset()
    rc, code = _apply(inst, con)
    assert rc == T.EXIT_CONSENT and code == "CONSENT_NO_ENTRY"
    rc, out = _apply(inst, _consent(tmp_path, T.question_key(*_fp(inst), BLOCK)))
    assert rc == 0 and _gate(inst).state_error is None


# ===================================================================== 5. mutations
def test_b35s1_mutation_5_signature_check_removed_makes_test_1_red(tmp_path, monkeypatch):
    monkeypatch.setattr(T, "check_consent", lambda **k: "0" * 16)
    with pytest.raises(AssertionError):
        _case_no_signature(tmp_path)


def test_b35s1_mutation_5b_seal_verify_removed_makes_courier_seal_green(tmp_path):
    src = TOOL.read_text(encoding="utf-8")
    needle = "if not sg.verify(pub, sg.payload(block, issued, key, v, ver), sig):"
    assert src.count(needle) == 1
    mut = _load(src.replace(needle, "if False:"), "sigma_latch_genesis_m5b")
    inst = _old_install(tmp_path)
    con = _consent(tmp_path, mut.question_key(*_fp(inst), BLOCK), signer=COURIER)
    rc, out = _apply(inst, con, mod=mut)
    assert rc == 0                                             # the mutant accepts a courier seal -> 1b is the catcher


def test_b35s1_mutation_5c_latch_first_order_makes_crash_green(tmp_path):
    """Reverse order (latch, then state): a crash after the latch write is a CLEAN start -> test 4 catches it."""
    src = TOOL.read_text(encoding="utf-8")
    a = "        state_after = write_state(state_path, st)                    # 1. state names the latch head first\n"
    b = "        latch_bytes = write_latch(latch_path, line)                  # 2. then the latch\n"
    assert src.count(a + b) == 1
    mut = _load(src.replace(a + b, b + a), "sigma_latch_genesis_m5c")
    with pytest.raises(AssertionError):
        _case_crash(tmp_path, mut)


def test_b35s1_gate_rule_unchanged_no_create_if_missing_path():
    """The Gate keeps LATCH_MISSING for state/journal without latch; the only genesis inside the Gate is the new
    install (no state, no journal)."""
    body = Path(G.__file__).read_text(encoding="utf-8")
    assert body.count("self._latch_append(False)") == 1
    assert "if state_existed or journal_max_seq(self.journal_paths) is not None:" in body


# ===================================================================== CLI: codes only
def test_b35s1_cli_prints_codes_and_fingerprints_only(tmp_path):
    inst, con = _good(tmp_path)
    base = [sys.executable, "-I", str(TOOL)]
    loc = ["--state", str(inst["state"]), "--journal", str(inst["journal"]), "--params", str(G.DEFAULT_PARAMS)]
    r = subprocess.run(base + ["fingerprint", "--block", BLOCK] + loc, capture_output=True)
    out = r.stdout.decode("ascii")
    s16, j16 = _fp(inst)
    assert r.returncode == 0 and f"state={s16}" in out and f"journal={j16}" in out
    q = [x for x in out.splitlines() if x.startswith("QUESTION ")][0][9:]
    parts = [x.strip() for x in q.split("|")]
    assert parts[0] == T.CODE and parts[1] == T.question_key(s16, j16, BLOCK) and parts[4] == T.version_of(parts[1])
    bad = subprocess.run(base + ["apply", "--block", BLOCK, "--day", con["day"], "--seals", str(tmp_path / "none"),
                                 "--db", str(con["db"]), "--pub", str(con["pub"])] + loc, capture_output=True)
    assert bad.returncode == T.EXIT_CONSENT and b"code=CONSENT_NO_SEAL" in bad.stdout
    ok = subprocess.run(base + ["apply", "--block", BLOCK, "--day", con["day"], "--seals", str(con["seals"]),
                                "--db", str(con["db"]), "--pub", str(con["pub"])] + loc, capture_output=True)
    assert ok.returncode == 0 and b"SIGMA_LATCH_GENESIS DONE" in ok.stdout, ok.stdout
    for res in (r, bad, ok):
        txt = res.stdout.decode("ascii") + res.stderr.decode("ascii", "replace")
        assert str(tmp_path) not in txt and "Traceback" not in txt and txt.isascii()
    again = subprocess.run(base + ["apply", "--block", BLOCK, "--day", con["day"], "--seals", str(con["seals"]),
                                   "--db", str(con["db"]), "--pub", str(con["pub"])] + loc, capture_output=True)
    assert again.returncode == T.EXIT_REFUSED and b"code=LATCH_EXISTS" in again.stdout
    usage = subprocess.run(base + ["apply", "--block", "not-a-sha"] + loc, capture_output=True)
    assert usage.returncode == T.EXIT_USAGE
