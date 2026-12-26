"""kpp.py -- B35 (task_b35 §1-§8): the checkpoint (KPP) on the PC -- the ONLY place where a Telegram button press becomes
a launch of a block step. The bot is a courier: it sends the card, passes the press here and sends the receipt back.

Closed action list (§2): SELFRUN -> selfrun_<block>.cmd, RUN -> run_<block>.cmd, STAGE -> push_<block>_stage.cmd,
PROMOTE -> push_<block>_promote.cmd, MIND_ASK -> nothing is launched (a notification with a code of MIND_CODES only).
The path of a script is built HERE from the action code and the block name (<root>\\<block>\\<name>); a path from a
message, a button or a request file is never accepted (block names match ^b\\d{2}[a-z]?$, script names are constants).

A card exists only for a request file <root>\\<block>\\REQUEST_<TASK>_<ACTION>.json (written by the reviewer / the cloud;
TASK = 'B' + block[1:], e.g. b35 -> B35) whose block/action equal the file name and folder, and only after the
package hash was recomputed here. Request keys (closed): block, action, optional pkg_sha16 (must equal the KPP value),
optional seq (integer; a request is judged once per content -- a refused one is re-judged only with a new seq);
MIND_ASK: block, action, code (MIND_CODES), optional seq. The callback carries ONLY a nonce (32 random bytes, base64url, 43 chars; button data
'kp:<nonce>' / 'kr:<nonce>' <= 64 bytes). Everything else is in kpp.db, keyed by sha256 of the nonce (the nonce itself
is not stored): block, action, pkg_sha16, req_sha16, issued_at, expires_at (60 min, Q4=[0]), chat_id, owner_id, used,
state, boot_id.

Press checks (§3), refusal on any: 1 from_user.id = owner and chat = the owner's private chat; 2 nonce known, issued by
THIS bot process (boot_id), not used, not expired; 5 no other launch running (one lock row in kpp.db); 6 the nonce is
marked used in the same transaction that takes the lock (before any launch); 3 package hash recomputed NOW = the one
stored at issue time, and the request file unchanged; 4 the condition of the action (§2) holds, the step needs no UAC
(Q1=[1]: no elevation, an elevated bot process launches nothing). PROMOTE needs the secret word after the button
(Q2=[1]): only a salted scrypt fingerprint is kept (<BASE_DIR>/secrets/kpp_word.json, outside git); 3 wrong words in a
row -> silence until the reset on the PC (tools/kpp_admin.py word-reset) + one MIND_ASK notification.

Fail-closed: kpp.db is never created by the bot (tools/kpp_admin.py init, an Operator step on the PC); missing or
unreadable kpp.db -> no cards, every press refused with code internal. Receipts (§5) are built from a whitelist of
fields with a closed code list; anything else (a path, rtsp://, a traceback) makes the assembly fail. Every event is a
row of the consent journal (src/consent.py, §6) with the nonce reference, the code, the Telegram server time (ts) and
the PC time (recorded_at). Standard library only; nothing happens at import.

B35 part 5 (task_b35_FINAL sec 2 step 5, addendum1 sec 2) on top of the draft of 27.11:
- the nonce is stored as its FULL sha256 (ref = 64 hex); journal / receipts carry ref[:16] only;
- text console: parse_console() -- deterministic allowlist ("/kpp <ACTION> <block>" or "KPP <ACTION> <block>",
  ACTION in SELFRUN/RUN/STAGE/PROMOTE), no LLM; the card shows the CANONICAL command (canonical()), the nonce row
  keeps sha256(canonical); at the press the command that would be executed is rebuilt from the row (action, block)
  and its sha256 must equal the stored one -- any difference between shown and executed -> refused;
- silence (TTL 60 min) / Reject / expired = HALT: expire_due() closes the card and journals event "halt";
- unpressed cards of an older bot process are re-sent ONCE with new nonces (column reissued); a second restart
  does not re-send them again;
- the PC journal keeps the real refusal reason in question_id (kpp.<event>.<reason>.<ref16>) while the receipt
  carries only the closed code (review Q3 of the draft)."""
from __future__ import annotations

import logging as _logging  # B43 «Тишина»: no silent broad except in the action contour
_log = _logging.getLogger("oko.kpp")

import base64
import datetime as dt
import hashlib
import hmac
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import consent as cs
import receipts as rc
from secret_names import SECRET_NAME_RE

ACTIONS = ("SELFRUN", "RUN", "STAGE", "PROMOTE", "MIND_ASK")
LAUNCH_ACTIONS = ("SELFRUN", "RUN", "STAGE", "PROMOTE")
CODES = rc.KPP_CODES     # B35 part 6: the closed code list lives in the shared receipt builder (src/receipts.py)
RESULTS = {"GREEN": "GREEN", "RED": "RED", "REFUSED": "ОТКАЗ"}
# Q3=[1] first list + word_reset_pc (Q2: 3 wrong words -> silence + MIND_ASK; no listed code fits -- open question)
MIND_CODES = ("need_uac", "need_selfrun_pc", "need_q_answer", "block_ready", "block_red", "audit_needed",
              "word_reset_pc")
NONCE_TTL_S = 60 * 60                  # Q4=[0]: 60 minutes (road)
WORD_WAIT_S = 5 * 60                   # the word must come within 5 min after the PROMOTE button
WORD_MAX_FAILS = 3
LOCK_STALE_S = 4 * 3600                # a lock older than this (bot died mid-run) is taken over
LAUNCH_TIMEOUT_S = 3 * 3600
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
SCRYPT_MAXMEM = 128 * 1024 * 1024

BLOCK_RE = re.compile(r"^b\d{2}[a-z]?$")
NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
CB_RE = re.compile(r"^(kp|kr):([A-Za-z0-9_-]{43})$")
CB_PREFIXES = ("kp:", "kr:")
_SHA16_RE = re.compile(r"^[0-9a-f]{16}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,80}$")
_REL_RE = re.compile(r"^[A-Za-z0-9_.][A-Za-z0-9_./-]{0,200}$")
_UAC_CALL_RE = re.compile(r"^\s*(?!function\b|#)[^#\n]*(-Verb\s+RunAs\b|\bInvoke-Elevated\b|\brunas(\.exe)?\s)",
                          re.IGNORECASE | re.MULTILINE)
_UAC_OUT_RE = re.compile(r"\bfail_code=uac_(cancelled|expired)\b|\bNOT_STARTED\b")
_SIGNAL_RE = re.compile(r"^SIGNAL: ([0-9])\b", re.MULTILINE)
_SECRET_ENV_RE = SECRET_NAME_RE                         # B46: one list for the KPP, the sandbox and the tests
SCRIPT_NAMES = {"SELFRUN": "selfrun_{b}.cmd", "RUN": "run_{b}.cmd", "STAGE": "push_{b}_stage.cmd",
                "PROMOTE": "push_{b}_promote.cmd"}
REQUIRES = {"RUN": "SELFRUN", "STAGE": "RUN", "PROMOTE": "STAGE"}     # GREEN of this action, same block and same pkg_sha16
ERROR_ELEVATION_REQUIRED = 740

