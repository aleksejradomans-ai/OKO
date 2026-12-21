"""B33 H2.6 + B34 A2: allow lines added in the block are checked against the LOCAL consent journal (src/consent.py).

  python tools/consent_lines.py [--db P] --new F [--old F ...] --block Bnn --ledger F --seals F --rev REV [--repo R]

--new -- allow lists of the snapshot to push (.github/test_weakening_allow.txt, .github/guarded_change_allow.txt);
--old -- the same files of the published snapshot (no file -- empty). A line (format of src/weakening_guard.py) that is
not byte-equal to a line of --old is ADDED in this block. B34 A2 (audit B33a H2): its entry_sha16 must name a journal
entry that is bound to exactly this line:
  answer = 1; chain of the journal intact;
  question_id   == the key of the line (kind:path::what@blob12 / body12);
  question_sha16 == sha16 of the line without its entry_sha16 field (key | reason | date | code, src/consent_sig.py);
  question_code == the code field of the line;
  source = telegram and origin = live (an entry from the chat or a retro summary -> STOP);
  B34 addendum 1 (R2): task == --block (an entry is valid only for the block it was asked in), ts not older than
  consent_sig.TTL_DAYS (7) against --now (default: the clock of this PC), and the entry_sha16 not already in the
  one-shot ledger --ledger (.github/consent_used.txt of the published snapshot) -> else STOP.
An old "yes" given for another line (another blob, another question, a B30 entry) therefore fits no new line.
Output: one JSON line (keys, sha16, reasons only; no question texts), ASCII. Exit code: 0 -- GO; 3 -- STOP;
2 -- the lines do not parse. Standard library only; writes nothing."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import consent as cs  # noqa: E402
import consent_sig as sg  # noqa: E402
import weakening_guard as wg  # noqa: E402

LIVE_SOURCE, LIVE_ORIGIN = "telegram", "live"


def _out(obj) -> None:
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=True, sort_keys=True) + "\n").encode("utf-8"))


def allow_lines(paths: list) -> tuple:
    allow, errs = {}, []
    for p in paths:
        f = Path(p)
        lines = f.read_text(encoding="utf-8-sig").splitlines() if f.is_file() else []
        a, e = wg.parse_allow(lines)
        errs += [f"{f.name}: {x}" for x in e]
        for k, v in a.items():
            if k in allow:
                errs.append(f"{f.name}: key {k} in two files")
            allow[k] = v
    return allow, errs


def entry_problem(key: str, v: tuple, r, block: str = "", now=None, used: dict = None) -> str:
    """'' when the journal row r binds exactly this line; otherwise the first reason (ASCII code)."""
    if r is None:
        return "not_in_journal"
    if r["answer"] != 1:
        return "answer_0"
    if r["question_id"] != key:
        return "question_id_is_not_the_key"
    if r["question_sha16"] != sg.question_sha16(key, v):
        return "question_sha16_is_not_the_line"
    if r["question_code"] != v[2]:
        return "code_mismatch"
    if r["source"] != LIVE_SOURCE:
        return "source_not_telegram"
    if r["origin"] != LIVE_ORIGIN:
        return "origin_not_live"
    if block and r["task"] != block:
        return "entry_of_another_block"
    if now is not None:
        import datetime as dt
        # B44-2: one scale -- both sides aware UTC
        now_u = now.astimezone(dt.timezone.utc) if now.tzinfo else now.replace(tzinfo=dt.timezone.utc)
        age = (now_u - cs.ts_utc(r["ts"])).total_seconds() / 86400.0
        if age > sg.TTL_DAYS:
            return "entry_expired"
        if age < -1:
            return "entry_in_future"
    if used and v[3] in used:
        return "entry_already_used"
    return ""


PUBLISHED = "origin/oko-live"


def _git_show(repo: Path, rev: str, rel: str):
    import subprocess
    r = subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{rel}"], capture_output=True)
    return r.stdout.decode("utf-8-sig", "replace") if r.returncode == 0 else None


def _versions(repo: Path, rev: str) -> dict:
    import subprocess
    r = subprocess.run(["git", "-C", str(repo), "ls-tree", "-r", "-z", rev], capture_output=True)
    if r.returncode != 0:
        return None
    out = {}
    for ln in r.stdout.split(b"\0"):
        if b"\t" in ln:
            meta, path = ln.split(b"\t", 1)
            parts = meta.decode("ascii").split()
            if len(parts) == 3 and parts[1] == "blob":
                out[path.decode("utf-8")] = parts[2][:32]
    return out


def pinned_key(repo: Path, rev: str, db, pub_arg: str = "") -> tuple:
    """B34 attempt 3 (fix 4, Q7): the ONLY key accepted = the key of the snapshot --rev whose fingerprint the Operator
    confirmed in Telegram (journal entry consent_pub:<fp16>, live); if the published snapshot (origin/oko-live) has a
    key, it must be the same key. A courier's own --pub that differs -> STOP pub_not_pinned. -> (key | None, why)."""
    import consent_handler as ch
    txt = _git_show(repo, rev, sg.PUB_FILE)
    if txt is None:
        return None, "no_public_key_in_snapshot"
    key, errs = sg.parse_pub(txt.splitlines())
    if key is None:
        return None, "public_key_does_not_parse"
    pub_txt = _git_show(repo, PUBLISHED, sg.PUB_FILE)
    if pub_txt is not None:
        pk, _ = sg.parse_pub(pub_txt.splitlines())
        if pk != key:
            return None, "key_differs_from_published"
    if pub_arg:
        f = Path(pub_arg)
        pa = sg.parse_pub(f.read_text(encoding="utf-8-sig").splitlines())[0] if f.is_file() else None
        if pa != key:
            return None, "pub_not_pinned"
    if not ch.key_confirmed(db, key):
        return None, "key_fingerprint_not_confirmed"
    return key, ""


