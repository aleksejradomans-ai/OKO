"""consent_handler.py -- B34 addendum 1 (A2 a): the ONLY signer of consent lines -- the live consent handler.

At the moment of the Operator's live answer in Telegram (the bot's consent command calls answer_live) this function
  1. writes the journal entry (src/consent.py): source=telegram, origin=live, question_id = the allow-line key,
     question_sha16 = sha16 of the line without its entry_sha16, question_code = the line code, task = the block;
  2. only for answer 1: signs "oko-consent-v2|<block>|<issued_at>|<question_sha16>|<entry_sha16>|<version>" with the private key
     <BASE_DIR>/secrets/consent_ed25519 (with the version of the file and its own clock as issued_at) and appends the
     seal line `<key> | <block> | <issued_at> | <version> | <sig>` to the pending file of the block
     (outside git). Block scripts only CARRY that file into .github/consent_sig.txt and the
     ledger; they never read the key and never sign (they are untrusted couriers; CI checks the seal).
B34 attempt 3 (Operator Q1 / Q7): key_confirmed() / read_questions() serve the host-only bot command `/consent`
(src/consent_bot.py, Russian texts) and tools/consent_lines.py (the pinned key needs a live fingerprint confirmation).
Standard library only."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional

import consent as cs
import consent_sig as sg


def pending_path(base: Path, block: str) -> Path:
    return Path(base) / f"consent_sig_pending_{block}.txt"


def _entry_and_seal(*, secret: bytes, db: Path, key: str, reason: str, day: str, code: str, block: str, answer: int,
                    version: str) -> dict:
    """Journal entry + (for answer 1) the seal line, NOT yet written to the pending file."""
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    issued_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    v_core = (reason, day, code, "")
    entry = {"ts": now.replace(tzinfo=None).isoformat(), "source": "telegram", "question_id": key, "answer": int(answer),
             "question_sha16": sg.question_sha16(key, v_core), "question_code": code, "task": block, "origin": "live"}
    r = cs.add(entry, db, now=now.replace(tzinfo=None))
    row = next(x for x in cs.list_entries(db) if x["entry_id"] == r["entry_id"])
    e16 = row["entry_sha16"]
    if int(answer) != 1:
        return {"entry_sha16": e16, "signed": False, "line": None, "issued_at": issued_at, "seal": None}
    v = (reason, day, code, e16)
    sig = sg.sign_line(secret, block, issued_at, key, v, version)
    return {"entry_sha16": e16, "signed": True, "line": sg.full_line(key, v), "issued_at": issued_at,
            "seal": f"{key} | {block} | {issued_at} | {version} | {sig}\n"}


def _append_seals(pending_dir: Path, block: str, seals: list) -> None:
    if not seals:
        return
    p = pending_path(pending_dir, block)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(seals))                      # B38 LOW-9 / B39: one write for the whole set


def answer_live(*, secret: bytes, db: Path, pending_dir: Path, key: str, reason: str, day: str, code: str, block: str,
                answer: int, version: str) -> dict:
    """-> {entry_sha16, signed, line, issued_at}. The time is the handler's own clock (UTC, never a caller value);
    version = 32 hex of the git blob of the key's path in the snapshot the question is about."""
    r = _entry_and_seal(secret=secret, db=db, key=key, reason=reason, day=day, code=code, block=block, answer=answer,
                        version=version)
    _append_seals(pending_dir, block, [r["seal"]] if r["seal"] else [])
    return {k: r[k] for k in ("entry_sha16", "signed", "line", "issued_at")}


def answer_live_batch(*, secret: bytes, db: Path, pending_dir: Path, block: str, answer: int, items: list) -> list:
    """B39 (audit B38 LOW-9): one live answer for a set of lines [(code, key, reason, day, version)]. Every line gets its
    own journal entry; the seals are computed in memory and appended to the pending file in ONE write after the last
    line -- a failure in the middle leaves NO seal of this set (the open set stays the same, the answer can be repeated).
    -> [{code, entry_sha16, signed}]."""
    out, seals = [], []
    for code, key, reason, day, version in items:
        r = _entry_and_seal(secret=secret, db=db, key=key, reason=reason, day=day, code=code, block=block,
                            answer=answer, version=version)
        out.append({"code": code, "entry_sha16": r["entry_sha16"], "signed": r["signed"]})
        if r["seal"]:
            seals.append(r["seal"])
    _append_seals(pending_dir, block, seals)
    return out


def load_secret(path: Path) -> Optional[bytes]:
    raw = Path(path).read_text(encoding="ascii").strip()
    return bytes.fromhex(raw) if len(raw) == 64 else None


# ---------------------------------------------------------------- B34 attempt 3: the `/consent` command (Q1, Q7)
KEY_FP_CODE = "consent_key_fp"
_QLINE_FIELDS = 5                                 # code | key | reason | day | version


def fingerprint(pub: bytes) -> str:
    return sg.sha16(pub)


def key_confirmed(db: Path, pub: bytes) -> bool:
    """True when the journal (chain intact) holds a live Telegram yes for exactly this key fingerprint."""
    if not cs.verify(db)["ok"]:
        return False
    qid = "consent_pub:" + fingerprint(pub)
    rows = [r for r in cs.list_entries(db) if r["question_id"] == qid and r["question_code"] == KEY_FP_CODE]
    return bool(rows) and rows[-1]["answer"] == 1 and rows[-1]["source"] == "telegram" and rows[-1]["origin"] == "live"


def read_questions(questions_dir: Path) -> dict:
    """{code: (block, key, reason, day, version)} of every questions_<block>.txt; bad lines are skipped."""
    out = {}
    d = Path(questions_dir)
    for f in sorted(d.glob("questions_B*.txt")) if d.is_dir() else []:
        block = f.stem.split("_", 1)[1]
        if not sg._BLOCK_RE.match(block):
            continue
        for ln in f.read_text(encoding="utf-8-sig").splitlines():
            parts = [x.strip() for x in ln.split("|")]
            if ln.strip().startswith("#") or len(parts) != _QLINE_FIELDS or not sg._VER_RE.match(parts[4]):
                continue
            out[parts[0]] = (block, parts[1], parts[2], parts[3], parts[4])
    return out