DDL = (
    "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS nonce (ref TEXT PRIMARY KEY CHECK (length(ref) = 64), block TEXT NOT NULL,
       action TEXT NOT NULL, pkg_sha16 TEXT NOT NULL, req_sha16 TEXT NOT NULL, issued_at REAL NOT NULL,
       expires_at REAL NOT NULL, chat_id INTEGER NOT NULL, owner_id INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0,
       state TEXT NOT NULL, boot_id TEXT NOT NULL, word_until REAL, canon_sha256 TEXT NOT NULL, msg_id INTEGER,
       data_sha16 TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS request (req_sha16 TEXT NOT NULL, block TEXT NOT NULL, action TEXT NOT NULL,
       boot_id TEXT NOT NULL, seen_at REAL NOT NULL, state TEXT NOT NULL, reissued INTEGER NOT NULL DEFAULT 0,
       PRIMARY KEY (req_sha16, block, action))""",
    """CREATE TABLE IF NOT EXISTS launch (id INTEGER PRIMARY KEY AUTOINCREMENT, ref16 TEXT NOT NULL, block TEXT NOT NULL,
       action TEXT NOT NULL, pkg_sha16 TEXT NOT NULL, started_at REAL NOT NULL, ended_at REAL, result TEXT,
       code TEXT, out_sha TEXT)""",
    "CREATE TABLE IF NOT EXISTS lock (id INTEGER PRIMARY KEY CHECK (id = 1), holder TEXT NOT NULL, since REAL NOT NULL)",
    """CREATE TABLE IF NOT EXISTS word (id INTEGER PRIMARY KEY CHECK (id = 1), fails INTEGER NOT NULL,
       locked INTEGER NOT NULL, since REAL)""",
)
SCHEMA = "kpp-v4"                 # B39 LOW-7: nonce.data_sha16; B46 P-2: launch.out_sha (STAGE_SHA printed by the step)
_STAGE_SHA_RE = re.compile(r"^STAGE_SHA ([0-9a-f]{40})\r?$", re.MULTILINE)


REPO = Path(__file__).resolve().parent.parent


def default_audit_dir() -> Optional[Path]:
    """Folder of the audit files (B46): OKO_AUDIT_DIR; on Windows <system drive>\\audit_drop; else none -> no PROMOTE."""
    v = os.environ.get("OKO_AUDIT_DIR", "").strip()
    if v:
        return Path(v)
    return Path(Path.home().anchor) / "audit_drop" if os.name == "nt" else None


def _audit_gate_tool():
    """tools/audit_gate.py of this repository (one check for the KPP and for the promote script)."""
    spec = importlib.util.spec_from_file_location("oko_audit_gate", REPO / "tools" / "audit_gate.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class KppUnavailable(RuntimeError):
    """kpp.db missing / unreadable / wrong schema -> the KPP is closed (fail-closed)."""


class ReceiptError(rc.ReceiptError):
    """A receipt field is outside the whitelist (§5) -- the receipt is not assembled."""


# ----------------------------------------------------------------------------------------------- names and paths
def default_root() -> Path:
    return Path(os.getenv("OKO_KPP_ROOT", "").strip() or str(Path(__file__).resolve().parents[1] / "exchange" / "claude"))


def default_db() -> Path:
    env = os.getenv("OKO_KPP_DB", "").strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parent.parent / "data" / "state" / "kpp.db"


def default_word_file() -> Path:
    import secrets_paths
    return secrets_paths.secrets_dir() / "kpp_word.json"


def task_of(block: str) -> str:
    if not BLOCK_RE.match(str(block)):
        raise ValueError("block")
    return "B" + block[1:]


def block_dir(root: Path, block: str) -> Path:
    if not BLOCK_RE.match(str(block)):
        raise ValueError("block")
    return Path(root) / block


def script_path(root: Path, block: str, action: str) -> Path:
    """The ONLY way to get the path of a step: built from the action code and the block name, nothing else."""
    if action not in SCRIPT_NAMES:
        raise ValueError("action")
    return block_dir(root, block) / SCRIPT_NAMES[action].format(b=block)


def request_name(block: str, action: str) -> str:
    return f"REQUEST_{task_of(block)}_{action}.json"


def sha16_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


def sha16_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def nonce_ref(nonce: str) -> str:
    """kpp.db keeps only this full sha256 of the nonce (64 hex); the nonce itself is never stored."""
    return hashlib.sha256(("oko-kpp-nonce|" + nonce).encode("ascii")).hexdigest()


# ----------------------------------------------------------------------------------------------- text console (add.1 sec 2)
CONSOLE_ACTIONS = ("SELFRUN", "RUN", "STAGE", "PROMOTE")
CONSOLE_REQ = "console"                     # req_sha16 of a console card: no request file behind it
_CONSOLE_RE = re.compile(r"^(?:/kpp(?:@[A-Za-z0-9_]{1,64})?|kpp|кпп)[ \t]+([A-Za-z_]{2,12})[ \t]+([A-Za-z0-9]{2,8})[ \t]*$",
                         re.IGNORECASE)
_CONSOLE_HEAD = re.compile(r"^\s*(?:/kpp(?:@[A-Za-z0-9_]{1,64})?|kpp|кпп)(?:\s|$)", re.IGNORECASE)


def canonical(action: str, block: str) -> str:
    """The normalized form of a console / card command -- what the Operator sees and what is executed."""
    if action not in ACTIONS or not BLOCK_RE.match(str(block)):
        raise ValueError("canonical")
    return f"KPP {action} {block}"


def canon_sha256(action: str, block: str) -> str:
    return hashlib.sha256(canonical(action, block).encode("ascii")).hexdigest()


def parse_console(text: str):
    """Deterministic allowlist parse (no LLM). -> (action, block) | 'invalid' (looks like a console command but is
    not on the list) | None (not a console command: the text goes on as usual)."""
    t = str(text or "").strip()
    if not _CONSOLE_HEAD.match(t):
        return None
    if len(t) > 64 or "\n" in t:
        return "invalid"
    m = _CONSOLE_RE.match(t)
    if not m:
        return "invalid"
    action, block = m.group(1).upper(), m.group(2).lower()
    if action not in CONSOLE_ACTIONS or not BLOCK_RE.match(block):
        return "invalid"
    return action, block


def new_nonce() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")


def stage_of(rel: str) -> str:
    """Repo path -> its place under files\\ of the block (same mapping as run_b34 Stage-Of)."""
    r = re.sub(r"^\.github/workflows/", "github_workflows/", rel)
    return "files/" + re.sub(r"^\.github/", "github/", r)


def _safe_rel(rel: str) -> bool:
    return bool(_REL_RE.match(rel)) and ".." not in rel.split("/") and not rel.startswith("/")


# ----------------------------------------------------------------------------------------------- package hash
def package_sha16(root: Path, block: str) -> tuple:
    """-> (pkg_sha16 | None, reason, scripts set). Complete package: SCRIPTS_<T>.txt ('sha16 size name') and
    FILES_<T>.txt ('path | sha16 | base', '#BLOCK rel | sha16'), every listed file present with that sha16 (and size)."""
    d = block_dir(root, block)
    t = task_of(block)
    sp, fp = d / f"SCRIPTS_{t}.txt", d / f"FILES_{t}.txt"
    if not d.is_dir() or not sp.is_file() or not fp.is_file():
        return None, "lists_missing", set()
    entries, names = [], set()
    try:
        sb, fb = sp.read_bytes(), fp.read_bytes()
        for ln in sb.decode("utf-8-sig").splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            parts = ln.split()
            if len(parts) != 3 or not _SHA16_RE.match(parts[0]) or not parts[1].isdigit() or not _NAME_RE.match(parts[2]):
                return None, "scripts_line", set()
            f = d / parts[2]
            if not f.is_file() or f.stat().st_size != int(parts[1]) or sha16_file(f) != parts[0]:
                return None, "scripts_hash", set()
            entries.append(("S", parts[2], parts[0]))
            names.add(parts[2])
        for ln in fb.decode("utf-8-sig").splitlines():
            s = ln.strip()
            if not s:
                continue
            if s.startswith("#BLOCK "):
                p = [x.strip() for x in s[len("#BLOCK "):].split("|")]
                if len(p) != 2 or not _safe_rel(p[0]) or not _SHA16_RE.match(p[1]):
                    return None, "files_line", set()
                f, want, kind = d / p[0], p[1], "B"
            elif s.startswith("#"):
                continue
            else:
                p = [x.strip() for x in s.split("|")]
                if len(p) != 3 or not _safe_rel(p[0]) or not _SHA16_RE.match(p[1]):
                    return None, "files_line", set()
                f, want, kind = d / stage_of(p[0]), p[1], "F"
            if not f.is_file() or sha16_file(f) != want:
                return None, "files_hash", set()
            entries.append((kind, p[0], want))
    except (OSError, UnicodeDecodeError):
        return None, "read_error", set()
    if not names:
        return None, "scripts_empty", set()
    listed = {sp, fp}
    for kind, rel, _s in entries:
        listed.add(d / rel if kind in ("S", "B") else d / stage_of(rel))
    if foreign_exec(d, listed):                            # B37 P-1a: closed perimeter of the block folder
        return None, "foreign_exec", set()
    blob = cs.canonical({"scripts": sha16_bytes(sb), "files": sha16_bytes(fb), "entries": sorted(entries)})
    return sha16_bytes(blob), "", names


# B37 P-1a (audit B36): the hash covered only the listed files, so an unlisted .ps1 that a listed .cmd calls, or a
# powershell.cmd dropped next to it, ran with a GREEN receipt for "the same" package. B37 closed the perimeter with a
# list of executable extensions; B38 P-1b (audit B37, MEDIUM): that list was a BLACK list -- a .pyd / .so (Python
# extension module next to a listed .py: `import json` taken from the block folder), .psc1, .cdxml, .xaml, .sct, .wsc,
# .inf, .ocx ... passed. B38: WHITE list. Every regular file of the block folder (whole subtree) is either one of the
# listed package files or an inert data file -- its last extension is one of DATA_EXT (reports, logs, flags, the request,
# the audit gate). Anything else -- any other extension, no extension at all, any link / junction -- is foreign ->
# pkg_changed. Checked by package_sha16 (card, press, again UNDER the hold in launch()) and, B38 P-1c, once more after
# the step on the block folder and on the run copy.
DATA_EXT = frozenset({".txt", ".log", ".json", ".jsonl", ".md", ".csv", ".flag", ".xml"})
# kept for reference / older callers: the B37 black list is no longer used by foreign_exec
EXEC_EXT = frozenset({".ps1", ".psm1", ".psd1", ".ps1xml", ".cmd", ".bat", ".com", ".exe", ".dll", ".scr", ".pif",
                      ".msi", ".msc", ".msp", ".lnk", ".url", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta",
                      ".cpl", ".reg", ".py", ".pyw", ".pyc", ".pyo", ".pyz", ".pth", ".jar"})


def _key(p: Path) -> str:
    s = os.path.normpath(str(p))
    return s.casefold() if os.name == "nt" else s


def is_data_name(name: str) -> bool:
    """B38 P-1b: an inert data file by name -- last extension in DATA_EXT (case-insensitive) and a non-empty stem."""
    n = str(name)
    suf = Path(n).suffix.casefold()
    return bool(suf) and suf in DATA_EXT and len(n) > len(suf) and not n.endswith((" ", "."))


def _is_junction(e) -> bool:
    """os.DirEntry.is_junction exists from Python 3.12; on an older Windows Python a reparse point is checked through
    the stat attributes (FILE_ATTRIBUTE_REPARSE_POINT = 0x400). B38 LOW-6: no silent False on Windows."""
    f = getattr(e, "is_junction", None)
    if f is not None:
        return bool(f())
    if os.name == "nt":                                # pragma: no cover -- Python < 3.12 on Windows only
        try:
            return bool(getattr(e.stat(follow_symlinks=False), "st_file_attributes", 0) & 0x400)
        except OSError:
            return True
    return False


def foreign_exec(d: Path, listed) -> list:
    """-> sorted relative names of foreign files / links in block folder d (empty = closed perimeter). Foreign = not
    listed and not an inert data file (B38 white list), or any link / junction. Unreadable folder -> ['<unreadable>']
    (fail-closed)."""
    ok = {_key(Path(x)) for x in listed}
    bad, stack = [], [Path(d)]
    try:
        while stack:
            cur = stack.pop()
            with os.scandir(cur) as it:
                for e in it:
                    p = Path(e.path)
                    if e.is_symlink() or _is_junction(e):
                        bad.append(p)
                    elif e.is_dir(follow_symlinks=False):
                        stack.append(p)
                    elif _key(p) not in ok and not (e.is_file(follow_symlinks=False) and is_data_name(e.name)):
                        bad.append(p)
    except OSError:
        return ["<unreadable>"]
    return sorted(os.path.relpath(str(x), str(d)).replace(os.sep, "/") for x in bad)


def package_paths(root: Path, block: str) -> list:
    """B36 P-1: every file the package hash covers (the two lists, the scripts, the FILES entries). Unreadable or
    malformed lists -> [] (the hash check under the hold refuses such a package anyway)."""
    d = block_dir(root, block)
    t = task_of(block)
    sp, fp = d / f"SCRIPTS_{t}.txt", d / f"FILES_{t}.txt"
    out = [sp, fp]
    try:
        for ln in sp.read_bytes().decode("utf-8-sig").splitlines():
            parts = ln.split()
            if len(parts) == 3 and _NAME_RE.match(parts[2]) and not ln.lstrip().startswith("#"):
                out.append(d / parts[2])
        for ln in fp.read_bytes().decode("utf-8-sig").splitlines():
            s = ln.strip()
            if s.startswith("#BLOCK "):
                rel = s[len("#BLOCK "):].split("|")[0].strip()
                if _safe_rel(rel):
                    out.append(d / rel)
            elif s and not s.startswith("#"):
                rel = s.split("|")[0].strip()
                if _safe_rel(rel):
                    out.append(d / stage_of(rel))
    except (OSError, UnicodeDecodeError):
        return []
    return out


def package_files(root: Path, block: str) -> Optional[dict]:
    """B38 P-1c: every file of the package with its sha16 -> {relative path in the block folder (posix): sha16}: the two
    lists (their own sha16), the scripts, the #BLOCK files and the staged FILES entries. Malformed / unreadable -> None.
    Used to build the run copy (only these bytes are executable there) and to re-hash them after the step."""
    d = block_dir(root, block)
    t = task_of(block)
    sp, fp = d / f"SCRIPTS_{t}.txt", d / f"FILES_{t}.txt"
    out = {}
    try:
        out[sp.name] = sha16_file(sp)
        out[fp.name] = sha16_file(fp)
        for ln in sp.read_bytes().decode("utf-8-sig").splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"):
                continue
            parts = ln.split()
            if len(parts) != 3 or not _SHA16_RE.match(parts[0]) or not _NAME_RE.match(parts[2]):
                return None
            out[parts[2]] = parts[0]
        for ln in fp.read_bytes().decode("utf-8-sig").splitlines():
            s = ln.strip()
            if not s:
                continue
            if s.startswith("#BLOCK "):
                q = [x.strip() for x in s[len("#BLOCK "):].split("|")]
                if len(q) != 2 or not _safe_rel(q[0]) or not _SHA16_RE.match(q[1]):
                    return None
                out[q[0]] = q[1]
            elif s.startswith("#"):
                continue
            else:
                q = [x.strip() for x in s.split("|")]
                if len(q) != 3 or not _safe_rel(q[0]) or not _SHA16_RE.match(q[1]):
                    return None
                out[stage_of(q[0])] = q[1]
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return out


def _data_files(d: Path, skip: set) -> dict:
    """{relative posix path: sha16} of the inert data files under d (links / foreign files are not touched here)."""
    out, stack = {}, [Path(d)]
    while stack:
        cur = stack.pop()
        with os.scandir(cur) as it:
            for e in it:
                if e.is_symlink() or _is_junction(e):
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                elif e.is_file(follow_symlinks=False) and is_data_name(e.name):
                    rel = os.path.relpath(e.path, str(d)).replace(os.sep, "/")
                    if _key(Path(rel)) not in skip:
                        out[rel] = sha16_file(Path(e.path))
    return out


OUT_DIR = "out"                                     # B39 P-1e: output tray of a step inside the run copy
OUT_ROOT = "_kpp_out"                               # ... moved after the step to <root>/_kpp_out/<block>/<action>_<ts>/
RECEIPTS_DIR = "_receipts"                          # B40 NOTE-6: <root>/_kpp_out/_receipts/<block>/<tray name>.json
KPP_OUT_KEEP_DAYS = 30                              # B40 NOTE-6: a tray with a receipt older than this is removed


RETURNED_JOURNAL = "kpp_returned.json"              # B40 LOW-10: files after_step brought back into the block folder


def read_returned(block_d: Path) -> dict:
    """B40 LOW-10 (audit B39, Operator Q10=[1]): {relative path: sha16} of the files after_step returned into the block
    folder (journal kpp_returned.json, written only by after_step). Missing / unreadable / malformed -> {} (nothing is
    excluded, so a broken journal can only make the check stricter)."""
    try:
        raw = json.loads((Path(block_d) / RETURNED_JOURNAL).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    files = raw.get("files") if isinstance(raw, dict) else None
    if not isinstance(files, dict):
        return {}
    return {str(k): str(v) for k, v in files.items() if isinstance(k, str) and isinstance(v, str)}


def returned_checked(run: Path, data: dict) -> dict:
    """B42 P-1h (audit B41): the journal of origin as the CARD saw it. Parsed from the copy only if a journal file was
    among the checked data files of the copy (data = {rel: sha16} hashed by make_run_copy against the card) AND its
    bytes still have that sha16 now; anything else -- no journal at the check, a journal planted or changed since --
    -> {} (nothing counts as returned: every input is compared, the strict side)."""
    rel = next((r for r in data if _key(Path(r)) == _key(Path(RETURNED_JOURNAL))), None)
    if rel is None:
        return {}
    raw_path = Path(run) / rel
    try:
        raw = raw_path.read_bytes()
    except OSError:
        return {}
    if sha16_bytes(raw) != data[rel]:
        return {}
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}
    files = obj.get("files") if isinstance(obj, dict) else None
    if not isinstance(files, dict):
        return {}
    return {str(k): str(v) for k, v in files.items() if isinstance(k, str) and isinstance(v, str)}


def data16_of(data: dict, returned: dict) -> str:
    """B39 LOW-7 + B40 LOW-10: sha16 over {rel: sha16} of inert data files without the service files (is_report_name)
    and without the files after_step returned UNCHANGED (rel listed in the journal with the same sha16). A returned
    file that was edited afterwards is hashed like any input. The journal file itself is hashed: only after_step writes
    it, so a change between card and launch is a change of the inputs."""
    # B44 P-1i-r (audit B43): a report a past step left is an input of the next one like any other data file -- the
    # journal of origin no longer excludes anything (the `returned` argument is kept for the callers, not used).
    rows = sorted((r, h) for r, h in data.items() if not is_report_name(Path(r).name))
    return sha16_bytes(cs.canonical({"data": rows}))


def data_sha16(root: Path, block: str) -> str:
    """B39 LOW-7 (audit B38): sha16 over the inert data files of the block folder (relative name + sha16), the request
    files excluded (they have their own hash). Taken at the card, compared under the hold at the launch: a data file a
    step reads (config.json, requirements.txt ...) changed after the card -> pkg_changed. Not part of pkg_sha16, so
    the reports of a previous step do not break the REQUIRES chain. B40 LOW-10: reports are recognised by origin
    (journal of after_step), not by their name."""
    files = package_files(root, block) or {}
    d = block_dir(root, block)
    try:
        data = _data_files(d, {_key(Path(r)) for r in files})
    except OSError:
        return "unreadable"
    return data16_of(data, read_returned(d))


# B40 LOW-10 (Operator Q10=[1]): only service files of the KPP itself are recognised by name; a step input named
# like a report (config_report.json, x_metrics.csv) is hashed, reports of steps are excluded by the journal above.
# B41 LOW-10a (audit B40, g4): EXACT shapes of the names the KPP and the block scripts write, not prefixes -- an input
# kpp_settings.json / started.json / PROGRESS_notes.txt / x.flag is hashed like any other input.
_REPORT_RE = re.compile(r"^(?:REQUEST_B\d{2}[a-z]?_[A-Z_]+\.json"          # request_name()
                        r"|kpp_[a-z_]+_\d+(?:_\d{6})?\.log"                # launch log of Kpp.launch (_<stamp>)
                        r"|started_[a-z0-9_]+_\d+(?:_\d{6})?\.flag"        # Write-LaunchFlag of the block scripts
                        r"|PROGRESS_b\d{2}[a-z]?\.md)$", re.IGNORECASE)    # progress note of a block


def is_report_name(name: str) -> bool:
    """B39 LOW-7 / B40 LOW-10: service files of the KPP (the request, kpp_* receipts, launch flags, progress) -- they
    change between card and launch and stay out of data_sha16. Everything else is an input of a step and is hashed,
    unless after_step returned it unchanged (data16_of). The journal kpp_returned.json is NOT a service file."""
    return bool(_REPORT_RE.search(str(name)))


def _system_dir() -> Optional[str]:      # pragma: no cover -- Windows only
    """B40 NOTE-2: the System32 folder from the kernel (GetSystemDirectoryW), not from PATH or an environment value."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(520)
        n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 520)
        return buf.value if 0 < n < 520 else None
    except (OSError, AttributeError, ValueError):
        return None


