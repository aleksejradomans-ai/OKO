"""B46 / K-2 part (b) (MEDIUM): an audit file opens the promote only with the Operator's seal of exactly this file.

Invariant: audit_gate says GO only when AUDIT_SEAL_<block>.txt holds a valid Ed25519 seal of the Operator's `1` for this
stage SHA, this sha256 of the audit, this verdict and this block, inside the TTL. Not claimed here: part (a) -- a program
that can read the key on the same PC. Keys below are made up; the answers go through the real consent_bot command."""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import consent as cs
import consent_bot
import consent_handler as ch
import consent_sig as sg

ROOT = Path(__file__).resolve().parent.parent
GATE, CARD = ROOT / "tools" / "audit_gate.py", ROOT / "tools" / "audit_card.py"
SECRET = bytes(range(32))
STAGE = "0123456789abcdef0123456789abcdef01234567"
NOW = dt.datetime(2027, 1, 15, 8, 0, 0, tzinfo=dt.timezone.utc)          # = 1_800_000_000, the Clock of test_b35_kpp


# ------------------------------------------------------------------ helpers shared with the older gate / KPP tests
def write_pub(path: Path, secret: bytes = SECRET) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sg.render_pub(sg.public_key(secret)), encoding="ascii")
    return path


def wire(env) -> None:
    """The KPP of the test looks into a folder and at a key of its own (outside the exchange folder)."""
    env.audits, env.pub = env.tmp / "audits", write_pub(env.tmp / "consent_pub.txt")
    env.k.audit_dir, env.k.pub_file = env.audits, env.pub


def seal_text(stage: str, audit_sha256: str, verdict: str, block: str, *, issued: dt.datetime, secret: bytes = SECRET) -> str:
    """The two lines of AUDIT_SEAL_<block>.txt as the consent handler would sign them (a made-up journal entry)."""
    ts = issued.strftime("%Y-%m-%dT%H:%M:%SZ")
    key = f"audit:{stage}@{audit_sha256}"
    v = (verdict, issued.strftime("%Y-%m-%d"), f"audit_{block.lower()}", "e" * 16)
    ver = audit_sha256[:32]
    return f"LINE {sg.full_line(key, v)}\nSEAL {key} | {block} | {ts} | {ver} | {sg.sign_line(secret, block, ts, key, v, ver)}\n"


def live_seal(folder: Path, stage: str, audit_sha256: str, verdict: str, block: str) -> str:
    """The same two lines made by the real live handler (its own clock), for a gate that runs as a separate process."""
    key = f"audit:{stage}@{audit_sha256}"
    r = ch.answer_live(secret=SECRET, db=folder / "seal_journal.db", pending_dir=folder / "seal_pending", key=key,
                       reason=verdict, day="2026-12-25", code=f"audit_{block.lower()}", block=block, answer=1,
                       version=audit_sha256[:32])
    return f"LINE {r['line']}\nSEAL " + ch.pending_path(folder / "seal_pending", block).read_text("utf-8").splitlines()[-1] + "\n"


def open_gate(block_dir: Path, audit_dir: Path, task: str, stage: str, issued: dt.datetime, verdict: str = "PASS") -> Path:
    """A real audit file, the gate file and the seal of one block. -> the gate file."""
    audit_dir.mkdir(parents=True, exist_ok=True)
    body = f"STAGE_SHA {stage}\nVERDICT {verdict}\n\n# audit of {task}\n".encode("ascii")
    (audit_dir / f"{task}_audit.md").write_bytes(body)
    h = hashlib.sha256(body).hexdigest()
    (block_dir / f"AUDIT_SEAL_{task}.txt").write_text(seal_text(stage, h, verdict, task, issued=issued), encoding="ascii")
    g = block_dir / f"AUDIT_GATE_{task}.txt"
    g.write_text(f"STAGE_SHA {stage}\nVERDICT {verdict}\nAUDIT_SHA256 {h}\n", encoding="ascii")
    return g


def run(*args) -> tuple:
    r = subprocess.run([sys.executable, "-I", *map(str, args)], capture_output=True, timeout=120)
    assert b"Traceback" not in r.stderr, r.stderr
    return r.returncode, r.stdout.decode("ascii")


