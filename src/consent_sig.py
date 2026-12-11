"""consent_sig.py -- B34 A2 (audit B33a H2): consent lines bound to the exact line, Ed25519 signatures for CI.

Line forms (fields as in src/weakening_guard.py parse_allow, stripped, joined by " | "):
  core line   = key | reason | date | code                    -> question_sha16 = sha256(core)[:16]
  full line   = key | reason | date | code | entry_sha16       -> the signed message (UTF-8)
The consent journal entry of a line (src/consent.py) stores question_id = key and question_sha16 = sha16 of the core
line, so an entry fits ONLY that line (key with the blob / body hash, reason, date, code); tools/consent_lines.py
checks it on the PC before the push.

CI has no journal: every allow line ADDED or CHANGED in the delta (not byte-equal to a line of the base) needs a
signature in .github/consent_sig.txt (`<key> | <128 hex>`), checked with the public key .github/consent_pub.txt
(`ed25519 <64 hex>`). The key that checks is the one of the BASE revision; only when the base has no key (first
block with signatures, B34) the snapshot key is used and the guard says so (bootstrap = trust on first use).
A key change after that needs lines signed by the old key. The private key lives only on the PC
(<BASE_DIR>/secrets/consent_ed25519, tools/consent_sign.py).

B34 attempt 2 (review F5 / F6 / L1 / L2; TTL clock = the signed issued_at):
  allow file       = .github/consent_allow.txt (one file for all kinds; keys of the zone carry >= 32 hex)
  seal line        = <key> | <block> | <issued_at YYYY-MM-DDTHH:MM:SSZ> | <version 32 hex> | <128 hex>
  signed message   = "oko-consent-v2|<block>|<issued_at>|<question_sha16>|<entry_sha16>|<version>" (UTF-8)
  version          = 32 hex of the git blob of the key's path in the snapshot ("deleted" if absent): a seal fits one
                     version of the file, a rollback to another version needs a new seal.
  It is made ONLY by the live consent handler at the moment of the Operator's Telegram answer; block scripts never sign.
  CI (check_delta): a line can allow a finding only if it is NEW in this snapshot (not byte-equal to a base line: an
  old line is stale and allows nothing), sealed with the BASE key over its own version, one block for the whole delta
  and not used in the base ledger, issued_at within TTL_DAYS (7) before the CHECKER's clock (never a git date) and not
  in the future, entry_sha16 one-shot (not in the base ledger, in the head ledger .github/consent_used.txt, which is
  append-only). Small-order public keys are refused.

Ed25519 = RFC 8032 section 5.1 / 6 (pure Python, standard library only: no new dependency; checked against the RFC
test vectors in src/test_b34_consent_bind.py). Verification is not constant-time; it handles public data only.
Signing (PC only) uses the same code."""
from __future__ import annotations

import hashlib
import re
from typing import Iterable, Optional

PUB_FILE = ".github/consent_pub.txt"
SIG_FILE = ".github/consent_sig.txt"
LEDGER_FILE = ".github/consent_used.txt"
ALLOW_FILE = ".github/consent_allow.txt"
TTL_DAYS = 7
FUTURE_SKEW_S = 600
_BLOCK_RE = re.compile(r"^B\d{2}[a-z]?$")
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_VER_RE = re.compile(r"^([0-9a-f]{32}|deleted)$")
SECRET_NAME = "consent_ed25519"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX128 = re.compile(r"^[0-9a-f]{128}$")

# ---------------------------------------------------------------- RFC 8032 Ed25519
_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _sha512_modq(b: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b).digest(), "little") % _Q


def _add(P, Q):
    A = (P[1] - P[0]) * (Q[1] - Q[0]) % _P
    B = (P[1] + P[0]) * (Q[1] + Q[0]) % _P
    C = 2 * P[3] * Q[3] * _D % _P
    D = 2 * P[2] * Q[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, P):
    Q = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            Q = _add(Q, P)
        P = _add(P, P)
        s >>= 1
    return Q


def _equal(P, Q) -> bool:
    return (P[0] * Q[2] - Q[0] * P[2]) % _P == 0 and (P[1] * Q[2] - Q[1] * P[2]) % _P == 0


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _compress(P) -> bytes:
    zinv = pow(P[2], _P - 2, _P)
    x, y = P[0] * zinv % _P, P[1] * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(s: bytes):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _expand(secret: bytes):
    if len(secret) != 32:
        raise ValueError("ed25519 secret: 32 bytes")
    h = hashlib.sha512(secret).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(secret: bytes) -> bytes:
    a, _ = _expand(secret)
    return _compress(_mul(a, _G))


