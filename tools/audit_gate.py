"""B34 addendum 1 (A4, R4/R2): the promote gate is bound to the REAL audit file, not to the words of a courier.

  python tools/audit_gate.py --gate AUDIT_GATE_<block>.txt --audit-dir <folder of the audit files> --stage-sha <40 hex>
                             --block <Bnn> --seal AUDIT_SEAL_<block>.txt [--pub .github/consent_pub.txt]

The gate file (written by the audit side, never by a block script) has exactly one line each: `STAGE_SHA <40 hex>`, `VERDICT PASS` or
`VERDICT PASS_WITH_GAPS`, `AUDIT_SHA256 <64 hex>`. GO only when: the gate STAGE_SHA = --stage-sha; a file in --audit-dir
has exactly that sha256 (recomputed here from the bytes); the audit file itself starts with the same `STAGE_SHA` and
`VERDICT` lines (the verdict is read from the audit, the gate only points to it). Anything else -> STOP.

B46 (K-2, part b): the binding above accepts ANY file with the right lines, so GO also needs the Operator's seal of THIS
file: his Telegram answer `/consent audit_<block> 1` to the question line (tools/audit_card.py)
  audit_<block> | audit:<stage_sha>@<sha256 of the audit> | <verdict> | <day> | <first 32 hex of that sha256>
AUDIT_SEAL_<block>.txt carries two lines, `LINE <the signed line>` and `SEAL <the seal line>` (formats: consent_sig.py);
the seal is checked with the public key, for this stage, file, verdict and block, not older than consent_sig.TTL_DAYS.
Limit (K-2, part a, OPEN): the key lies on the same PC; a program under the account that can read it can sign itself.
Output: one ASCII line `AUDIT_GATE decision=GO|STOP reason=<code> ...`. Exit codes: 0 GO, 3 STOP, 2 usage.
Standard library + src/consent_sig.py of the same repository (absent -> STOP); writes nothing."""
import argparse
import datetime as dt
import hashlib
import importlib.util
import re
import sys
from pathlib import Path

_SHA40 = re.compile(r"^STAGE_SHA ([0-9a-f]{40})$")
_VERD = re.compile(r"^VERDICT (PASS|PASS_WITH_GAPS)$")
ROOT = Path(__file__).resolve().parent.parent
_A256 = re.compile(r"^AUDIT_SHA256 ([0-9a-f]{64})$")


def say(s: str) -> None:
    sys.stdout.buffer.write((s + "\n").encode("ascii", "backslashreplace"))


def _one(lines: list, rx, prefix: str):
    hits = [ln for ln in lines if ln.startswith(prefix)]
    if len(hits) != 1:
        return None
    m = rx.match(hits[0])
    return m.group(1) if m else None