class Box:
    """One PC in a folder: the key, the journal, the pending folder, the audit; the Operator answers through the bot."""

    def __init__(self, tmp: Path):
        self.d, self.block = tmp, "B46"
        self.pend, self.db, self.key = tmp / "pend", tmp / "consent.db", tmp / "key"
        self.key.write_text(SECRET.hex(), encoding="ascii")
        self.pub = write_pub(tmp / "pub.txt")
        self.audit = tmp / "audits" / "B46_audit.md"
        self.audit.parent.mkdir()
        self.audit.write_text(f"STAGE_SHA {STAGE}\nVERDICT PASS_WITH_GAPS\n\n# body\n", encoding="utf-8", newline="\n")
        self.seal = tmp / "AUDIT_SEAL_B46.txt"
        self.bot("key", ch.fingerprint(sg.public_key(SECRET)), "1")

    def bot(self, *a) -> str:
        return consent_bot.telegram_command(list(a), is_host=True, channel="telegram", secret_path=self.key, db=self.db,
                                            pending_dir=self.pend, questions_dir=self.pend)

    def card(self, cmd, audit=None) -> tuple:
        tail = ["--questions-dir", self.pend] if cmd == "ask" else ["--pending-dir", self.pend, "--db", self.db,
                                                                   "--out", self.seal]
        return run(CARD, cmd, "--block", "B46", "--stage-sha", STAGE, "--audit", audit or self.audit, *tail)

    def gate(self, stage=STAGE, block="B46", pub=None) -> tuple:
        g = self.d / "AUDIT_GATE.txt"
        g.write_text(f"STAGE_SHA {stage}\nVERDICT PASS_WITH_GAPS\nAUDIT_SHA256 "
                     f"{hashlib.sha256(self.audit.read_bytes()).hexdigest()}\n", encoding="ascii")
        return run(GATE, "--gate", g, "--audit-dir", self.audit.parent, "--stage-sha", stage, "--block", block,
                   "--seal", self.seal, "--pub", pub or self.pub)


    def gate_at(self, now=None, pub=None) -> str:
        """The same check with a given clock. -> the reason ('' = GO)."""
        spec = importlib.util.spec_from_file_location("b46_audit_gate", GATE)
        ag = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ag)
        g = self.d / "AUDIT_GATE.txt"
        g.write_text(f"STAGE_SHA {STAGE}\nVERDICT PASS_WITH_GAPS\nAUDIT_SHA256 "
                     f"{hashlib.sha256(self.audit.read_bytes()).hexdigest()}\n", encoding="ascii")
        return ag.check(g, self.audit.parent, STAGE, block="B46", seal=self.seal, pub=pub or self.pub, now=now or NOW)[0]


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


# ------------------------------------------------------------------ the whole way
def test_b46_k2_g1_the_operator_answer_opens_the_gate(box):
    rc, out = box.card("ask")
    sha16 = hashlib.sha256(box.audit.read_bytes()).hexdigest()[:16]
    assert rc == 0 and f"audit_sha16={sha16}" in out
    shown = box.bot("audit_b46")
    assert STAGE in shown and "@" + sha16 in shown and "PASS_WITH_GAPS" in shown     # what the Operator compares
    assert "да, печать записана" in box.bot("audit_b46", "1")
    assert box.card("seal")[0] == 0
    rc, out = box.gate()
    assert rc == 0 and "decision=GO reason=audit_file_sealed" in out


def test_b46_k2_r1_a_made_up_audit_without_an_answer_stops(box):
    """The attack of the finding: three right lines and a gate that points to them."""
    rc, out = box.gate()
    assert rc == 3 and "reason=seal_missing" in out


@pytest.mark.parametrize("answer,why", [(None, "no_answer"), ("0", "answer_no")])
def test_b46_k2_r2_no_yes_no_seal_file(box, answer, why):
    box.card("ask")
    if answer:
        box.bot("audit_b46", answer)
    box.seal.write_text("stale\n", encoding="ascii")
    rc, out = box.card("seal")
    assert rc == 3 and f"reason={why}" in out and not box.seal.exists()
    assert "reason=seal_missing" in box.gate()[1]


def test_b46_k2_r3_a_later_no_takes_the_yes_back(box):
    box.card("ask")
    box.bot("audit_b46", "1")
    box.bot("audit_b46", "0")
    assert "reason=answer_no" in box.card("seal")[1]


def test_b46_k2_r4_the_audit_changed_after_the_answer(box):
    box.card("ask")
    box.bot("audit_b46", "1")
    assert box.card("seal")[0] == 0
    box.audit.write_bytes(box.audit.read_bytes() + b"one more line\n")               # the gate file follows the new bytes
    rc, out = box.gate()
    assert rc == 3 and "reason=seal_other_audit" in out
    assert "reason=no_answer" in box.card("seal")[1]


def _put(box, **kw):
    a = dict(stage=STAGE, audit_sha256=hashlib.sha256(box.audit.read_bytes()).hexdigest(), verdict="PASS_WITH_GAPS", block="B46",
             issued=NOW)
    box.seal.write_text(seal_text(**{**a, **kw}), encoding="ascii")


@pytest.mark.parametrize("kw,why", [
    (dict(secret=bytes(32)), "seal_bad_signature"), (dict(block="B45"), "seal_other_audit"),
    (dict(stage="f" * 40), "seal_other_audit"), (dict(audit_sha256="a" * 64), "seal_other_audit"),
    (dict(verdict="PASS"), "seal_other_audit"), (dict(issued=NOW - dt.timedelta(days=8)), "seal_expired"),
    (dict(issued=NOW + dt.timedelta(hours=2)), "seal_in_future"),
    (dict(issued=NOW - dt.timedelta(days=6, hours=23)), ""), (dict(), "")])
