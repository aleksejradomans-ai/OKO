"""B34b CRLF addendum: fixtures that feed a hash, a seal, a blob or a git commit write exact bytes on every OS, and the
temporary git repos of the tests pin line endings (Git for Windows ships core.autocrlf=true in its system config).

Point 3: regression of the fixture fix (static check of the fixture files + raw bytes) and the audit gate binding the
real bytes of a CRLF audit file. Point 4 (question for the Reviewer, no product change): the weakening guard and the
consent tools with allow / seal / ledger files saved with CRLF."""
from __future__ import annotations

import ast
import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

import consent_sig as sg
import test_b34_guard_levelup as lv
import weakening_guard as wg

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_FILES = ("src/test_b34_guard_levelup.py", "src/test_b34b.py", "src/test_weakening_guard_b30.py",
                 "src/test_weakening_guard_b33.py", "src/test_b34_attempt3.py", "src/test_consent_b33.py",
                 "src/test_verify_control_map.py")
PIN = ("core.autocrlf=false", "core.eol=lf")


def _crlf(p: Path, text: str) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
    return p


# ================================================================== point 3
def test_b34b_crlf_fixture_writes_are_exact_bytes():
    """Every Path.write_text of the fixture files passes newline= (no platform translation), raw bytes stay LF."""
    missing = []
    for rel in FIXTURE_FILES:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "write_text":
                if not any(k.arg == "newline" for k in n.keywords):
                    missing.append(f"{rel}:{n.lineno}")
    assert missing == [], missing


def test_b34b_crlf_fixture_write_reads_back_without_crlf(tmp_path):
    p = tmp_path / "fx.txt"
    text = "line one\nline two\n"
    p.write_text(text, encoding="utf-8", newline="")
    data = p.read_bytes()
    assert b"\r\n" not in data and data == text.encode("utf-8")
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_b34b_crlf_temp_repo_git_commands_pin_line_endings():
    """Every git argv of the fixture files that names a repo (-C) carries core.autocrlf=false and core.eol=lf."""
    unpinned = []
    for rel in FIXTURE_FILES:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if isinstance(n, ast.List) and n.elts and isinstance(n.elts[0], ast.Constant) and n.elts[0].value == "git":
                consts = [e.value for e in n.elts if isinstance(e, ast.Constant)]
                if "-C" in consts and not any(a in consts for a in ("ls-tree", "rev-parse")):
                    if not all(x in consts for x in PIN):
                        unpinned.append(f"{rel}:{n.lineno}")
    assert unpinned == [], unpinned


