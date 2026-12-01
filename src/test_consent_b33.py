"""B33 H2.6: строки согласия, добавленные в блоке, -- только с entry_sha16 записи [1] локального журнала согласий
(tools/consent_lines.py; его вызывает push_*_stage перед пушем). Только временные базы; время -- константы."""
import datetime as dt
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import consent as cs
# B33 attempt 4 (item 3): every child process of this test file gets a hermetic environment -- without the parent
# variables that change Python / pytest / git (selfrun / Operator profile: PYTHONHOME, PYTHONPATH, PYTEST_ADDOPTS,
# OKO_B33_*, OKO_NOTIFY_OFF, GIT_DIR ...), with UTF-8 stdio. tools/build_contour_guard.py: bare_child is red here.
_DIRTY_ENV = ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONSAFEPATH", "PYTHONWARNINGS",
              "PYTHONINSPECT", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST",
              "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG", "OKO_NOTIFY_OFF", "OKO_SIGMA_LIVE",
              "OKO_REQUEST_TS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
              "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS",
              "GIT_CONFIG_COUNT", "GIT_CEILING_DIRECTORIES")


def _henv(**extra) -> dict:
    import os as _os
    env = {k: v for k, v in _os.environ.items() if k.upper() not in _DIRTY_ENV
           and not k.upper().startswith(("OKO_B33_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    env.update(extra)
    return env


def _hrun(*a, **k):
    k.setdefault("env", _henv())
    return subprocess.run(*a, **k)


CLI = Path(__file__).resolve().parent.parent / "tools" / "consent_lines.py"
NOW = dt.datetime(2026, 11, 24, 18, 0, 0)
KEY = "guarded_change:pytest.ini::<module>@" + "a" * 32


def _entry(code: str, answer: int = 1) -> dict:
    return {"ts": "2026-11-24T18:00:00", "source": "chat", "question_id": f"sb-20261124-1800-b33-{code}".replace("_", "-"),
            "answer": answer, "question_text": f"B33 {code}", "question_code": code, "task": "B33", "origin": "retro_summary"}


SECRET = bytes(range(3, 35))


def _db(tmp_path, *entries) -> Path:
    db = tmp_path / "c.db"
    import consent_sig as sg
    pub = sg.public_key(SECRET)                # B34 attempt 3 (Q7): the key fingerprint confirmed live by the Operator
    conf = {"ts": "2026-11-24T17:00:00", "source": "telegram", "question_id": "consent_pub:" + sg.sha16(pub), "answer": 1,
            "question_sha16": sg.sha16(pub.hex().encode("ascii")), "question_code": "consent_key_fp", "task": "B33",
            "origin": "live"}
    cs.add_many(list(entries) + [conf], db, now=NOW)
    return db


def _snap(tmp_path) -> tuple:
    """B34 attempt 3 (fix 4): consent_lines takes the pinned key and the file versions from a snapshot (--rev)."""
    import consent_sig as sg
    import os
    repo = tmp_path / "snap"
    if not repo.is_dir():
        (repo / ".github").mkdir(parents=True)
        (repo / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(SECRET)), encoding="ascii", newline="")
        (repo / "pytest.ini").write_text("[pytest]\n", encoding="ascii", newline="")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON", "PYTEST_"))}
        g = ["git", "-C", str(repo), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(g[:3] + ["init", "-q"], check=True, env=env)
        subprocess.run(g + ["add", "-A"], check=True, env=env)
        subprocess.run(g + ["commit", "-qm", "s"], check=True, env=env)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON", "PYTEST_"))}
    out = subprocess.run(["git", "-C", str(repo), "ls-tree", "HEAD", "pytest.ini"], capture_output=True,
                         env=env).stdout.decode("ascii")
    rev = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                         env=env).stdout.decode("ascii").strip()
    return repo, rev, out.split()[2][:32]


def _e16(db: Path, code: str) -> str:
    return [r for r in cs.list_entries(db) if r["question_code"] == code][0]["entry_sha16"]


def _cli(db: Path, *a: str) -> tuple:
    repo, rev, _ = _snap(db.parent)
    extra = ["--block", "B33", "--repo", str(repo), "--rev", rev]          # B34 attempt 3: mandatory arguments
    for opt in ("--ledger", "--seals"):
        if opt not in a:
            (db.parent / ("empty" + opt[2:] + ".txt")).write_text("", encoding="ascii", newline="")
            extra += [opt, str(db.parent / ("empty" + opt[2:] + ".txt"))]
    r = _hrun([sys.executable, "-I", str(CLI), "--db", str(db), "--now", "2026-11-25T00:00:00", *extra, *a],   # B34: TTL clock fixed
              capture_output=True)
    return r.returncode, json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])