def test_b46_k2_r5_a_seal_of_something_else(box, kw, why):
    _put(box, **kw)
    assert box.gate_at() == why


@pytest.mark.parametrize("old,new,why", [
    (" | B46 | ", " | B45 | ", "seal_other_block"), ("PASS_WITH_GAPS", "PASS", "seal_other_audit"),
    ("e" * 16, "d" * 16, "seal_bad_signature"), ("SEAL ", "SEAL x", "seal_other_audit"), ("LINE ", "LINES ", "seal_lines")])
def test_b46_k2_r6_an_edited_seal_file(box, old, new, why):
    _put(box)
    t = box.seal.read_text(encoding="ascii")
    assert old in t
    box.seal.write_text(t.replace(old, new), encoding="ascii")
    assert box.gate_at() == why


def test_b46_k2_r7_two_seals_or_an_impossible_date_are_not_read(box):
    _put(box)
    t = box.seal.read_text(encoding="ascii")
    box.seal.write_text(t + t, encoding="ascii")
    assert box.gate_at() == "seal_lines"
    h = hashlib.sha256(box.audit.read_bytes()).hexdigest()
    key, ts = f"audit:{STAGE}@{h}", "2026-02-31T00:00:00Z"
    v = ("PASS_WITH_GAPS", "2026-02-28", "audit_b46", "e" * 16)
    box.seal.write_text(f"LINE {sg.full_line(key, v)}\nSEAL {key} | B46 | {ts} | {h[:32]} | "
                        f"{sg.sign_line(SECRET, 'B46', ts, key, v, h[:32])}\n", encoding="ascii")
    assert box.gate_at() == "seal_lines"


def test_b46_k2_r8_no_key_or_no_verifier_is_a_stop(box, tmp_path):
    _put(box)
    assert box.gate_at(pub=tmp_path / "absent.txt") == "seal_no_public_key"
    alone = tmp_path / "alone" / "tools" / "audit_gate.py"
    alone.parent.mkdir(parents=True)
    shutil.copy(GATE, alone)
    h = hashlib.sha256(box.audit.read_bytes()).hexdigest()
    g = tmp_path / "g.txt"
    g.write_text(f"STAGE_SHA {STAGE}\nVERDICT PASS_WITH_GAPS\nAUDIT_SHA256 {h}\n", encoding="ascii")
    rc, out = run(alone, "--gate", g, "--audit-dir", box.audit.parent, "--stage-sha", STAGE, "--block", "B46", "--seal",
                  box.seal, "--pub", box.pub)
    assert rc == 3 and "reason=seal_no_verifier" in out


def test_b46_k2_r9_the_card_refuses_an_audit_of_another_stage(box):
    box.audit.write_text(f"STAGE_SHA {'9' * 40}\nVERDICT PASS\n", encoding="ascii")
    rc, out = box.card("ask")
    assert rc == 3 and "reason=audit_other_stage" in out and not (box.pend / "questions_B46.txt").exists()


def test_b46_k2_r10_the_question_keeps_the_other_lines_and_replaces_its_own(box):
    q = box.pend / "questions_B46.txt"
    q.parent.mkdir(exist_ok=True)
    q.write_text("other | k:src/x.py | r | 2026-12-25 | " + "a" * 32 + "\n", encoding="utf-8")
    box.card("ask")
    box.audit.write_bytes(box.audit.read_bytes() + b"v2\n")
    box.card("ask")
    ls = q.read_text(encoding="utf-8").splitlines()
    assert len(ls) == 2 and ls[0].startswith("other |") and hashlib.sha256(box.audit.read_bytes()).hexdigest() in ls[1]


def test_b46_k2_r11_an_extra_line_in_the_seal_file_is_a_stop(box):
    _put(box)
    box.seal.write_text(box.seal.read_text(encoding="ascii") + "NOTE trust me\n", encoding="ascii")
    assert box.gate_at() == "seal_lines"


def test_b46_k2_r12_a_stale_seal_goes_when_the_audit_is_not_readable(box):
    _put(box)
    box.audit.unlink()
    rc, out = box.card("seal")
    assert rc == 3 and "reason=audit_missing" in out and not box.seal.exists()


def test_b46_k2_r13_a_journal_with_a_broken_chain_gives_no_seal(box):
    import sqlite3
    box.card("ask")
    box.bot("audit_b46", "0")
    con = sqlite3.connect(str(box.db))
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    t = next(x for x in tables if "answer" in [c[1] for c in con.execute(f"PRAGMA table_info({x})")])
    for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
        con.execute(f"DROP TRIGGER {n}")
    con.execute(f"UPDATE {t} SET answer = 1 WHERE question_code = 'audit_b46'")      # 0 turned into 1 behind the chain
    con.commit()
    con.close()
    assert "reason=journal_unreadable" in box.card("seal")[1]