def sys_tool(name: str, sysdir: Optional[str] = None) -> Optional[str]:
    """B40 NOTE-2 (audit B38/B39): full path of a Windows tool (whoami, icacls) in System32 -- a file of the same name
    earlier in PATH or in the working folder is never run. No System32 known -> None (the caller fails closed)."""
    d = sysdir if sysdir is not None else _system_dir()
    if not d:
        return None
    return str(Path(d) / f"{name}.exe")


def _current_sid(run=subprocess.run, tool=sys_tool) -> Optional[str]:
    exe = tool("whoami")
    if not exe:
        return None
    try:
        # B46: whoami writes the account name in the console code page; the SID is ASCII -- a name never breaks the step
        out = run([exe, "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", timeout=30,
                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        sid = out.strip().split(",")[-1].strip().strip('"')
        return sid if sid.startswith("S-1-") else None
    except (OSError, subprocess.SubprocessError):
        return None


def acl_argv(path: Path, sid: str) -> list:
    """B39 P-1d (audit B38, Operator Q3=[1]): icacls arguments for the run copy -- no inherited entries, full control
    only for the account of the bot (its SID) and SYSTEM."""
    return ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "/Q"]


def protect_dir(path: Path) -> bool:
    """Closes the folder to other accounts (Windows: icacls, see acl_argv). Elsewhere: mode 0700. -> success."""
    if os.name == "nt":                               # pragma: no cover -- exercised on the Windows CI job / PC
        return protect_dir_windows(path)
    try:
        os.chmod(path, 0o700)
        return True
    except OSError:
        return False


def protect_dir_windows(path: Path, run=subprocess.run, tool=sys_tool) -> bool:
    """B40 NOTE-2: the Windows part of protect_dir -- whoami and icacls by their full System32 path (sys_tool); a tool
    that cannot be located -> False, nothing is run."""
    sid = _current_sid(run, tool)
    exe = tool("icacls")
    if not sid or not exe:
        return False
    argv = acl_argv(path, sid)
    argv[0] = exe
    try:
        r = run(argv, capture_output=True, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _rmtree_force(path: Path) -> None:
    """Removes a run copy whose code files are read-only (B39 P-1d)."""
    import shutil
    import stat

    def _undo(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=_undo)


def make_run_copy(block_d: Path, files: dict, base: Path, want_data16: Optional[str] = None) -> Optional[tuple]:
    """B38 P-1c: a fresh folder under base with ONLY the listed package bytes (re-hashed after the copy) plus copies of
    the inert data files (reports a step may read). B39 P-1d: the base and the copy are closed to other accounts BEFORE
    anything is copied (protect_dir; failure -> no copy), the listed files are read-only in the copy; an empty output
    tray out/ is created. Honest limit: a process of the SAME account can still add a file -- after_step turns that RED.
    B40 P-1f (audit B39, Operator Q9=[1]): the data files are hashed IN THE COPY by the rule of the card (data16_of)
    and compared with want_data16 (the value stored with the pressed nonce); a mismatch -> the copy is removed -> None.
    -> (run folder, {data rel: sha16 of the copy}) | None (protection / copy / data check failed; folder removed)."""
    import shutil
    import stat
    import tempfile
    base = Path(base)
    base.mkdir(parents=True, exist_ok=True)
    if not protect_dir(base):
        return None
    run = Path(tempfile.mkdtemp(prefix="run_", dir=str(base)))
    try:
        if not protect_dir(run):
            raise OSError("run copy not protected")
        for rel, want in files.items():
            dst = run / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(block_d) / rel, dst)
            if sha16_file(dst) != want:
                raise OSError("copy differs")
            os.chmod(dst, stat.S_IREAD)
        skip = {_key(Path(r)) for r in files}
        for rel in _data_files(block_d, skip):
            dst = run / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(block_d) / rel, dst)
        data = _data_files(run, skip)                 # B40 P-1f: hashes of what the step will actually read
        if want_data16 is not None and data16_of(data, read_returned(run)) != want_data16:
            raise OSError("data copy differs from the card")
        for rel in data:                              # B41 P-1g (b) + B44 P-1k: every data file of the copy read-only
            os.chmod(run / rel, stat.S_IREAD)         # (same account: detection; the check is after_step)
        (run / OUT_DIR).mkdir(exist_ok=True)
        return run, data
    except OSError:
        _rmtree_force(run)
        return None