def test_b33_find_entries_by_entry_sha16(tmp_path):
    db = _db(tmp_path, _entry("b33_a"))
    s = _e16(db, "b33_a")
    got = cs.find_entries([s, "0" * 16], db)
    assert got[s]["question_code"] == "b33_a" and got["0" * 16] is None


def _bound_entry(code: str, reason: str = "r", day: str = "2026-11-24") -> dict:
    """B34 A2: the entry of exactly one allow line -- question_id = key, question_sha16 = sha16 of the line without its
    entry_sha16, the code of the line, an answer given live in Telegram."""
    import consent_sig as sg
    return {"ts": "2026-11-24T18:00:00", "source": "telegram", "question_id": KEY, "answer": 1,
            "question_sha16": sg.question_sha16(KEY, (reason, day, code, "")), "question_code": code, "task": "B33",
            "origin": "live"}


def test_b33_check_lines_added_line_found_go(tmp_path):
    import consent_sig as sg
    db = _db(tmp_path, _bound_entry("b33_ini"))
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-24 | b33_ini | {_e16(db, 'b33_ini')}\n", encoding="utf-8", newline="")
    secret = SECRET                                           # B34 attempt 2 (F6): GO needs the seal of the live handler
    pub, seals = tmp_path / "pub.txt", tmp_path / "seals.txt"
    pub.write_text(sg.render_pub(sg.public_key(secret)), encoding="utf-8", newline="")
    ver = _snap(tmp_path)[2]                                  # attempt 3: the seal names the version of pytest.ini
    v = ("r", "2026-11-24", "b33_ini", _e16(db, "b33_ini"))
    sig = sg.sign_line(secret, "B33", "2026-11-24T18:00:00Z", KEY, v, ver)
    seals.write_text(sg.render_sigs({KEY: ("B33", "2026-11-24T18:00:00Z", ver, sig)}), encoding="utf-8", newline="")
    rc, j = _cli(db, "--new", str(new), "--old", str(tmp_path / "absent.txt"), "--seals", str(seals), "--pub", str(pub))
    assert rc == 0 and j["decision"] == "GO" and j["added"] == 1 and j["bad"] == [] and j["chain_ok"] is True


def test_b33_liar_check_lines_unknown_sha16_is_stop(tmp_path):
    """Тест-лжец: строка, выписанная «тем же коммитом» с выдуманным entry_sha16, -> STOP (на ПК, до пуша)."""
    db = _db(tmp_path, _entry("b33_ini"))
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-24 | b33_ini | 0123456789abcdef\n", encoding="utf-8", newline="")
    rc, j = _cli(db, "--new", str(new))
    assert rc == 3 and j["decision"] == "STOP" and j["bad"][0]["why"] == "not_in_journal"


def test_b33_check_lines_answer_0_is_stop(tmp_path):
    db = _db(tmp_path, _entry("b33_no", answer=0))
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-24 | b33_no | {_e16(db, 'b33_no')}\n", encoding="utf-8", newline="")
    rc, j = _cli(db, "--new", str(new))
    assert rc == 3 and j["bad"][0]["why"] == "answer_0"


def test_b33_check_lines_old_lines_are_not_rechecked(tmp_path):
    db = _db(tmp_path, _entry("b33_ini"))
    line = f"{KEY} | r | 2026-11-24 | b33_old | fedcba9876543210\n"
    old, new = tmp_path / "old.txt", tmp_path / "new.txt"
    old.write_text(line, encoding="utf-8", newline="")
    new.write_text(line, encoding="utf-8", newline="")
    rc, j = _cli(db, "--new", str(new), "--old", str(old))
    assert rc == 0 and j["added"] == 0


def test_b33_check_lines_broken_chain_is_stop(tmp_path):
    db = _db(tmp_path, _entry("b33_ini"), _entry("b33_two"))
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-24 | b33_ini | {_e16(db, 'b33_ini')}\n", encoding="utf-8", newline="")
    con = sqlite3.connect(str(db))
    con.execute("UPDATE consent SET answer = 0 WHERE question_code = 'b33_two'")
    con.commit()
    con.close()
    rc, j = _cli(db, "--new", str(new))
    assert rc == 3 and j["chain_ok"] is False


def test_b33_check_lines_bad_format_is_error(tmp_path):
    db = _db(tmp_path, _entry("b33_ini"))
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-24 | b33_ini\n", encoding="utf-8", newline="")
    rc, j = _cli(db, "--new", str(new))
    assert rc == 2 and "error" in j
