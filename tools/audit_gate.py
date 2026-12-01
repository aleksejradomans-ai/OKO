"""B34 addendum 1 (A4, R4/R2): the promote gate is bound to the REAL audit file, not to the words of a courier.

  python tools/audit_gate.py --gate AUDIT_GATE_<block>.txt --audit-dir <folder of the audit files> --stage-sha <40 hex>

The gate file (written by the audit side, never by a block script) has exactly one line each: `STAGE_SHA <40 hex>`, `VERDICT PASS` or
`VERDICT PASS_WITH_GAPS`, `AUDIT_SHA256 <64 hex>`. GO only when: the gate STAGE_SHA = --stage-sha; a file in --audit-dir
has exactly that sha256 (recomputed here from the bytes); the audit file itself starts with the same `STAGE_SHA` and
`VERDICT` lines (the verdict is read from the audit, the gate only points to it). Anything else -> STOP.
Output: one ASCII line `AUDIT_GATE decision=GO|STOP reason=<code> ...`. Exit codes: 0 GO, 3 STOP, 2 usage.
Standard library only; writes nothing."""
import argparse
import hashlib
import re
import sys
from pathlib import Path

_SHA40 = re.compile(r"^STAGE_SHA ([0-9a-f]{40})$")
_VERD = re.compile(r"^VERDICT (PASS|PASS_WITH_GAPS)$")
_A256 = re.compile(r"^AUDIT_SHA256 ([0-9a-f]{64})$")


def say(s: str) -> None:
    sys.stdout.buffer.write((s + "\n").encode("ascii", "backslashreplace"))


def _one(lines: list, rx, prefix: str):
    hits = [ln for ln in lines if ln.startswith(prefix)]
    if len(hits) != 1:
        return None
    m = rx.match(hits[0])
    return m.group(1) if m else None


def check(gate: Path, audit_dir: Path, stage_sha: str) -> tuple:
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
    return "", info


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="audit_gate")
    ap.add_argument("--gate", required=True)
    ap.add_argument("--audit-dir", required=True)
    ap.add_argument("--stage-sha", required=True)
    a = ap.parse_args(argv)
    if not re.match(r"^[0-9a-f]{40}$", a.stage_sha):
        say("AUDIT_GATE decision=STOP reason=bad_stage_sha")
        return 2
    why, info = check(Path(a.gate), Path(a.audit_dir), a.stage_sha)
    extra = " ".join(f"{k}={v}" for k, v in sorted(info.items()))
    say(f"AUDIT_GATE decision={'STOP' if why else 'GO'} reason={why or 'audit_file_bound'} {extra}".rstrip())
    return 3 if why else 0


if __name__ == "__main__":
    sys.exit(main())