def consent_sig():
    """src/consent_sig.py next to this tool, loaded by its path (the tool runs with -I); None when it is absent."""
    p = ROOT / "src" / "consent_sig.py"
    if not p.is_file():
        return None
    spec = importlib.util.spec_from_file_location("oko_gate_consent_sig", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def question(stage_sha: str, audit_sha256: str, verdict: str, block: str) -> tuple:
    """-> (code, key, reason, version) of the question line about one audit file."""
    return f"audit_{block.lower()}", f"audit:{stage_sha}@{audit_sha256}", verdict, audit_sha256[:32]


def seal_problem(seal: Path, pub: Path, stage_sha: str, audit_sha256: str, verdict: str, block: str, now=None) -> str:
    """'' when the seal file holds the Operator's yes to exactly this audit; else the reason of the STOP."""
    sg = consent_sig()
    if sg is None:
        return "seal_no_verifier"
    if not Path(seal).is_file():
        return "seal_missing"
    ls = [x.strip() for x in Path(seal).read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    line = [x[5:] for x in ls if x.startswith("LINE ")]
    sigs, errs = sg.parse_sigs([x[5:] for x in ls if x.startswith("SEAL ")])
    f = [x.strip() for x in line[0].split("|")] if len(line) == 1 else []
    if len(ls) != 2 or len(f) != 5 or errs or len(sigs) != 1:
        return "seal_lines"
    key = Path(pub).read_text(encoding="utf-8-sig").splitlines() if Path(pub).is_file() else []
    k, _errs = sg.parse_pub(key)
    if k is None:
        return "seal_no_public_key"
    code, q_key, reason, version = question(stage_sha, audit_sha256, verdict, block)
    if (f[0], f[1], f[3]) != (q_key, reason, code) or q_key not in sigs:
        return "seal_other_audit"
    s_block, issued, s_ver, sig = sigs[q_key]
    if s_block != block or s_ver != version:
        return "seal_other_block" if s_block != block else "seal_other_audit"
    if not sg.verify(k, sg.payload(block, issued, q_key, tuple(f[1:]), version), sig):
        return "seal_bad_signature"
    try:
        age = ((now or dt.datetime.now(dt.timezone.utc)) - sg._ts(issued)).total_seconds()
    except ValueError:
        return "seal_lines"
    return "seal_expired" if age > sg.TTL_DAYS * 86400 else "seal_in_future" if age < -sg.FUTURE_SKEW_S else ""


def check(gate: Path, audit_dir: Path, stage_sha: str, *, block: str, seal: Path, pub: Path, now=None) -> tuple:
    if not gate.is_file():
        return "gate_missing", {}
    gl = [x.strip() for x in gate.read_text(encoding="utf-8-sig").splitlines()]
    g_sha, g_ver, g_a = _one(gl, _SHA40, "STAGE_SHA"), _one(gl, _VERD, "VERDICT"), _one(gl, _A256, "AUDIT_SHA256")
    info = {"gate_stage_sha": (g_sha or "-")[:12], "verdict": g_ver or "-", "audit_sha256": (g_a or "-")[:16]}
    if not (g_sha and g_ver and g_a):
        return "gate_lines", info
    if g_sha != stage_sha:
        return "gate_other_stage", info
    if not audit_dir.is_dir():
        return "audit_dir_missing", info
    hit = [p for p in sorted(audit_dir.iterdir()) if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == g_a]
    if len(hit) != 1:
        return "audit_file_not_found", info
    head = [x.strip() for x in hit[0].read_bytes().decode("utf-8-sig", "replace").splitlines()[:5]]
    if _one(head, _SHA40, "STAGE_SHA") != stage_sha:
        return "audit_other_stage", info
    if _one(head, _VERD, "VERDICT") != g_ver:
        return "audit_verdict_differs", info
    info["audit_bytes"] = hit[0].stat().st_size
    return seal_problem(seal, pub, stage_sha, g_a, g_ver, block, now), info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="audit_gate")
    ap.add_argument("--gate", required=True)
    ap.add_argument("--audit-dir", required=True)
    ap.add_argument("--stage-sha", required=True)
    ap.add_argument("--block", required=True)
    ap.add_argument("--seal", required=True)
    ap.add_argument("--pub", default=str(ROOT / ".github" / "consent_pub.txt"))
    a = ap.parse_args(argv)
    if not re.match(r"^[0-9a-f]{40}$", a.stage_sha):
        say("AUDIT_GATE decision=STOP reason=bad_stage_sha")
        return 2
    if not re.match(r"^B[0-9]{2}[a-z]?$", a.block):
        say("AUDIT_GATE decision=STOP reason=bad_block")
        return 2
    why, info = check(Path(a.gate), Path(a.audit_dir), a.stage_sha, block=a.block, seal=Path(a.seal), pub=Path(a.pub))
    extra = " ".join(f"{k}={v}" for k, v in sorted(info.items()))
    say(f"AUDIT_GATE decision={'STOP' if why else 'GO'} reason={why or 'audit_file_sealed'} {extra}".rstrip())
    return 3 if why else 0


if __name__ == "__main__":
    sys.exit(main())
