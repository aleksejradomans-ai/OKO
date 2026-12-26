"""B46, the last small works: B44b-4 (six mutants of B44 that no test caught), B44b-2 (spellings the two tripwires did not
see), B45d-4 (readers of `.env` in the whole tree, the temp folder of a run). Only the tests are new for B44b-4: the code
was right, nothing held it."""
from __future__ import annotations

import ast
import datetime as dt
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import consent as cs
import consent_sig as sg
import env_isolation as iso
import kpp
from test_b35_kpp import b35_no_machine_zone, env  # noqa: F401
from test_b44_silence_s1a import silent_places
from test_b44_tv_tripwire_s71 import tv_http_calls
from test_b45d_iso_remainder import KNOWN, _names_env

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
TOOLS = SRC.parent / "tools"
UTC = dt.timezone.utc


def _row(**kw) -> dict:
    return {"ts": "2026-12-21T10:00:00Z", "source": "telegram", "question_id": "q", "answer": 1, "question_text": "go",
            "question_code": "block_go", "task": "B46", **kw}


# ------------------------------------------------------------------ B44b-4
@pytest.mark.parametrize("ts,rc,n", [("2026-12-21T10:00:00", 2, 0), ("2026-12-21T10:00:00+02:00", 0, 2)])
def test_b46_t2_add_file_refuses_a_row_without_a_zone_and_writes_none(tmp_path, ts, rc, n):
    f, db = tmp_path / "rows.json", tmp_path / "c.db"
    f.write_text(json.dumps([_row(), _row(ts=ts, question_id="q2")]), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(TOOLS / "consent.py"), "--db", str(db), "add-file", str(f)],
                       capture_output=True, timeout=120)
    assert (r.returncode, len(cs.list_entries(db))) == (rc, n), r.stdout + r.stderr
    assert ("пояса" in r.stdout.decode("utf-8")) is (rc == 2) and b"usage" not in r.stderr


def test_b46_k3_every_file_of_the_run_copy_is_read_only_service_files_too(env, tmp_path):
    d = env.root / "b35"
    for name in ("PROGRESS_b35.md", "run_b35_report.txt", "kpp_run_20261221_100000.log", "REQUEST_B35_RUN.json", "config.json"):
        (d / name).write_text("{}", encoding="utf-8")
    run, data = kpp.make_run_copy(d, kpp.package_files(env.root, "b35"), tmp_path / "runs", None)
    names = {Path(r).name for r in data}
    assert {"PROGRESS_b35.md", "run_b35_report.txt", "config.json"} <= names
    loose = [p.relative_to(run).as_posix() for p in run.rglob("*") if p.is_file() and p.stat().st_mode & stat.S_IWUSR]
    kpp._rmtree_force(run)
    assert loose == []


def test_b46_c7_a_stored_time_in_another_zone_is_refused_even_with_a_right_chain(tmp_path):
    db = tmp_path / "c.db"
    cs.add(_row(), db, now=dt.datetime(2026, 12, 21, 10, tzinfo=UTC))
    row = {**cs.list_entries(db)[0], "ts": "2026-12-21T12:00:00+02:00"}              # the same instant, another form
    v = {k: x for k, x in row.items() if k not in ("seq", "recorded_at", "prev_sha16", "entry_sha16", "entry_id")}
    row["entry_id"] = cs.entry_id({**v, "ts_exact": bool(v["ts_exact"])})
    row["entry_sha16"] = cs._link(row, cs.GENESIS)                                   # a forger who recomputes the chain
    con = sqlite3.connect(db)
    con.execute("UPDATE consent SET ts = ?, entry_id = ?, entry_sha16 = ?", (row["ts"], row["entry_id"], row["entry_sha16"]))
    con.commit()
    con.close()
    assert cs.verify(db)["reason"] == "invalid_row"


@pytest.fixture
def cl(monkeypatch):
    monkeypatch.syspath_prepend(str(TOOLS))
    monkeypatch.syspath_prepend(str(SRC))
    import consent_lines
    return consent_lines


def test_b46_t4_the_clock_of_consent_lines_carries_utc(cl, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cl, "check", lambda *a: seen.append(a[4]) or (0, {}))
    argv = [x for o in ("new", "old", "db", "block", "ledger", "seals", "rev") for x in ("--" + o, "x")]
    assert cl.main(argv) == 0
    assert seen[0].utcoffset() == dt.timedelta(0)


@pytest.mark.parametrize("now,want", [("2026-12-26T02:00:00+09:00", ""), ("2026-12-25T17:00:00", ""),
                                      ("2026-12-25T11:00:00-08:00", "entry_expired")])