def copy_hold_paths(run: Path, files: dict, data_before: dict, returned_before: dict) -> list:
    """B43 P-1i (audit B42) + P-1i-p (RECON B43): what is held closed for writing in the COPY while the step runs --
    every package file of the copy and every input of the card (the data files data16_of hashes: not a KPP service
    file, not a report returned unchanged earlier). Reports and new files are not held: a step may rewrite a report
    and writes its output to out/ or under a new name."""
    # B44 P-1i-r / P-1k: EVERY data file of the copy is held -- reports of past steps and service files included; the
    # only output of a step is the tray out/ (returned_before is kept for the callers, not used).
    return [Path(run) / rel for rel in sorted(files)] + [Path(run) / rel for rel in sorted(data_before)]


def copy_unchanged(run: Path, files: dict, data_before: dict) -> bool:
    """B43 P-1i: the copy re-hashed UNDER the hold -- the package bytes and the whole data set (no file changed, gone or
    added since make_run_copy). Any difference or read error -> False (the step does not run)."""
    try:
        for rel, want in files.items():
            if sha16_file(Path(run) / rel) != want:
                return False
        return _data_files(Path(run), {_key(Path(r)) for r in files}) == dict(data_before)
    except OSError:
        return False


def _inside(child: Path, parent: Path) -> bool:
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def after_step(block_d: Path, run: Path, files: dict, data_before: dict, listed_live, out_dest: Optional[Path] = None,
               returned_before: Optional[dict] = None) -> str:
    """B38 P-1c + B39: the perimeter once more AFTER the step. Order (B39 LOW-8): 1 the block folder is checked first
    -- a foreign file / link there -> pkg_changed and NOTHING is copied back; 2 the output tray out/ of the copy is moved
    to out_dest (outside every block folder, never executed; any file type -- reports, pictures); 3 the copy without out/:
    a foreign file / link, a listed file changed or gone -> pkg_changed; 4 B44 P-1k / P-1i-r (audit B43): the data files
    of the copy outside out/ must be exactly those of the check -- a new one (any name, any case, any data extension,
    any sub-folder), a changed or a gone one -> pkg_changed. NOTHING goes back into the block folder and the journal of
    origin is never written: the only output of a step is the tray out/ (path in OKO_KPP_OUT). -> '' | 'pkg_changed'.
    B42 P-1h (audit B41): what counts as "returned earlier" is decided ONLY from returned_before -- the journal parsed
    from the copy BEFORE the step (bytes checked against the card by make_run_copy) -- never from the copy after the
    step (the step or anything of the same account may have written it). None (direct callers): the journal of the
    BLOCK folder, never the copy. The journal written back = returned_before + the files returned now."""
    import shutil
    bad = ""
    if foreign_exec(block_d, listed_live):
        bad = "pkg_changed"
    tray = Path(run) / OUT_DIR
    if out_dest is not None and tray.is_dir() and any(tray.iterdir()):
        try:
            Path(out_dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(tray), str(out_dest))
            write_out_receipt(Path(out_dest), time.time())   # B40 NOTE-6: what the tray held, when it was moved
        except OSError:
            bad = "pkg_changed"
    if tray.exists():
        _rmtree_force(tray)
    if foreign_exec(run, [run / r for r in files]):
        bad = "pkg_changed"
    for rel, want in files.items():
        try:
            if sha16_file(run / rel) != want:
                bad = "pkg_changed"
        except OSError:
            bad = "pkg_changed"
    if bad:
        return bad
    skip = {_key(Path(r)) for r in files}
    try:
        now = _data_files(run, skip)
    except OSError:
        return "pkg_changed"
    if input_changed(data_before, now, returned_before or {}):
        return "pkg_changed"          # B44 P-1k / P-1i-r: a new, changed or gone data file outside out/ -> RED
    return ""                         # B44 P-1k: nothing goes back into the block folder, the journal is not written


def input_changed(before: dict, now: dict, returned: dict) -> list:
    """B41 P-1g + B44 P-1k / P-1i-r (audit B43): the data files of the copy outside out/ after the step against the
    ones checked before it. Changed, gone or NEW -- whatever the name (service shape, a report returned by an earlier
    step, an unseen name) -- cannot be told apart from a swap or a planted input, so the result is RED and nothing goes
    back. The output of a step is the tray out/ only. `returned` is kept for the callers and not used.
    -> sorted list of the differing relative paths ([] = clean)."""
    return sorted(rel for rel in set(before) | set(now) if before.get(rel) != now.get(rel))


def _receipt_path(out_dest: Path) -> Path:
    """<root>/_kpp_out/<block>/<tray> -> <root>/_kpp_out/_receipts/<block>/<tray>.json"""
    out_dest = Path(out_dest)
    return out_dest.parent.parent / RECEIPTS_DIR / out_dest.parent.name / f"{out_dest.name}.json"


def write_out_receipt(out_dest: Path, now: float) -> Path:
    """B40 NOTE-6: receipt of a moved tray -- block, tray name, UTC time of the move, {rel: sha16} of every file.
    Kept apart from the tray (_receipts/), written atomically; the receipt stays when the tray is removed by age."""
    out_dest = Path(out_dest)
    files = {}
    for f in sorted(out_dest.rglob("*")):
        if f.is_file() and not f.is_symlink():
            files[f.relative_to(out_dest).as_posix()] = sha16_file(f)
    rp = _receipt_path(out_dest)
    rp.parent.mkdir(parents=True, exist_ok=True)
    body = {"schema": "kpp-out-receipt-1", "block": out_dest.parent.name, "tray": out_dest.name,
            "moved_at": dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "moved_ts": int(now), "files": files}
    tmp = rp.with_name(rp.name + ".tmp")
    tmp.write_text(json.dumps(body, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, rp)
    return rp


def prune_out(out_root: Path, now: float, keep_days: int = KPP_OUT_KEEP_DAYS) -> dict:
    """B40 NOTE-6: removes trays under out_root/<block>/ whose receipt says they were moved more than keep_days ago.
    Only a tray WITH a readable receipt naming it is ever removed (a folder the KPP did not write stays); the receipt
    gets "pruned_at". -> {"removed": [names], "kept": n, "failed": [names]} (failures are reported, not hidden)."""
    out_root = Path(out_root)
    res = {"removed": [], "kept": 0, "failed": []}
    rdir = out_root / RECEIPTS_DIR
    if not rdir.is_dir():
        return res
    limit = now - keep_days * 86400
    for rp in sorted(rdir.glob("*/*.json")):
        try:
            body = json.loads(rp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            res["failed"].append(rp.name)
            continue
        if not isinstance(body, dict) or body.get("pruned_at"):
            continue
        tray = out_root / rp.parent.name / rp.name[:-len(".json")]
        if body.get("tray") != tray.name or body.get("block") != rp.parent.name:
            res["failed"].append(rp.name)
            continue
        if not isinstance(body.get("moved_ts"), int) or body["moved_ts"] > limit:
            res["kept"] += 1
            continue
        try:
            if tray.is_symlink() or not _inside(tray, out_root):
                raise OSError("tray outside the output root")
            if tray.is_dir():
                _rmtree_force(tray)
            body["pruned_at"] = dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            tmp = rp.with_name(rp.name + ".tmp")
            tmp.write_text(json.dumps(body, sort_keys=True, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, rp)
            res["removed"].append(tray.name)
        except OSError:
            res["failed"].append(tray.name)
    return res


def write_returned(block_d: Path, back: dict, prior: Optional[dict] = None) -> None:
    """B40 LOW-10: merges {rel: sha16} of the files just returned into kpp_returned.json (atomic replace). B42 P-1h:
    prior = the journal as checked before the step (after_step); a journal file written meanwhile is not merged."""
    files = dict(read_returned(block_d) if prior is None else prior)
    files.update(back)
    path = Path(block_d) / RETURNED_JOURNAL
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"schema": "kpp-returned-v1", "files": dict(sorted(files.items()))},
                              ensure_ascii=True, indent=1), encoding="utf-8")
    os.replace(tmp, path)


class PackageHold:
    """B36 P-1 ("closed folder"): the package files stay open with read sharing only from the hash check under the
    hold until the step has ended, so nothing can write, replace, rename or delete them in between (a swapped file
    can no longer run after the check). Windows: CreateFileW(GENERIC_READ, FILE_SHARE_READ). Elsewhere (the KPP runs
    on the Windows PC only; CI on Linux) plain read handles -- the hash is still recomputed at launch."""

    def __init__(self, paths):
        self.paths = [Path(x) for x in paths]
        self._h = []

    def __enter__(self):
        try:
            for p in self.paths:
                self._h.append(_open_deny_write(p))
        except BaseException:
            self.close()
            raise
        return self

    def close(self) -> None:
        while self._h:
            _close_held(self._h.pop())

    def __exit__(self, *exc):
        self.close()
        return False


if os.name == "nt":                                    # pragma: no cover -- exercised on the Windows CI job / PC
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                 wintypes.DWORD, wintypes.HANDLE)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _INVALID = wintypes.HANDLE(-1).value

    def _open_deny_write(p: Path):
        # GENERIC_READ, FILE_SHARE_READ only (no write, no delete/rename), OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
        h = _k32.CreateFileW(str(p), 0x80000000, 0x00000001, None, 3, 0x80, None)
        if h is None or h == _INVALID:
            raise OSError(ctypes.get_last_error(), "package file not held", str(p))
        return h

    def _close_held(h) -> None:
        _k32.CloseHandle(h)