def sign(secret: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(secret)
    A = _compress(_mul(a, _G))
    r = _sha512_modq(prefix + msg)
    Rs = _compress(_mul(r, _G))
    h = _sha512_modq(Rs + A + msg)
    s = (r + h * a) % _Q
    return Rs + int.to_bytes(s, 32, "little")


def verify(public: bytes, msg: bytes, signature: bytes) -> bool:
    if len(public) != 32 or len(signature) != 64:
        return False
    A = _decompress(public)
    if A is None or _equal(_mul(8, A), (0, 1, 1, 0)):
        return False
    Rs = signature[:32]
    R = _decompress(Rs)
    if R is None:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _Q:
        return False
    h = _sha512_modq(Rs + public + msg)
    return _equal(_mul(s, _G), _add(R, _mul(h, A)))


# ---------------------------------------------------------------- lines
def sha16(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


def core_line(key: str, v: tuple) -> str:
    """v = (reason, date, code, entry_sha16) of weakening_guard.parse_allow."""
    return " | ".join([key, v[0], v[1], v[2]])


def full_line(key: str, v: tuple) -> str:
    return " | ".join([key, v[0], v[1], v[2], v[3]])


def question_sha16(key: str, v: tuple) -> str:
    """sha16 of the allow line without its entry_sha16 field: what the consent entry must carry."""
    return sha16(core_line(key, v).encode("utf-8"))


def small_order(pub: bytes) -> bool:
    """True when [8]A is the identity (torsion / small-order point) or the encoding does not decode."""
    A = _decompress(pub)
    if A is None:
        return True
    return _equal(_mul(8, A), (0, 1, 1, 0))


def parse_pub(lines: Iterable[str]) -> tuple:
    """-> (32-byte public key | None, [errors])."""
    keys, errs = [], []
    for i, raw in enumerate(lines, start=1):
        ln = str(raw).strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) != 2 or parts[0] != "ed25519" or not _HEX64.match(parts[1]):
            errs.append(f"line {i}: 'ed25519 <64 lower-case hex>'")
            continue
        keys.append(bytes.fromhex(parts[1]))
    if len(keys) != 1 and not errs:
        errs.append(f"exactly one key line expected, got {len(keys)}")
    if len(keys) == 1 and not errs and small_order(keys[0]):
        errs.append("small-order / non-decodable public key refused")
    return (keys[0] if len(keys) == 1 and not errs else None), errs


# B36 K-1 (audit B34b): the key above lives in the checked snapshot itself, so a snapshot (or a whole repository copy)
# with a foreign key and lines sealed by that key verified. The anchor is OUTSIDE the snapshot: the GitHub Actions
# repository variable CONSENT_KEY_FP = sha256 hex (64) of the 32 raw bytes of the public key, set by the owner in the
# repository settings. CI passes it to tools/weakening_guard.py --key-anchor; empty / malformed / no key / another
# key -> red (fail-closed). B36 fix1: the anchor checks BOTH the base key and the snapshot key, so a key rotation
# (base = old key, snapshot = new key) is red for any one value of the variable -- rotation is an owner procedure
# outside this check (REPORT_b36, ASK), not "change the variable". CI wiring: two slices (src/workflow_guard.py
# RUN_SHA_NEXT): B36 ships the code and pre-accepts the step text; the next slice passes --key-anchor in the workflow.
ANCHOR_VAR = "CONSENT_KEY_FP"


def key_fp(pub: bytes) -> str:
    """Anchor fingerprint of a public key: sha256 hex of its 32 raw bytes (not the 16-hex journal fingerprint)."""
    return hashlib.sha256(pub).hexdigest()


def anchor_problems(anchor, keys: dict) -> list:
    """anchor: value of CONSENT_KEY_FP (str | None); keys: {label: 32-byte key | None}. -> [problem] (empty = anchored).
    Fail-closed: no / empty / malformed anchor, a missing key or a key with another fingerprint is a problem."""
    a = (anchor or "").strip()
    if not a:
        return [f"anchor_empty ({ANCHOR_VAR} not set)"]
    if not _HEX64.match(a):
        return [f"anchor_format ({ANCHOR_VAR} must be 64 lower-case hex)"]
    probs = []
    for label, k in sorted(keys.items()):
        if k is None:
            probs.append(f"{label}:no_key")
        elif key_fp(k) != a:
            probs.append(f"{label}:fp_mismatch:{key_fp(k)[:16]}")
    return probs


def payload(block: str, issued_at: str, key: str, v: tuple, version: str) -> bytes:
    """The signed message of one allow line: block + issued_at + line hash + journal entry + file version."""
    return f"oko-consent-v2|{block}|{issued_at}|{question_sha16(key, v)}|{v[3]}|{version}".encode("utf-8")


def parse_sigs(lines: Iterable[str]) -> tuple:
    """-> ({key: (block, issued_at, version, 64-byte signature)}, [errors]); duplicate key -> error."""
    out, errs = {}, []
    for i, raw in enumerate(lines, start=1):
        ln = str(raw).strip()
        if not ln or ln.startswith("#"):
            continue
        parts = [x.strip() for x in ln.split("|")]
        if len(parts) != 5 or not parts[0] or not _BLOCK_RE.match(parts[1]) or not _TS_RE.match(parts[2]) \
                or not _VER_RE.match(parts[3]) or not _HEX128.match(parts[4]):
            errs.append(f"line {i}: '<key> | <block Bnn> | <YYYY-MM-DDTHH:MM:SSZ> | <version 32 hex> | <128 hex>'")
            continue
        if parts[0] in out:
            errs.append(f"line {i}: duplicate key")
            continue
        out[parts[0]] = (parts[1], parts[2], parts[3], bytes.fromhex(parts[4]))
    return out, errs


def parse_ledger(lines: Iterable[str]) -> tuple:
    """.github/consent_used.txt -> ({entry_sha16: block}, [errors])."""
    out, errs = {}, []
    for i, raw in enumerate(lines, start=1):
        ln = str(raw).strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) != 2 or not re.match(r"^[0-9a-f]{16}$", parts[0]) or not _BLOCK_RE.match(parts[1]):
            errs.append(f"ledger line {i}: '<entry_sha16> <block>'")
            continue
        if parts[0] in out:
            errs.append(f"ledger line {i}: entry_sha16 used twice")
            continue
        out[parts[0]] = parts[1]
    return out, errs