def test_b46_t4_the_age_is_counted_between_instants_not_between_digits(cl, now, want):
    key, v = "guarded_change:src/x.py::<module>@0123456789ab", ("reason", "2026-12-18", "guarded_change", "")
    r = {"answer": 1, "question_id": key, "question_sha16": sg.question_sha16(key, v), "question_code": v[2],
         "source": cl.LIVE_SOURCE, "origin": cl.LIVE_ORIGIN, "task": "B46", "ts": "2026-12-18T18:00:00+00:00"}
    assert cl.entry_problem(key, v, r, "B46", dt.datetime.fromisoformat(now)) == want


def _capture_now(monkeypatch) -> list:
    seen, real = [], cs.add
    monkeypatch.setattr(cs, "add", lambda e, db=None, now=None: seen.append(now) or real(e, db, now))
    return seen


def test_b46_d1_the_daily_report_records_in_utc(tmp_path, monkeypatch):
    import daily_report as dr
    seen = _capture_now(monkeypatch)
    rep = dr.Report("text", "ok", [], dt.datetime(2026, 12, 21, 10, tzinfo=UTC), "ok")
    assert dr.journal("таймер", rep, initiated_by="timer", consent_db=tmp_path / "c.db") is not None
    assert seen[0].utcoffset() == dt.timedelta(0)


def test_b46_d2_the_kpp_journal_records_in_utc(env, monkeypatch):
    seen = _capture_now(monkeypatch)
    env.k.journal("refuse", "busy", block="b35", action="RUN", pkg="0" * 16, ref16="0" * 16, tg_time=None, answer=0)
    assert seen[0].utcoffset() == dt.timedelta(0)


# ------------------------------------------------------------------ B44b-2
@pytest.mark.parametrize("code", [
    "with __import__('contextlib').suppress(Exception):\n    x()\n",
    "import importlib\nwith importlib.import_module('contextlib').suppress(Exception):\n    x()\n",
    "from importlib import import_module\nc = import_module('contextlib')\nwith c.suppress(BaseException):\n    x()\n",
    "c = __import__('contextlib')\ns = c.suppress\nwith s(Exception):\n    x()\n"])
def test_b46_s1_a_module_loaded_in_place_is_the_same_silence(code):
    assert len(silent_places(ast.parse(code))) == 1


@pytest.mark.parametrize("code", ["with __import__('contextlib').suppress(OSError):\n    x()\n",
                                  "with __import__('mylib').suppress(Exception):\n    x()\n"])
def test_b46_s1_twin_narrow_or_another_module(code):
    assert silent_places(ast.parse(code)) == []


@pytest.mark.parametrize("code", [
    "import aiohttp\nU='https://x:1926/6/k'\nasync def f():\n    async with aiohttp.ClientSession() as s:\n        await s.post(U)\n",
    "from aiohttp import ClientSession as S\nU='https://x:1926/6/k'\nS()\n",
    "import socket\ns = socket.create_connection(('x', 1926))\n",
    "import socket as k\nk.socket().connect(('x', 1926))\n",
    "from socket import socket\nimport tv_control\nsocket()\n"])
def test_b46_s2_aiohttp_and_a_raw_socket_are_senders(code):
    assert tv_http_calls(ast.parse(code)) != []


@pytest.mark.parametrize("code", ["import socket\nsocket.gethostname()\nP = 1926\n", "import socket\nsocket.socket()\n"])
def test_b46_s2_twin_a_helper_or_no_tv(code):
    assert tv_http_calls(ast.parse(code)) == []


# ------------------------------------------------------------------ B45d-4
def project_code(root: Path) -> list:
    """The code of the whole published tree at any depth, tests excluded."""
    files = sorted(root.glob("*.py")) + [p for d in ("src", "tools", "oko_rag", "scripts") for p in sorted((root / d).rglob("*.py"))]
    return [p for p in files if not p.name.startswith("test_")]


def test_b46_r1_the_list_of_env_readers_is_closed_for_the_whole_tree():
    """r3 of B45d looks at the top level of src/ and tools/ only."""
    seen = {p.relative_to(ROOT).as_posix() for p in project_code(ROOT) if _names_env(p.read_text(encoding="utf-8-sig"))}
    assert seen == KNOWN


@pytest.mark.parametrize("place", ["new.py", "src/oko/deep/new.py", "oko_rag/new.py", "scripts/new.py", "tools/sub/new.py"])
def test_b46_r1_a_reader_anywhere_in_the_tree_is_found(tmp_path, place):
    p = tmp_path / place
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("P = ROOT / '.env'\n", encoding="utf-8")
    assert [x for x in project_code(tmp_path) if _names_env(x.read_text(encoding="utf-8"))] == [p]


