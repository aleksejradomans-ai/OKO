"""B46 (K-2): the question to the Operator about ONE audit file, and the seal file of his answer.

  python tools/audit_card.py ask  --block <Bnn> --stage-sha <40 hex> --audit FILE --questions-dir <BASE_DIR>/consent_pending
  python tools/audit_card.py seal --block <Bnn> --stage-sha <40 hex> --audit FILE --pending-dir <same folder>
                                  --db <consent.db> --out AUDIT_SEAL_<Bnn>.txt

ask:  puts the line `audit_<block> | audit:<stage>@<sha256> | <verdict> | <day> | <32 hex>` into questions_<Bnn>.txt (other
      lines stay). The Operator compares the first 16 hex of the sha256 in the bot's card with the ones the AUDITOR printed
      in his own chat, then answers `/consent audit_<block> 1`. This tool signs nothing and has no access to the key.
seal: copies the signed line and the seal of his LAST answer into the file that tools/audit_gate.py checks. No answer or
      the last answer 0 -> nothing is written, a stale seal file is removed.
One ASCII line `AUDIT_CARD ...`; exit codes 0 done, 3 STOP, 2 usage. Standard library + src/ of this repository."""
import argparse
import datetime as dt
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))        # first: src/consent.py, not tools/consent.py
import audit_gate as ag  # noqa: E402
import consent as cs  # noqa: E402
import consent_sig as sg  # noqa: E402


def read_audit(audit: Path, stage_sha: str) -> tuple:
    """-> (sha256, verdict, problem) of the audit file; the head lines are read as tools/audit_gate.py reads them."""
    if not audit.is_file():
        return "", "", "audit_missing"
    b = audit.read_bytes()
    head = [x.strip() for x in b.decode("utf-8-sig", "replace").splitlines()[:5]]
    if ag._one(head, ag._SHA40, "STAGE_SHA") != stage_sha:
        return "", "", "audit_other_stage"
    v = ag._one(head, ag._VERD, "VERDICT")
    return hashlib.sha256(b).hexdigest(), v or "", "" if v else "audit_verdict"


def _write(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, p)


def ask(a, code, key, reason, version) -> str:
    p = Path(a.questions_dir) / f"questions_{a.block}.txt"
    old = p.read_text(encoding="utf-8-sig").splitlines() if p.is_file() else []
    day = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    keep = [x for x in old if x.split("|")[0].strip() != code]
    p.parent.mkdir(parents=True, exist_ok=True)
    _write(p, "\n".join(keep + [" | ".join([code, key, reason, day, version])]) + "\n")
    return ""


def seal(a, code, key, reason, version) -> str:
    out = Path(a.out)
    out.unlink(missing_ok=True)
    if not Path(a.db).is_file() or not cs.verify(Path(a.db))["ok"]:
        return "journal_unreadable"
    rows = [r for r in cs.list_entries(Path(a.db)) if r["question_id"] == key and r["question_code"] == code]
    if not rows:
        return "no_answer"
    if rows[-1]["answer"] != 1:
        return "answer_no"
    pend = Path(a.pending_dir) / f"consent_sig_pending_{a.block}.txt"
    e16 = rows[-1]["entry_sha16"]
    for ln in reversed(pend.read_text(encoding="utf-8").splitlines() if pend.is_file() else []):
        f = [x.strip() for x in ln.split("|")]
        if len(f) == 5 and f[0] == key and f[1] == a.block and f[3] == version:
            line = [key, reason, "", code, e16]
            for day in days_near(f[2]):                    # the day of the question line is part of the signed text
                line[2] = day
                if sg.question_sha16(key, tuple(line[1:])) == rows[-1]["question_sha16"]:
                    _write(out, "LINE " + " | ".join(line) + "\nSEAL " + " | ".join(f) + "\n")
                    return ""
            return "other_question"
    return "no_seal"


def days_near(issued_at: str) -> list:
    """The question may be some days older than the answer: today and the TTL_DAYS before it."""
    d = sg._ts(issued_at).date()
    return [(d - dt.timedelta(days=i)).isoformat() for i in range(sg.TTL_DAYS + 1)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="audit_card")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, extra in (("ask", ["--questions-dir"]), ("seal", ["--pending-dir", "--db", "--out"])):
        s = sub.add_parser(name)
        for o in ["--block", "--stage-sha", "--audit"] + extra:
            s.add_argument(o, required=True)
    a = ap.parse_args(argv)
    if not re.match(r"^B[0-9]{2}[a-z]?$", a.block) or not re.match(r"^[0-9a-f]{40}$", a.stage_sha):
        ag.say("AUDIT_CARD decision=STOP reason=bad_arguments")
        return 2
    h, verdict, why = read_audit(Path(a.audit), a.stage_sha)
    if a.cmd == "seal" and why:
        Path(a.out).unlink(missing_ok=True)
    why = why or {"ask": ask, "seal": seal}[a.cmd](a, *ag.question(a.stage_sha, h, verdict, a.block))
    ag.say(f"AUDIT_CARD decision={'STOP' if why else 'OK'} step={a.cmd} reason={why or 'done'} block={a.block} "
           f"audit_sha16={h[:16] or '-'}")
    return 3 if why else 0


if __name__ == "__main__":
    sys.exit(main())