else:
    def _open_deny_write(p: Path):
        if not Path(p).is_file():
            raise FileNotFoundError(str(p))
        return open(p, "rb")

    def _close_held(h) -> None:
        h.close()


# ----------------------------------------------------------------------------------------------- elevation
def is_elevated() -> bool:
    """True when THIS process has an admin token (Windows) / is root. A KPP in such a process launches nothing (Q1)."""
    try:
        if os.name == "nt":
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        return hasattr(os, "geteuid") and os.geteuid() == 0
    except Exception:  # noqa: BLE001 -- unknown -> treat as elevated (fail-closed)
        return True


def needs_uac(script: Path) -> bool:
    """The step itself asks for elevation (its .cmd or its own .ps1 calls RunAs / Invoke-Elevated outside a comment
    or a function definition). Such a step is never launched by the button: code uac_needed, UAC by hand (Q1=[1])."""
    for f in (script, script.with_suffix(".ps1")):
        try:
            if f.is_file() and _UAC_CALL_RE.search(f.read_text(encoding="utf-8-sig", errors="replace")):
                return True
        except OSError:
            return True
    return False


# ----------------------------------------------------------------------------------------------- receipt (§5)
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC$")
_FORBIDDEN = re.compile(r"[\\/]|://|rtsp|traceback|exception|error|\b\d{1,3}(\.\d{1,3}){3}\b|[A-Za-z]:\\",
                        re.IGNORECASE)


def build_receipt(*, block: str, action: str, result: str, code: str, pkg_sha16: str, duration_s, time_utc,
                  zone: Optional["rc.Zone"] = None) -> "rc.Receipt":
    """Whitelist receipt: block, action, result (GREEN / RED / REFUSED), code (closed list), pkg sha16, duration, time.
    Any other value (a path, a URL, a traceback, free text) -> ReceiptError; nothing else is ever added.
    B35 part 6: assembled by the ONE shared builder (receipts.build): time stored UTC, shown in the Operator zone
    WITH its label (zone = explicit setting / home-road topology, else UTC); no label -> no receipt; receipt id line."""
    if not (block == "-" or BLOCK_RE.match(str(block))):
        raise ReceiptError("block")
    if not (action == "-" or action in ACTIONS):
        raise ReceiptError("action")
    if result not in RESULTS:
        raise ReceiptError("result")
    if code not in CODES:
        raise ReceiptError("code")
    if not (pkg_sha16 == "-" or (isinstance(pkg_sha16, str) and _SHA16_RE.match(pkg_sha16))):
        raise ReceiptError("pkg_sha16")
    if isinstance(duration_s, bool) or not isinstance(duration_s, int) or not 0 <= duration_s < 10 ** 6:
        raise ReceiptError("duration")
    if isinstance(time_utc, str) and not _TIME_RE.match(time_utc):
        raise ReceiptError("time")
    if (result == "GREEN") != (code == "ok"):
        raise ReceiptError("result_code")
    task = task_of(block) if block != "-" else "-"
    extra = ["нужны права администратора: подойди к ПК (UAC -- руками)"] if code == "uac_needed" else []
    try:
        return rc.build("kpp", {"block": task, "action": action, "result": RESULTS[result], "code": code,
                                "pkg_sha16": pkg_sha16, "duration_s": duration_s},
                        when=time_utc, zone=rc.operator_zone() if zone is None else zone, title="КПП · квитанция",
                        lines=["блок {block} · {action}", "итог {result} · код {code}", "пакет {pkg_sha16}",
                               "длительность {duration_s} с"], extra=extra)
    except rc.ReceiptError as e:
        raise ReceiptError(*e.args) from e


def fmt_time(t: Optional[dt.datetime], zone: Optional["rc.Zone"] = None) -> str:
    """B35-TIME: shown in the Operator zone with its label (a naive time is taken as UTC: Telegram dates are UTC)."""
    t = t or dt.datetime.now(dt.timezone.utc)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return rc.show(t, rc.operator_zone() if zone is None else zone)


def mind_ask_text(code: str, block: str) -> str:
    if code not in MIND_CODES:
        raise ReceiptError("mind_code")
    return f"Штаб ждёт твоего действия: {code} · блок {task_of(block)}"


def card_text(block: str, action: str, pkg: str) -> str:
    return (f"КПП · пакет готов\nкоманда: {canonical(action, block)}\nsha256 команды: {canon_sha256(action, block)[:16]}\n"
            f"блок {task_of(block)} · действие {action}\nпакет {pkg}\n"
            f"кнопка действует {NONCE_TTL_S // 60} мин; тишина / Отклонить / истёк срок = HALT"
            + ("\nпосле кнопки -- секретное слово" if action == "PROMOTE" else ""))


# ----------------------------------------------------------------------------------------------- results
@dataclass
class Decision:
    go: bool
    code: str                      # one of CODES (or "word_needed" / "rejected" for the bot's flow)
    block: str = "-"
    action: str = "-"
    pkg_sha16: str = "-"
    ref16: str = "-"
    nonce: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Card:
    nonce: str
    block: str
    action: str
    pkg_sha16: str
    chat_id: int
    text: str
    canon: str = ""


@dataclass
class Notice:
    block: str
    code: str
    text: str


def launch_env(environ) -> dict:
    """Environment of a launched step: secrets stripped (B35); B37 P-1a: cmd.exe must not look for programs in the
    current folder (NoDefaultCurrentDirectoryInExePath=1 -- a powershell.cmd next to the step is not run instead of
    PowerShell), PATH keeps only absolute folders (no '.', no relative entries)."""
    env = {k: v for k, v in environ.items() if not _SECRET_ENV_RE.search(k)}
    for k in [k for k in env if k.upper() == "PATH"]:
        env[k] = os.pathsep.join(x for x in env[k].split(os.pathsep) if x and os.path.isabs(x.strip('"')))
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"            # B39 P-1e: no __pycache__ in the run copy (no false pkg_changed)
    return env


OUT_ENV = "OKO_KPP_OUT"                              # B44 P-1k: absolute path of the tray out/ given to the step


def _default_launcher(script: Path, cwd: Path, log_path: Path, timeout_s: int) -> tuple:
    """cmd.exe /d /c <script> in the block folder, no shell string, no elevation, secrets stripped from the
    environment; output to a log file in the block folder (never to the receipt). -> (returncode, output text)."""
    env = launch_env(os.environ)
    env[OUT_ENV] = str(Path(cwd) / OUT_DIR)          # B44 P-1k: the only place a step may write its output
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(log_path, "wb") as lf:
        p = subprocess.run(["cmd.exe", "/d", "/c", str(script)], cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=lf,
                           stderr=subprocess.STDOUT, env=env, timeout=timeout_s, creationflags=flags, shell=False)
    return p.returncode, log_path.read_bytes().decode("utf-8", "replace")