def check(new: list, old: list, db, block: str, now, ledger: str, seals: str, repo: Path, rev: str,
          pub: str = "") -> tuple:
    """B34 attempt 3 (fix 4): every added line needs (a) a journal entry bound to the line (entry_problem), (b) a SEAL
    that verifies with the PINNED key (pinned_key: snapshot key + Operator-confirmed fingerprint; a courier --pub is
    only compared, never trusted), names --block, carries the file version of the key's path in --rev, and an
    issued_at within TTL_DAYS of THIS PC clock (not in the future); (c) an entry not in --ledger; (d) B44b: a seal
    block that --ledger does not already hold (one-shot block, the guard's block_already_used). --block, --ledger,
    --seals, --rev are mandatory (missing -> error, never an empty default)."""
    if not block or not sg._BLOCK_RE.match(block):
        return 2, {"error": "--block Bnn is required", "decision": "STOP"}
    if not ledger or not Path(ledger).is_file():
        return 2, {"error": "ledger file missing (--ledger is required)", "decision": "STOP"}
    if not seals or not Path(seals).is_file():
        return 2, {"error": "seal file missing (--seals is required)", "decision": "STOP"}
    versions = _versions(repo, rev) if rev else None
    if versions is None:
        return 2, {"error": "--rev does not name a revision of --repo", "decision": "STOP"}
    na, ne = allow_lines(new)
    oa, _ = allow_lines(old)
    if ne:
        return 2, {"error": "consent lines do not parse", "errors": ne[:10]}
    added = sg.delta_lines(oa, na)
    used = sg.parse_ledger(Path(ledger).read_text(encoding="utf-8-sig").splitlines())[0]
    key, kwhy = pinned_key(repo, rev, db, pub)
    sigs, _ = sg.parse_sigs(Path(seals).read_text(encoding="utf-8-sig").splitlines())
    v = cs.verify(db)
    found = cs.find_entries([x[3] for x in added.values()], db)
    import datetime as dt
    now_utc = now.astimezone(dt.timezone.utc) if now.tzinfo else now.replace(tzinfo=dt.timezone.utc)
    bad = []
    for k, x in sorted(added.items()):
        why = entry_problem(k, x, found.get(x[3]), block, now_utc, used)
        if not why:
            s = sigs.get(k)
            if key is None:
                why = kwhy
            elif s is None:
                why = "no_seal"
            elif not sg.verify(key, sg.payload(s[0], s[1], k, x, s[2]), s[3]):
                why = "bad_seal"
            elif s[0] != block:
                why = "seal_of_another_block"
            elif s[0] in set(used.values()):
                why = "seal_block_already_used"        # B44b: mirror of the guard rule block_already_used (one-shot block)
            elif s[2] != versions.get(sg.key_path(k), "deleted"):
                why = "seal_of_another_version"
            elif (now_utc - sg._ts(s[1])).total_seconds() > sg.TTL_DAYS * 86400:
                why = "seal_expired"
            elif (sg._ts(s[1]) - now_utc).total_seconds() > sg.FUTURE_SKEW_S:
                why = "seal_in_future"
        if why:
            bad.append({"key": k, "entry_sha16": x[3], "why": why})
    ok = v["ok"] and not bad
    return (0 if ok else 3), {"chain_ok": v["ok"], "rows": v["rows"], "added": len(added), "bad": bad,
                              "key": (key.hex()[:16] if key else None), "decision": "GO" if ok else "STOP"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="consent_lines")
    ap.add_argument("--db", default=None)
    ap.add_argument("--new", action="append", default=[], required=True)
    ap.add_argument("--old", action="append", default=[])
    ap.add_argument("--block", required=True, help="B34: the block the entries and seals must belong to")
    ap.add_argument("--ledger", required=True, help="one-shot ledger of the published snapshot")
    ap.add_argument("--seals", required=True, help="seal file of the live handler")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--rev", required=True, help="the snapshot revision (file versions + its consent_pub.txt)")
    ap.add_argument("--pub", default="", help="compared with the pinned key only (a different key -> STOP)")
    ap.add_argument("--now", default="", help="ISO time for the TTL (tests; default: this PC clock)")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        _out({"cmd": "check-lines", "error": "usage", "decision": "STOP"})
        return 2
    import datetime as dt
    now = dt.datetime.fromisoformat(a.now) if a.now else dt.datetime.now(dt.timezone.utc)   # B44-2: UTC
    rc, obj = check(a.new, a.old, Path(a.db) if a.db else None, a.block, now, a.ledger, a.seals, Path(a.repo), a.rev,
                    a.pub)
    _out({"cmd": "check-lines", **obj})
    return rc


if __name__ == "__main__":
    sys.exit(main())