def test_b46_r2_only_old_folders_of_test_runs_are_removed(tmp_path):
    tmp_path = tmp_path / "temp"                          # the suite keeps a folder of its own in tmp_path
    tmp_path.mkdir()
    now, old = 1_800_000_000, 1_800_000_000 - iso.STALE_S - 60
    keep = tmp_path / "keep"
    for d, t in (("oko_pytest_old", old), ("oko_pytest_young", now - 60), ("other_old", old), ("keep", old)):
        (tmp_path / d).mkdir()
        (tmp_path / d / "f").write_text("x", encoding="utf-8")
        os.utime(tmp_path / d, (t, t))
    (tmp_path / "oko_pytest_file").write_text("x", encoding="utf-8")
    os.utime(tmp_path / "oko_pytest_file", (old, old))
    assert iso.drop_stale(str(tmp_path), now) == ["oko_pytest_old"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["keep", "oko_pytest_file", "oko_pytest_young", "other_old"]
    try:
        (tmp_path / "oko_pytest_link").symlink_to(keep, target_is_directory=True)
    except OSError:
        return
    iso.drop_stale(str(tmp_path), now + 10 * iso.STALE_S)
    assert (keep / "f").is_file()


def test_b46_r2_the_start_of_a_run_removes_them(tmp_path):
    tmp_path = tmp_path / "temp"                          # the suite keeps a folder of its own in tmp_path
    tmp_path.mkdir()
    d = tmp_path / "oko_pytest_old"
    d.mkdir()
    os.utime(d, (1, 1))
    r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import env_isolation as i; i.apply()",
                        str(SRC)], capture_output=True, timeout=120,
                       env={**os.environ, "TMP": str(tmp_path), "TEMP": str(tmp_path), "TMPDIR": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    left = [p.name for p in tmp_path.iterdir()]
    assert len(left) == 1 and left[0].startswith("oko_pytest_") and left != ["oko_pytest_old"]


# ------------------------------------------------------------------ w: output of a program in a foreign code page
_FOREIGN = b'"PC\\\x80\xab\xa5\x81\x98\xff","S-1-5-21-1-2-3-1001"\r\n'         # not UTF-8, not cp1251, not cp1252


def _foreign_output(argv, **kw):
    kw.pop("creationflags", None)
    return subprocess.run([sys.executable, "-c", f"import sys; sys.stdout.buffer.write({_FOREIGN!r})"], **kw)


def test_b46_w1_an_account_name_in_a_foreign_code_page_does_not_stop_the_step():
    assert kpp._current_sid(_foreign_output, lambda name: name) == "S-1-5-21-1-2-3-1001"


def test_b46_w1_twin_output_without_a_sid_is_still_refused():
    def no_sid(argv, **kw):
        kw.pop("creationflags", None)
        return subprocess.run([sys.executable, "-c", "print('nobody')"], **kw)
    assert kpp._current_sid(no_sid, lambda name: name) is None


def _strict_text_captures(code: str) -> int:
    """Captured text output of a program, decoded strictly: one foreign byte loses the whole output on Windows."""
    n = 0
    for c in ast.walk(ast.parse(code)):
        if isinstance(c, ast.Call) and ast.unparse(c.func).split(".")[-1] in ("run", "Popen", "check_output"):
            k = {x.arg for x in c.keywords}
            captured = k & {"capture_output", "stdout"} or ast.unparse(c.func).endswith("check_output")
            n += bool(captured and k & {"text", "universal_newlines", "encoding"} and "errors" not in k)
    return n


# declared remainder: hand-run probes and the self check, none of them is on the path of a step
STRICT_KNOWN = {"src/office_pdf_probe.py": 1, "src/robo_probe.py": 1, "tools/oko_selfcheck.py": 2}


def test_b46_w2_no_new_strict_capture_in_src_and_tools():
    got = {}
    for d in ("src", "tools"):
        for p in sorted((SRC.parent / d).glob("*.py")):
            if not p.name.startswith("test_"):
                n = _strict_text_captures(p.read_text(encoding="utf-8-sig"))
                if n:
                    got[f"{d}/{p.name}"] = n
    assert got == STRICT_KNOWN


@pytest.mark.parametrize("code, n", [
    ("subprocess.run(a, capture_output=True, text=True)", 1),
    ("run(a, stdout=PIPE, encoding='utf-8')", 1),
    ("subprocess.check_output(a, universal_newlines=True)", 1),
    ("subprocess.run(a, capture_output=True, text=True, errors='replace')", 0),
    ("subprocess.run(a, capture_output=True)", 0)])
def test_b46_w2_the_search_sees_each_form(code, n):
    assert _strict_text_captures(code) == n