# ----------------------------------------------------------------------------------------------- the checkpoint
class Kpp:
    def __init__(self, *, root: Optional[Path] = None, db: Optional[Path] = None, journal_db: Optional[Path] = None,
                 word_file: Optional[Path] = None, launcher: Optional[Callable] = None,
                 clock: Callable[[], float] = time.time, elevated: Callable[[], bool] = is_elevated,
                 holder: Optional[Callable] = None, run_base: Optional[Path] = None,
                 copy_holder: Optional[Callable] = None, audit_dir: Optional[Path] = None,
                 pub_file: Optional[Path] = None):
        self.root = Path(root or default_root())
        self.db = Path(db or default_db())
        self.audit_dir = Path(audit_dir) if audit_dir else default_audit_dir()               # B46 P-2 / K-2
        self.pub_file = Path(pub_file) if pub_file else REPO / ".github" / "consent_pub.txt"
        self.run_base = Path(run_base) if run_base else self.db.parent / "kpp_run"     # B38 P-1c: run copies
        self.out_pruned: Optional[dict] = None          # B40 NOTE-6: last prune_out result of a launch
        self.journal_db = Path(journal_db) if journal_db else cs.default_db()
        self.word_file = Path(word_file) if word_file else None
        self.launcher = launcher or _default_launcher
        self.clock = clock
        self.elevated = elevated
        self.holder = holder or (lambda paths: PackageHold(paths))     # B36 P-1
        self.copy_holder = copy_holder or (lambda paths: PackageHold(paths))   # B43 P-1i: the run copy
        self.boot_id = secrets.token_hex(8)
        self._mutex = threading.Lock()
        self.available()            # raises KppUnavailable when kpp.db is missing -- the bot keeps the KPP closed
        self._retire_old_boot()

    # ---- database (never created here: tools/kpp_admin.py init)
    def _con(self) -> sqlite3.Connection:
        if not self.db.is_file():
            raise KppUnavailable("kpp_db_missing")
        try:
            con = sqlite3.connect(self.db.resolve().as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)
            row = con.execute("SELECT v FROM meta WHERE k = 'schema'").fetchone()
        except sqlite3.Error as e:
            raise KppUnavailable("kpp_db_unreadable") from e
        if not row or row[0] != SCHEMA:
            con.close()
            raise KppUnavailable("kpp_db_schema")
        return con

    def available(self) -> None:
        self._con().close()

    def _retire_old_boot(self) -> None:
        con = self._con()
        try:
            con.execute("UPDATE nonce SET used = 1, state = 'retired' WHERE used = 0 AND boot_id != ?", (self.boot_id,))
            # a card of an older bot process that was never pressed is re-issued once by this process
            # re-sent ONCE (draft Q5): a card already re-issued after a restart is not re-sent again
            con.execute("UPDATE request SET state = 'retired' WHERE state = 'carded' AND reissued = 0 AND boot_id != ? AND "
                        "EXISTS (SELECT 1 FROM nonce n WHERE n.req_sha16 = request.req_sha16 AND n.block = request.block "
                        "AND n.action = request.action AND n.state = 'retired')", (self.boot_id,))
            con.execute("UPDATE request SET state = 'halt_restart' WHERE state = 'carded' AND reissued >= 1 AND "
                        "boot_id != ?", (self.boot_id,))
        finally:
            con.close()

    def _word_path(self) -> Path:
        return self.word_file or default_word_file()

    # ---- journal (§6): one consent row per event; ts = Telegram server time, recorded_at = PC time
    # B35 part 6: who signs each journal line. KPP is deterministic -> checked_by_model "none" (LLM: none).
    # initiated_by: the card origin (request file = mind, text console = operator); confirmed_by_human: operator only
    # where a human act (press / word / reject) is part of the event.
    HUMAN_EVENTS = ("press", "launch", "result", "reject", "word", "refuse_reason")
    OPERATOR_EVENTS = ("console", "word")
    JOURNAL_EVENTS = ("refuse", "notice", "card", "halt", "launch", "result", "reject", "press", "refuse_reason",
                      "console", "word")

    def _origin(self, ref16: str) -> str:
        if not re.match(r"^[0-9a-f]{16}$", str(ref16)):
            return "mind"
        try:
            con = self._con()
        except KppUnavailable:
            return "mind"
        try:
            row = con.execute("SELECT req_sha16 FROM nonce WHERE substr(ref, 1, 16) = ? LIMIT 1", (ref16,)).fetchone()
        finally:
            con.close()
        return "operator" if row and row[0] == CONSOLE_REQ else "mind"

    def journal(self, event: str, code: str, *, block: str, action: str, pkg: str, ref16: str,
                tg_time: Optional[dt.datetime], answer: int, reason: str = "", rid: str = "",
                signers: Optional[dict] = None) -> str:
        """One consent row (existing layer) + one signed line in journal_b35.jsonl next to consent.db; the consent
        row's question_sha16 is the sha16 of the signed line body, so the signers are bound to the consent chain."""
        if event not in self.JOURNAL_EVENTS:
            raise rc.JournalError("event")
        pc = dt.datetime.now(dt.timezone.utc)   # B44-2: recorded_at in UTC
        exact = tg_time is not None
        t = tg_time if exact else dt.datetime.now(dt.timezone.utc)
        if t.tzinfo is not None:
            t = t.astimezone(dt.timezone.utc).replace(tzinfo=None)
        ts = t
        task = task_of(block) if BLOCK_RE.match(str(block)) else None
        rs = reason if re.match(r"^[a-z][a-z0-9_]{0,24}$", str(reason or "")) else ""
        qid = f"kpp.{event}.{rs + '.' if rs else ''}{ref16 if re.match(r'^[0-9a-f]{16}$', ref16) else 'none'}"
        sg = signers if signers is not None else {
            "initiated_by": "operator" if event in self.OPERATOR_EVENTS else self._origin(ref16),
            "checked_by_model": "none",
            "confirmed_by_human": "operator" if event in self.HUMAN_EVENTS else "no"}
        body = rc.journal_body(event, code, **sg, fields={"block": str(block), "action": str(action), "pkg": str(pkg),
                                                         "ref": str(ref16), "reason": rs, "boot": self.boot_id},
                               tg_time=ts.replace(tzinfo=dt.timezone.utc) if exact else None, rid=rid)
        r = cs.add({"ts": ts.isoformat(), "ts_exact": exact, "source": "telegram", "question_id": qid,
                    "answer": int(answer), "question_sha16": rc.body_sha16(body), "question_code": "kpp_" + code,
                    "task": task, "origin": "live"}, self.journal_db, now=pc)
        rc.append_journal(rc.journal_for(self.journal_db), {**body, "entry_id": r["entry_id"]})
        return r["entry_id"]

    # ---- requests -> cards / notices
    def _read_request(self, block: str, path: Path) -> tuple:
        """-> (action, data, req_sha16) | raises ValueError(code). Exactly the allowed keys; block/action = file name."""
        raw = path.read_bytes()
        if len(raw) > 4096:
            raise ValueError("size")
        data = json.loads(raw.decode("utf-8-sig"))
        m = re.match(r"^REQUEST_(B\d{2}[a-z]?)_([A-Z_]+)\.json$", path.name)
        if not isinstance(data, dict) or not m or m.group(1) != task_of(block):
            raise ValueError("name")
        action = m.group(2)
        if action not in ACTIONS:
            raise ValueError("action")
        allowed = {"block", "action", "pkg_sha16", "seq"} if action != "MIND_ASK" else {"block", "action", "code", "seq"}
        if set(data) - allowed or data.get("block") != block or data.get("action") != action:
            raise ValueError("fields")
        if action == "MIND_ASK" and data.get("code") not in MIND_CODES:
            raise ValueError("mind_code")
        seq = data.get("seq", 0)
        if isinstance(seq, bool) or not isinstance(seq, int) or not 0 <= seq < 10 ** 9:
            raise ValueError("seq")
        if "pkg_sha16" in data and not (isinstance(data["pkg_sha16"], str) and _SHA16_RE.match(data["pkg_sha16"])):
            raise ValueError("pkg_field")
        return action, data, sha16_bytes(raw)

    def scan(self, owner_id: Optional[int]) -> list:
        """New request files -> [Card | Notice]. A request is handled once per content (req_sha16); a refused one is
        journaled (code precondition / pkg_changed) and gets no card. owner_id None (Host-Only closed) -> nothing."""
        out = []
        if type(owner_id) is not int or owner_id <= 0:
            return out
        if not self.root.is_dir():
            return out
        for d in sorted(self.root.iterdir()):
            if not d.is_dir() or not BLOCK_RE.match(d.name):
                continue
            for f in sorted(d.glob("REQUEST_*.json")):
                item = self._scan_one(d.name, f, owner_id)
                if item is not None:
                    out.append(item)
        return out

    def _seen(self, con, req16: str, block: str, action: str) -> bool:
        return con.execute("SELECT 1 FROM request WHERE req_sha16 = ? AND block = ? AND action = ? AND state != 'retired'",
                           (req16, block, action)).fetchone() is not None

    def _scan_one(self, block: str, f: Path, owner_id: int):
        try:
            raw16 = sha16_file(f)
        except OSError:
            return None
        con = self._con()
        try:
            m = re.match(r"^REQUEST_B\d{2}[a-z]?_([A-Z_]+)\.json$", f.name)
            act_name = m.group(1) if m and m.group(1) in ACTIONS else "-"
            if self._seen(con, raw16, block, act_name):
                return None
            now = self.clock()
            try:
                action, data, req16 = self._read_request(block, f)
            except (ValueError, OSError, UnicodeDecodeError):
                con.execute("INSERT OR IGNORE INTO request VALUES (?, ?, ?, ?, ?, 'refused', 0)",
                            (raw16, block, act_name, self.boot_id, now))
                self.journal("refuse", "precondition", block=block, action=act_name, pkg="-", ref16="-",
                             tg_time=None, answer=0)
                return None
            if action == "MIND_ASK":
                con.execute("INSERT OR IGNORE INTO request VALUES (?, ?, ?, ?, ?, 'notice', 0)",
                            (req16, block, action, self.boot_id, now))
                self.journal("notice", "ok", block=block, action=action, pkg="-", ref16="-", tg_time=None, answer=1)
                return Notice(block, data["code"], mind_ask_text(data["code"], block))
            pkg, why, _names = package_sha16(self.root, block)
            code = ""
            if pkg is None or ("pkg_sha16" in data and data["pkg_sha16"] != pkg):
                code = "pkg_changed"
            else:
                code = self._condition(con, block, action, pkg)
            if code:
                con.execute("INSERT OR IGNORE INTO request VALUES (?, ?, ?, ?, ?, 'refused', 0)",
                            (req16, block, action, self.boot_id, now))
                self.journal("refuse", code, block=block, action=action, pkg=pkg or "-", ref16="-", tg_time=None,
                             answer=0)
                return None
            prev = con.execute("SELECT state, reissued FROM request WHERE req_sha16 = ? AND block = ? AND action = ?",
                               (req16, block, action)).fetchone()
            reissued = 1 if prev is not None and prev[0] == "retired" else 0
            return self._issue(con, block, action, pkg, req16, owner_id, now, reissued)
        finally:
            con.close()

    def _issue(self, con, block: str, action: str, pkg: str, req16: str, owner_id: int, now: float,
               reissued: int = 0) -> "Card":
        nonce = new_nonce()
        con.execute("BEGIN IMMEDIATE")
        if req16 != CONSOLE_REQ:
            con.execute("INSERT OR REPLACE INTO request VALUES (?, ?, ?, ?, ?, 'carded', ?)",
                        (req16, block, action, self.boot_id, now, reissued))
        con.execute("INSERT INTO nonce (ref, block, action, pkg_sha16, req_sha16, issued_at, expires_at, chat_id, "
                    "owner_id, used, state, boot_id, canon_sha256, data_sha16) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'issued', ?, ?, ?)",
                    (nonce_ref(nonce), block, action, pkg, req16, now, now + NONCE_TTL_S, owner_id, owner_id,
                     self.boot_id, canon_sha256(action, block), data_sha16(self.root, block)))
        con.execute("COMMIT")
        return Card(nonce, block, action, pkg, owner_id, card_text(block, action, pkg), canonical(action, block))

    def console(self, text: str, *, user_id, chat_id, chat_type: str, owner_id: Optional[int]):
        """Text console (addendum1 sec 2): -> None (not a console command) | Card | Decision (refused, closed code).
        Same owner / private-chat rule and the same package + condition checks as a request card."""
        parsed = parse_console(text)
        if parsed is None:
            return None
        if type(owner_id) is not int or user_id != owner_id or chat_type != "private" or chat_id != owner_id:
            return Decision(False, "wrong_user", extra={"reason": "console_wrong_user"})
        if parsed == "invalid":
            return Decision(False, "precondition", extra={"reason": "console_not_allowlisted"})
        action, block = parsed
        con = self._con()
        try:
            pkg, _why, _n = package_sha16(self.root, block)
            if pkg is None:
                return Decision(False, "pkg_changed", block, action, extra={"reason": "console_pkg_incomplete"})
            code = self._condition(con, block, action, pkg)
            if code:
                return Decision(False, code, block, action, pkg, extra={"reason": "console_condition"})
            return self._issue(con, block, action, pkg, CONSOLE_REQ, owner_id, self.clock())
        finally:
            con.close()

    def card_sent(self, card: Card, tg_time: Optional[dt.datetime], msg_id: Optional[int] = None) -> bool:
        """Journal 'card issued' after Telegram accepted the card; journal failure -> the nonce is killed."""
        ref = nonce_ref(card.nonce)
        if type(msg_id) is int:
            con = self._con()
            try:
                con.execute("UPDATE nonce SET msg_id = ? WHERE ref = ?", (msg_id, ref))
            finally:
                con.close()
        try:
            self.journal("card", "ok", block=card.block, action=card.action, pkg=card.pkg_sha16, ref16=ref[:16],
                         tg_time=tg_time, answer=1)
            return True
        except Exception:  # noqa: BLE001
            self.kill(card.nonce)
            return False

    def kill(self, nonce: str) -> None:
        con = self._con()
        try:
            con.execute("UPDATE nonce SET used = 1, state = 'killed' WHERE ref = ?", (nonce_ref(nonce),))
        finally:
            con.close()

    def expire_due(self) -> list:
        """Silence until the TTL = HALT: unpressed nonces past their time are closed (used, state 'expired') and
        journaled as event 'halt'. -> [(chat_id, msg_id, block, action)] of the cards to close in Telegram."""
        con = self._con()
        out = []
        try:
            now = self.clock()
            rows = con.execute("SELECT ref, block, action, pkg_sha16, chat_id, msg_id FROM nonce WHERE used = 0 AND "
                               "state = 'issued' AND expires_at <= ?", (now,)).fetchall()
            for ref, block, action, pkg, chat, mid in rows:
                cur = con.execute("UPDATE nonce SET used = 1, state = 'expired' WHERE ref = ? AND used = 0", (ref,))
                if cur.rowcount == 1:
                    out.append((chat, mid, block, action, pkg, ref[:16]))
        finally:
            con.close()
        for chat, mid, block, action, pkg, r16 in out:
            try:
                self.journal("halt", "nonce_expired", block=block, action=action, pkg=pkg, ref16=r16, tg_time=None,
                             answer=0, reason="ttl_silence")
            except Exception as e:  # noqa: BLE001 -- the nonce is closed anyway (fail-closed); the trace is not lost
                _log.error("[KPP] halt journal not written ref16=%s block=%s: %s", r16, block, type(e).__name__)
        return [(c, m, b, a) for c, m, b, a, _p, _r in out]

    # ---- conditions (§2, Q1)
    def _condition(self, con, block: str, action: str, pkg: str) -> str:
        if action not in LAUNCH_ACTIONS:
            return "precondition"
        _p, _w, names = package_sha16(self.root, block)
        sp = script_path(self.root, block, action)
        if sp.name not in names or not sp.is_file():
            return "precondition"
        need = REQUIRES.get(action)
        if need and not con.execute("SELECT 1 FROM launch WHERE block = ? AND action = ? AND pkg_sha16 = ? AND "
                                    "result = 'GREEN'", (block, need, pkg)).fetchone():
            return "precondition"
        if action == "PROMOTE" and not self._audit_gate_ok(block, self._stage_sha(con, block, pkg)):
            return "precondition"
        if self.elevated() or needs_uac(sp):
            return "uac_needed"
        return ""

    @staticmethod
    def _stage_sha(con, block: str, pkg: str) -> str:
        """B46 P-2: STAGE_SHA of the LAST finished STAGE of this package, '' unless that launch was GREEN."""
        row = con.execute("SELECT result, out_sha FROM launch WHERE block = ? AND action = 'STAGE' AND pkg_sha16 = ? AND "
                          "result IS NOT NULL ORDER BY id DESC LIMIT 1", (block, pkg)).fetchone()
        return str(row[1] or "") if row and row[0] == "GREEN" else ""

    def _audit_gate_ok(self, block: str, stage_sha: str) -> bool:
        """B46 P-2 / K-2: the same check as the promote script (tools/audit_gate.py): the gate, the audit file outside
        the exchange folder, the Operator's seal -- all for the SHA this KPP saw the STAGE step print."""
        if not stage_sha or self.audit_dir is None or self.audit_dir.resolve().is_relative_to(self.root.resolve()):
            return False
        d, t = block_dir(self.root, block), task_of(block)
        try:
            why, _info = _audit_gate_tool().check(d / f"AUDIT_GATE_{t}.txt", self.audit_dir, stage_sha, block=t,
                                                  seal=d / f"AUDIT_SEAL_{t}.txt", pub=self.pub_file,
                                                  now=dt.datetime.fromtimestamp(self.clock(), dt.timezone.utc))
        except (OSError, UnicodeDecodeError) as e:
            _log.error("[KPP] audit gate unreadable block=%s: %s", block, type(e).__name__)
            return False
        return why == ""

    # ---- the press (§3)
    def press(self, data: str, *, user_id, chat_id, chat_type: str, owner_id: Optional[int]) -> Decision:
        m = CB_RE.match(data or "")
        if type(owner_id) is not int or type(user_id) is not int or user_id != owner_id or chat_type != "private" \
                or chat_id != owner_id:
            ref = nonce_ref(m.group(2))[:16] if m else "-"
            return Decision(False, "wrong_user", ref16=ref)
        if not m:                                                # not a nonce of ours (path / extra field / junk)
            return Decision(False, "nonce_expired", extra={"reason": "callback_malformed"})
        kind, nonce = m.group(1), m.group(2)
        ref = nonce_ref(nonce)
        with self._mutex:
            con = self._con()
            try:
                row = con.execute("SELECT block, action, pkg_sha16, req_sha16, expires_at, chat_id, owner_id, used, "
                                  "state, boot_id, canon_sha256 FROM nonce WHERE ref = ?", (ref,)).fetchone()
                if row is None:
                    return Decision(False, "nonce_expired", ref16=ref[:16], extra={"reason": "nonce_unknown"})
                block, action, pkg, req16, exp, r_chat, r_owner, used, state, boot, canon = row
                d = Decision(False, "", block, action, pkg, ref[:16], nonce)
                if not _canon_ok(action, block, canon):       # shown (hash at issue) != executed (row) -> refuse
                    con.execute("UPDATE nonce SET used = 1, state = 'refused' WHERE ref = ?", (ref,))
                    d.code, d.extra = "precondition", {"reason": "canon_mismatch"}
                    return d
                if r_owner != user_id or r_chat != chat_id:
                    d.code = "wrong_user"
                    return d
                if used:
                    d.code = "nonce_used"
                    return d
                if boot != self.boot_id or self.clock() >= exp:
                    d.code = "nonce_expired"
                    d.extra = {"reason": "other_boot" if boot != self.boot_id else "ttl"}
                    return d
                if kind == "kr":
                    con.execute("UPDATE nonce SET used = 1, state = 'rejected' WHERE ref = ? AND used = 0", (ref,))
                    d.code = "rejected"
                    return d
                if action == "PROMOTE":
                    if self._word_locked(con):
                        d.code = "word_locked"
                        return d
                    con.execute("UPDATE nonce SET used = 1, state = 'word_wait', word_until = ? WHERE ref = ? AND "
                                "used = 0", (min(exp, self.clock() + WORD_WAIT_S), ref))
                    code = self._recheck(con, block, action, pkg, req16)
                    if code:
                        con.execute("UPDATE nonce SET state = 'refused' WHERE ref = ?", (ref,))
                        d.code = code
                        return d
                    d.code = "word_needed"
                    return d
                return self._take(con, d, ref, req16, "issued")
            finally:
                con.close()

    def _take(self, con, d: Decision, ref: str, req16: str, from_state: str) -> Decision:
        """Checks 5 + 6 in one transaction (lock free -> take it; nonce marked used / word_wait -> pressed), then
        3 + 4 recomputed under the lock (files may change between card and press). Busy leaves the nonce untouched."""
        con.execute("BEGIN IMMEDIATE")
        try:
            lk = con.execute("SELECT holder, since FROM lock WHERE id = 1").fetchone()
            if lk is not None and self.clock() - lk[1] < LOCK_STALE_S:
                con.execute("ROLLBACK")
                d.code = "busy"
                return d
            if from_state == "issued":
                cur = con.execute("UPDATE nonce SET used = 1, state = 'pressed' WHERE ref = ? AND used = 0", (ref,))
            else:
                cur = con.execute("UPDATE nonce SET state = 'pressed' WHERE ref = ? AND state = 'word_wait'", (ref,))
            if cur.rowcount != 1:
                con.execute("ROLLBACK")
                d.code = "nonce_used"
                return d
            con.execute("INSERT OR REPLACE INTO lock (id, holder, since) VALUES (1, ?, ?)", (d.ref16, self.clock()))
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        code = self._recheck(con, d.block, d.action, d.pkg_sha16, req16)
        if code:
            self._release(con, d.ref16)
            con.execute("UPDATE nonce SET state = 'refused' WHERE ref = ?", (ref,))
            d.code = code
            return d
        d.go, d.code = True, "ok"
        return d

    def _recheck(self, con, block, action, pkg, req16) -> str:
        now_pkg, _w, _n = package_sha16(self.root, block)
        if now_pkg != pkg:
            return "pkg_changed"
        if req16 == CONSOLE_REQ:                          # console card: no request file, the canonical hash holds
            return self._condition(con, block, action, pkg)
        rq = block_dir(self.root, block) / request_name(block, action)
        try:
            if sha16_file(rq) != req16:
                return "pkg_changed"
        except OSError:
            return "pkg_changed"
        return self._condition(con, block, action, pkg)

    def _pressed_canon_ok(self, d: Decision) -> bool:
        con = self._con()
        try:
            r = con.execute("SELECT block, action, canon_sha256, state FROM nonce WHERE substr(ref, 1, 16) = ? AND "
                            "state = 'pressed'", (d.ref16,)).fetchall()
        finally:
            con.close()
        return len(r) == 1 and r[0][0] == d.block and r[0][1] == d.action and _canon_ok(d.action, d.block, r[0][2])

    def _data16(self, ref16: str) -> Optional[str]:
        """B39 LOW-7: data_sha16 stored with the pressed nonce; None when not exactly one pressed row."""
        con = self._con()
        try:
            r = con.execute("SELECT data_sha16 FROM nonce WHERE substr(ref, 1, 16) = ? AND state = 'pressed'",
                            (ref16,)).fetchall()
        finally:
            con.close()
        return r[0][0] if len(r) == 1 else None

    def _req16(self, ref16: str) -> Optional[str]:
        """req_sha16 of the pressed nonce (B36 P-1 recheck at launch); None when not exactly one pressed row."""
        con = self._con()
        try:
            r = con.execute("SELECT req_sha16 FROM nonce WHERE substr(ref, 1, 16) = ? AND state = 'pressed'",
                            (ref16,)).fetchall()
        finally:
            con.close()
        return r[0][0] if len(r) == 1 else None

    def _release(self, con, ref16: str) -> None:
        con.execute("DELETE FROM lock WHERE id = 1 AND holder = ?", (ref16,))

    def release(self, d: Decision) -> None:
        con = self._con()
        try:
            self._release(con, d.ref16)
        finally:
            con.close()

    # ---- the secret word (Q2=[1], PROMOTE only)
    def _word_locked(self, con) -> bool:
        r = con.execute("SELECT locked FROM word WHERE id = 1").fetchone()
        return bool(r and r[0])

    def _word_match(self, word: str) -> bool:
        try:
            rec = json.loads(self._word_path().read_text(encoding="ascii"))
            salt = bytes.fromhex(rec["salt"])
            want = bytes.fromhex(rec["dk"])
            got = hashlib.scrypt(word.encode("utf-8"), salt=salt, n=int(rec["n"]), r=int(rec["r"]), p=int(rec["p"]),
                                 maxmem=SCRYPT_MAXMEM, dklen=len(want))
        except Exception:  # noqa: BLE001 -- no fingerprint / broken file -> never a match (fail-closed)
            return False
        return hmac.compare_digest(got, want)

    def word_configured(self) -> bool:
        return self._word_path().is_file()

    def word_waiting(self, owner_id: int) -> bool:
        con = self._con()
        try:
            return con.execute("SELECT 1 FROM nonce WHERE state = 'word_wait' AND owner_id = ? AND word_until > ? AND "
                               "boot_id = ?", (owner_id, self.clock(), self.boot_id)).fetchone() is not None
        finally:
            con.close()

    def word_attempt(self, text: str, *, user_id, chat_id, chat_type: str, owner_id: Optional[int]) -> tuple:
        """A text message of the owner. -> (kind, Decision | None):
          'pass'         -- not a word attempt: the message goes on as usual (not waiting, not the word);
          'out_of_turn'  -- the word without a PROMOTE button: deleted, never accepted later;
          'silent'       -- the word is locked (3 errors): deleted, no reply, nothing launched;
          'locked_now'   -- this was the 3rd error: deleted, one MIND_ASK notice, then silence;
          'wrong'        -- deleted, error counted;
          'go' / 'refused' -- the word was right: Decision of the launch (lock + checks 3-6 again).
        The word itself is never stored, logged or returned."""
        if type(owner_id) is not int or user_id != owner_id or chat_type != "private" or chat_id != owner_id:
            return "pass", None
        with self._mutex:
            con = self._con()
            try:
                row = con.execute("SELECT ref, block, action, pkg_sha16, req_sha16 FROM nonce WHERE state = 'word_wait' "
                                  "AND owner_id = ? AND word_until > ? AND boot_id = ? ORDER BY issued_at DESC LIMIT 1",
                                  (owner_id, self.clock(), self.boot_id)).fetchone()
                if row is None:
                    if len(text) <= 128 and self.word_configured() and self._word_match(text):
                        return ("silent" if self._word_locked(con) else "out_of_turn"), None
                    return "pass", None
                if self._word_locked(con):
                    return "silent", None
                ok = self._word_match(text)
                ref, block, action, pkg, req16 = row
                if not ok:
                    con.execute("INSERT OR IGNORE INTO word (id, fails, locked, since) VALUES (1, 0, 0, NULL)")
                    con.execute("UPDATE word SET fails = fails + 1 WHERE id = 1")
                    fails = con.execute("SELECT fails FROM word WHERE id = 1").fetchone()[0]
                    if fails >= WORD_MAX_FAILS:
                        con.execute("UPDATE word SET locked = 1, since = ? WHERE id = 1", (self.clock(),))
                        con.execute("UPDATE nonce SET state = 'word_locked' WHERE ref = ?", (ref,))
                        return "locked_now", Decision(False, "precondition", block, action, pkg, ref[:16])
                    return "wrong", Decision(False, "precondition", block, action, pkg, ref[:16])
                con.execute("INSERT OR REPLACE INTO word (id, fails, locked, since) VALUES (1, 0, 0, NULL)")
                d = self._take(con, Decision(False, "", block, action, pkg, ref[:16]), ref, req16, "word_wait")
                return ("go" if d.go else "refused"), d
            finally:
                con.close()

    # ---- the launch (only after a go Decision; the lock is released in finally)
    def launch(self, d: Decision) -> dict:
        """Runs exactly the step of the Decision (path built here). -> {result GREEN|RED|REFUSED, code, duration_s}.
        GREEN only when the exit code is 0 AND the last 'SIGNAL:' line of the output is 'SIGNAL: 1'."""
        if not d.go or d.code != "ok":
            return {"result": "REFUSED", "code": d.code if d.code in CODES else "internal", "duration_s": 0}
        if not self._pressed_canon_ok(d):              # the executed command = the shown one, else nothing runs
            self.release(d)
            return {"result": "REFUSED", "code": "precondition", "duration_s": 0}
        t0 = self.clock()
        result, code, out_sha = "RED", "internal", None
        con = self._con()
        try:
            cur = con.execute("INSERT INTO launch (ref16, block, action, pkg_sha16, started_at) VALUES (?, ?, ?, ?, ?)",
                              (d.ref16, d.block, d.action, d.pkg_sha16, t0))
            lid = cur.lastrowid
            try:
                sp = script_path(self.root, d.block, d.action)
                stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
                log_path = block_dir(self.root, d.block) / f"kpp_{d.action.lower()}_{stamp}.log"
                # B36 P-1: hold the package (and its request file) closed for writing, recheck hash / request /
                # condition UNDER the hold, then run; the hold ends only after the step has ended.
                held = package_paths(self.root, d.block)
                pkg_listed = bool(held)
                req16 = self._req16(d.ref16)
                if req16 is not None and req16 != CONSOLE_REQ:
                    held.append(block_dir(self.root, d.block) / request_name(d.block, d.action))
                hold, post = None, ""
                try:
                    hold = self.holder(held)
                    hold.__enter__()
                except OSError:
                    hold = None
                if hold is None or req16 is None or not pkg_listed:
                    result, code, rc, out = "REFUSED", "pkg_changed", None, ""
                else:
                    try:
                        code = self._recheck(con, d.block, d.action, d.pkg_sha16, req16) or "ok"
                        if code == "ok" and self._data16(d.ref16) != data_sha16(self.root, d.block):
                            code = "pkg_changed"          # B39 LOW-7: a data file changed after the card
                        if code != "ok":
                            result, rc, out = "REFUSED", None, ""
                        else:
                            # B38 P-1c (audit B37): the step runs from a COPY of the checked bytes in a run folder of
                            # the bot, not from the block folder that stays open while the step runs (up to 3 h)
                            files = package_files(self.root, d.block)
                            made = (make_run_copy(sp.parent, files, self.run_base, self._data16(d.ref16))
                                    if files else None)   # B40 P-1f: second stage -- the copy against the card
                            if made is None:
                                result, code, rc, out = "REFUSED", "pkg_changed", None, ""
                            else:
                                run_dir, data_before = made
                                returned_before = returned_checked(run_dir, data_before)   # B42 P-1h: before the step
                                out_dest = (self.root / OUT_ROOT / d.block /
                                            f"{d.action.lower()}_{stamp}_{d.ref16[:8]}")
                                # B43 P-1i: the copy (package + inputs) is held closed for writing from a re-hash
                                # UNDER the hold until after_step has checked it; released before the copy is removed
                                chold = None
                                try:
                                    chold = self.copy_holder(copy_hold_paths(run_dir, files, data_before,
                                                                        returned_before))
                                    chold.__enter__()
                                except OSError:
                                    chold = None
                                try:
                                    if chold is None or not copy_unchanged(run_dir, files, data_before):
                                        result, code, rc, out = "REFUSED", "pkg_changed", None, ""
                                    else:
                                        code = "internal"
                                        try:
                                            rc, out = self.launcher(run_dir / sp.name, run_dir, log_path,
                                                                    LAUNCH_TIMEOUT_S)
                                        except OSError as e:
                                            rc, out = None, ""
                                            code = ("uac_needed"
                                                    if getattr(e, "winerror", None) == ERROR_ELEVATION_REQUIRED
                                                    else "internal")
                                        except subprocess.TimeoutExpired:
                                            rc, out, code = None, "", "script_red"
                                        finally:
                                            post = after_step(sp.parent, run_dir, files, data_before, held,
                                                              out_dest, returned_before)
                                finally:
                                    if chold is not None:
                                        chold.__exit__(None, None, None)
                                    _rmtree_force(run_dir)
                                    self.out_pruned = prune_out(self.root / OUT_ROOT, time.time())   # B40 NOTE-6
                    finally:
                        hold.__exit__(None, None, None)
                if rc is not None:
                    sig = _SIGNAL_RE.findall(out or "")
                    if post:
                        result, code = "RED", post           # B38 P-1c: GREEN only for an unchanged perimeter
                    elif rc == 0 and sig and sig[-1] == "1":
                        result, code = "GREEN", "ok"
                        shas = _STAGE_SHA_RE.findall(out or "") if d.action == "STAGE" else []
                        out_sha = shas[0] if len(shas) == 1 else None      # B46 P-2: none / several -> no PROMOTE
                    elif _UAC_OUT_RE.search(out or ""):
                        code = "uac_needed"
                    else:
                        code = "script_red"
                elif post:
                    result, code = "RED", post
            except Exception:  # noqa: BLE001 -- a broken launch is RED internal, never GREEN
                # B44 S1-a (audit B43 NOTE): the result is explicit AND the cause reaches the log
                _log.exception("[KPP] launch failed block=%s action=%s -> RED internal", d.block, d.action)
                result, code = "RED", "internal"
            dur = int(round(self.clock() - t0))
            con.execute("UPDATE launch SET ended_at = ?, result = ?, code = ?, out_sha = ? WHERE id = ?",
                        (self.clock(), result, code, out_sha, lid))
            return {"result": result, "code": code, "duration_s": max(0, dur)}
        finally:
            try:
                self._release(con, d.ref16)
            finally:
                con.close()