def delta_lines(base_allow: dict, head_allow: dict) -> dict:
    """Allow lines of the snapshot that are not byte-equal to a line of the base (added or changed)."""
    return {k: v for k, v in head_allow.items() if base_allow.get(k) != v}


def key_path(key: str) -> str:
    return key.split(":", 1)[1].split("::", 1)[0] if ":" in key else ""


def _ts(s: str):
    import datetime as dt
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def check_delta(base_allow: dict, head_allow: dict, sigs: dict, pub: Optional[bytes], base_ledger: dict = None,
                head_ledger: dict = None, now=None, versions: dict = None) -> list:
    """-> [(key, why)] of delta lines that are not sealed, bound, fresh and one-shot.
    versions: {path: 32-hex blob prefix} of the snapshot. now: aware datetime of the CHECKER (default: this clock).
    why: no_public_key | unsigned | bad_signature | other_version | two_blocks | block_already_used | expired |
    issued_in_future | entry_reused | not_in_ledger | ledger_line_removed (key = the ledger file)."""
    import datetime as dt
    base_ledger = base_ledger or {}
    head_ledger = head_ledger or {}
    versions = versions or {}
    now = now or dt.datetime.now(dt.timezone.utc)
    bad = [(LEDGER_FILE, "ledger_line_removed:" + e) for e, b in sorted(base_ledger.items()) if head_ledger.get(e) != b]
    delta = delta_lines(base_allow, head_allow)
    blocks = sorted({sigs[k][0] for k in delta if k in sigs})
    for k, v in sorted(delta.items()):
        if pub is None:
            bad.append((k, "no_public_key"))
            continue
        if k not in sigs:
            bad.append((k, "unsigned"))
            continue
        block, issued, ver, sig = sigs[k]
        want_ver = versions.get(key_path(k), "deleted")
        if not verify(pub, payload(block, issued, k, v, ver), sig):
            bad.append((k, "bad_signature"))
        elif ver != want_ver:
            bad.append((k, "other_version"))
        elif len(blocks) != 1:
            bad.append((k, "two_blocks"))
        elif block in set(base_ledger.values()):
            bad.append((k, "block_already_used"))
        elif (now - _ts(issued)).total_seconds() > TTL_DAYS * 86400:
            bad.append((k, "expired"))
        elif (_ts(issued) - now).total_seconds() > FUTURE_SKEW_S:
            bad.append((k, "issued_in_future"))
        elif v[3] in base_ledger:
            bad.append((k, "entry_reused"))
        elif head_ledger.get(v[3]) != block:
            bad.append((k, "not_in_ledger"))
    return bad


def sign_line(secret: bytes, block: str, issued_at: str, key: str, v: tuple, version: str) -> str:
    """Signature hex of one line (ONLY the live consent handler calls this)."""
    return sign(secret, payload(block, issued_at, key, v, version)).hex()


def render_sigs(rows: dict) -> str:
    """rows: {key: (block, issued_at, version, signature hex)}."""
    head = ("# Ed25519 seals of the consent lines (src/consent_sig.py, B34): <key> | <block> | <issued_at> | <version> | <sig>.\n"
            "# Made only by the live consent handler at the Operator's Telegram answer; checked in CI with the key of the base.\n")
    return head + "".join(f"{k} | {b} | {i} | {ver} | {s}\n" for k, (b, i, ver, s) in sorted(rows.items()))


def render_ledger(rows: dict) -> str:
    head = "# One-shot ledger of the consent entries used by allow lines (B34): <entry_sha16> <block>. Append-only.\n"
    return head + "".join(f"{e} {b}\n" for e, b in sorted(rows.items(), key=lambda x: (x[1], x[0])))


def render_pub(pub: bytes) -> str:
    return ("# Ed25519 public key of the consent signatures (B34 A2; guarded zone). Private key: PC only.\n"
            f"ed25519 {pub.hex()}\n")