def test_b34b_crlf_pinned_temp_repo_keeps_the_written_bytes_in_the_blob(tmp_path):
    """With the pin, the blob = the bytes on disk even when the system config says autocrlf=true."""
    d = tmp_path / "r"
    d.mkdir()
    g = ["git", "-C", str(d), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.name=t",
         "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    env = lv._henv()
    subprocess.run(g + ["init", "-q"], check=True, capture_output=True, env=env)
    (d / "a.txt").write_text("x\ny\n", encoding="utf-8", newline="")
    _crlf(d / "b.txt", "x\ny\n")
    subprocess.run(g + ["add", "-A"], check=True, capture_output=True, env=env)
    subprocess.run(g + ["commit", "-q", "-m", "s"], check=True, capture_output=True, env=env)
    for name in ("a.txt", "b.txt"):
        blob = subprocess.run(g + ["rev-parse", f"HEAD:{name}"], check=True, capture_output=True,
                              env=env).stdout.decode("ascii").strip()
        b = (d / name).read_bytes()
        assert blob == hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest(), name


def test_b34b_crlf_audit_file_with_crlf_hash_is_go(tmp_path):
    """The gate binds the real bytes: a CRLF audit file hashed as CRLF is GO (also with a CRLF gate file);
    the LF hash of the same text does not match the CRLF file."""
    drop = tmp_path / "audits"
    audit = _crlf(drop / "B34_audit.md", lv.AUDIT)
    h = hashlib.sha256(audit.read_bytes()).hexdigest()
    assert b"\r\n" in audit.read_bytes() and h != hashlib.sha256(lv.AUDIT.encode("utf-8")).hexdigest()
    lines = [f"STAGE_SHA {lv.STAGE}", "VERDICT PASS_WITH_GAPS", f"AUDIT_SHA256 {h}"]
    for gate_text in ("".join(x + "\n" for x in lines), "".join(x + "\r\n" for x in lines)):
        g = tmp_path / "AUDIT_GATE_B34.txt"
        g.write_bytes(gate_text.encode("utf-8"))
        r = lv._run([sys.executable, "-I", str(lv.GATE_TOOL), "--gate", str(g), "--audit-dir", str(drop),
                     "--stage-sha", lv.STAGE, *lv.seal_args(tmp_path, h)])
        out = r.stdout.decode("ascii")
        assert r.returncode == 0 and "decision=GO" in out, (gate_text.encode("utf-8")[-4:], out)
    lines[2] = "AUDIT_SHA256 " + hashlib.sha256(lv.AUDIT.encode("utf-8")).hexdigest()
    g.write_bytes("".join(x + "\n" for x in lines).encode("utf-8"))
    r = lv._run([sys.executable, "-I", str(lv.GATE_TOOL), "--gate", str(g), "--audit-dir", str(drop),
                 "--stage-sha", lv.STAGE, *lv.seal_args(tmp_path, h)])
    assert r.returncode == 3 and b"reason=audit_file_not_found" in r.stdout


# ================================================================== point 4 (evidence, no product change)
def _repo_crlf(tmp_path, autocrlf: str, version_from: str):
    """base: test file (2 asserts) + public key; head: weakened test + allow / seal / ledger files, all saved with CRLF
    on disk. autocrlf=false: CRLF goes into the blobs; autocrlf=true: the Operator's Windows checkout (git stores LF).
    version_from: 'git' = the git blob id of the key's file (what consent_handler signs), 'disk' = sha1 of raw bytes."""
    d = tmp_path / "r"
    d.mkdir()
    g = ["git", "-C", str(d), "-c", f"core.autocrlf={autocrlf}", "-c", "core.eol=lf", "-c", "core.safecrlf=false",
         "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    env = lv._henv()
    env["GIT_COMMITTER_DATE"] = "2026-11-25T12:00:00+00:00"

    def git(*a):
        return subprocess.run(g + list(a), check=True, capture_output=True, env=env).stdout.decode("utf-8").strip()
    git("init", "-q")
    _crlf(d / "src" / "test_x.py", "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
    _crlf(d / ".github" / "consent_pub.txt", sg.render_pub(sg.public_key(lv.SECRET)))
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    _crlf(d / "src" / "test_x.py", "def test_a():\n    assert 1 == 1\n")
    allow = wg.parse_allow([lv.LINE])[0]
    rows = {}
    for k, v in allow.items():
        rel = sg.key_path(k)
        if version_from == "git":
            ver = git("hash-object", rel)[:32]
        else:
            b = (d / rel).read_bytes()
            ver = hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()[:32]
        rows[k] = ("B34", lv.ISSUED, ver, sg.sign_line(lv.SECRET, "B34", lv.ISSUED, k, v, ver))
    _crlf(d / ".github" / "consent_allow.txt", lv.LINE + "\n")
    _crlf(d / ".github" / "consent_sig.txt", sg.render_sigs(rows))
    _crlf(d / ".github" / "consent_used.txt", sg.render_ledger({v[3]: "B34" for v in allow.values()}))
    git("add", "-A")
    git("commit", "-q", "-m", "head")
    crlf_blob = b"\r\n" in subprocess.run(g + ["show", "HEAD:.github/consent_allow.txt"], check=True,
                                          capture_output=True, env=env).stdout
    return lv._guard_cli(d) + (crlf_blob,)


@pytest.mark.parametrize("autocrlf,crlf_in_blob", [("false", True), ("true", False)])
def test_b34b_crlf_p4_guard_accepts_crlf_allow_sig_ledger_files(tmp_path, autocrlf, crlf_in_blob):
    """Point 4: allow / seal / ledger files (and the test file) saved with CRLF; the seal over the git blob of the
    key's file -> the same GREEN as with LF, whether the blobs carry CRLF or git normalized them."""
    rc, out, crlf_blob = _repo_crlf(tmp_path, autocrlf, "git")
    assert crlf_blob is crlf_in_blob
    assert rc == 0 and "CONSENT_SIG delta_lines=1 usable=1 bad=0 key=base" in out, out


def test_b34b_crlf_p4_seal_over_raw_disk_bytes_of_a_normalized_checkout_is_red(tmp_path):
    """Point 4 boundary: the version must be the git blob (as consent_handler documents). A seal over the raw CRLF
    disk bytes of a checkout that git normalizes to LF names another version -> red, never a silent pass."""
    rc, out, _ = _repo_crlf(tmp_path, "true", "disk")
    assert rc == 1 and "consent_sig:" in out, out


def test_b34b_crlf_p4_consent_lines_accepts_crlf_new_seals_ledger(tmp_path):
    """Point 4: tools/consent_lines.py with the new allow line, the seal file and the ledger saved with CRLF -> GO."""
    db = lv._db(tmp_path, lv._entry(lv.KEY_A, "wf", lv.DAY, "b34_wf"))
    e16 = lv._e16(db, "b34_wf")
    repo, rev, vers = lv._pc_repo(tmp_path)
    ver = vers.get(sg.key_path(lv.KEY_A), "deleted")
    v = ("wf", lv.DAY, "b34_wf", e16)
    new = _crlf(tmp_path / "new.txt", f"{lv.KEY_A} | wf | {lv.DAY} | b34_wf | {e16}\n")
    seals = _crlf(tmp_path / "seals.txt", sg.render_sigs(
        {lv.KEY_A: ("B34", lv.ISSUED, ver, sg.sign_line(lv.SECRET, "B34", lv.ISSUED, lv.KEY_A, v, ver))}))
    led = _crlf(tmp_path / "used.txt", sg.render_ledger({"1" * 16: "B33"}))
    rc, j = lv._lines_cli(db, new, None, "--ledger", str(led), "--seals", str(seals))
    assert rc == 0 and j["decision"] == "GO" and j["added"] == 1, j