def _canon_ok(action: str, block: str, stored: str) -> bool:
    try:
        return hmac.compare_digest(canon_sha256(action, block), str(stored or ""))
    except ValueError:
        return False


# ----------------------------------------------------------------------------------------------- PC steps
def init_db(db: Path) -> None:
    """Operator step on the PC (tools/kpp_admin.py init): creates kpp.db. The bot never does this."""
    db = Path(db)
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    try:
        for s in DDL:
            con.execute(s)
        if "out_sha" not in [r[1] for r in con.execute("PRAGMA table_info(launch)")]:      # B46: v3 -> v4, rows kept
            con.execute("ALTER TABLE launch ADD COLUMN out_sha TEXT")
        con.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('schema', ?)", (SCHEMA,))
        con.commit()
    finally:
        con.close()


def set_word(word: str, path: Path) -> None:
    """Fingerprint only: random salt + scrypt (slow) -> JSON outside git. The word is not kept anywhere."""
    if not isinstance(word, str) or len(word) < 6 or len(word) > 128 or word.startswith("/") or word != word.strip():
        raise ValueError("word: 6..128 characters, no leading '/', no outer spaces")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(word.encode("utf-8"), salt=salt, n=SCRYPT["n"], r=SCRYPT["r"], p=SCRYPT["p"],
                        maxmem=SCRYPT_MAXMEM, dklen=32)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"v": 1, "kdf": "scrypt", "salt": salt.hex(), **SCRYPT, "dk": dk.hex()}),
                   encoding="ascii")
    os.replace(tmp, path)


def reset_word(db: Path) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.execute("INSERT OR REPLACE INTO word (id, fails, locked, since) VALUES (1, 0, 0, NULL)")
        con.commit()
    finally:
        con.close()
