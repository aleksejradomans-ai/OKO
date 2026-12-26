"""B46, the small works: ISO-2 remainder (B45d-1), the test flag (B45d-2), one list of secrets (B45d-3), the outbox
(S0b-1, OB-2). Each liar is the way around that the audits of B45c / B45d or the recon of B46 used."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import env_isolation as iso
import kpp
import notify_outbox as nb
import sandbox_environment as sb
import secret_names

SRC = Path(__file__).resolve().parent


# ------------------------------------------------------------------ i: a settings file by its identity, not its name
@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "repo"
    r.mkdir()
    (r / ".env").write_text("TELEGRAM_TOKEN=live\n", encoding="utf-8")
    monkeypatch.setattr(iso, "ROOT", r.resolve())
    return r


def _link(make):
    try:
        make()
    except OSError:
        pytest.skip("links need a right on this machine")


@pytest.mark.parametrize("name", [".env.old_20261224", ".env.local", ".ENV", "live.env", ".Env.Old"])
def test_b46_i1_copies_of_the_live_file_in_the_root_are_closed(root, name):
    p = root / name
    if not p.exists():                                    # writing under this name is refused too, so: write, then rename
        (root / "draft.txt").write_text("copy", encoding="utf-8")
        (root / "draft.txt").rename(p)
    with pytest.raises(FileNotFoundError):
        p.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", [".env.example", ".env.sample", "environment.txt", "x.envelope", ".envrc"])
def test_b46_i1_twin_templates_and_other_files_are_read(root, name):
    (root / name).write_text("ok", encoding="utf-8")
    assert (root / name).read_text(encoding="utf-8") == "ok"


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "folder", "env name"])
def test_b46_i2_a_link_with_an_innocent_name_is_the_same_file(root, tmp_path, kind):
    p = tmp_path / ("mine.env" if kind == "env name" else "notes.txt")
    if kind == "symlink":
        _link(lambda: p.symlink_to(root / ".env"))
    elif kind in ("hardlink", "env name"):
        _link(lambda: os.link(root / ".env", p))
    else:
        _link(lambda: (tmp_path / "d").symlink_to(root, target_is_directory=True))
        p = tmp_path / "d" / ".env"
    with pytest.raises(FileNotFoundError):
        p.read_text(encoding="utf-8")


def test_b46_i3_a_copy_made_later_is_seen(root, tmp_path):
    assert iso._live_ids()
    b = root / "tmp.txt"
    b.write_text("live copy", encoding="utf-8")
    os.utime(root, ns=(1, 1))
    iso._live_ids()
    b.rename(root / ".env.old_9")
    p = tmp_path / "again.txt"
    _link(lambda: os.link(root / ".env.old_9", p))
    with pytest.raises(FileNotFoundError):
        p.read_text(encoding="utf-8")


def test_b46_i4_files_of_tests_in_temp_stay_open(root, tmp_path):
    p = tmp_path / ".env.test"
    p.write_text("A=1", encoding="utf-8")
    assert p.read_text(encoding="utf-8") == "A=1"


# ------------------------------------------------------------------ f: the flag of the tests in a service
def _config(tmp_path, state) -> subprocess.CompletedProcess:
    env = {**os.environ, "OKO_TEST_ISOLATION": "1", "OKO_SIGMA_STATE_PATH": str(state), "AI_BASE_DIR": str(tmp_path)}
    return subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import config; print('up')",
                           str(SRC)], cwd=tmp_path, env=env, capture_output=True, timeout=120)


@pytest.mark.parametrize("case", ["absent", "elsewhere", "word", "other prefix"])
def test_b46_f1_a_path_with_the_word_does_not_start_the_service(tmp_path, case):
    if case == "absent":
        state = Path(tempfile.gettempdir()) / "oko_pytest_no_such_run" / "sigma" / "s.json"
    elif case == "elsewhere":                             # exists, but not directly in the temp folder of the system
        state = tmp_path / "oko_pytest_x" / "sigma" / "s.json"
        state.parent.mkdir(parents=True)
    elif case == "word":
        state = tmp_path / "sigma" / "oko_pytest_s.json"
    else:
        state = Path(tempfile.mkdtemp(prefix="oko_other_")) / "sigma" / "s.json"
    r = _config(tmp_path, state)
    if case == "other prefix":
        state.parent.parent.rmdir()
    assert r.returncode == 1 and b"OKO_TEST_ISOLATION" in r.stderr and b"up" not in r.stdout


def test_b46_f1_twin_a_child_of_this_run_starts(tmp_path):
    assert _config(tmp_path, os.environ["OKO_SIGMA_STATE_PATH"]).returncode == 0


# ------------------------------------------------------------------ s: one list, three places
NAMES = ["PIP_TOKEN", "PIP_SECRET", "PIP_PASSPHRASE", "PIP_KEYRING", "PIP_CREDENTIAL", "PIP_AUTH", "PIP_COOKIE", "PIP_PAT"]


@pytest.mark.parametrize("name", NAMES + [n.lower() for n in NAMES])
def test_b46_s1_every_word_is_known_to_all_three(name):
    assert iso.allowed(name) is False
    assert name not in sb.safe_subprocess_env({name: "v"}) and name not in kpp.launch_env({name: "v"})


def test_b46_s2_every_word_of_the_list_has_a_case():
    assert all(any(w in n for n in NAMES) for w in secret_names.WORDS) and len(NAMES) == len(secret_names.WORDS) + 1


def test_b46_s3_what_the_runner_and_the_system_need_stays():
    need = ["PATH", "SYSTEMROOT", "TEMP", "GITHUB_PATH", "GITHUB_ENV", "GITHUB_WORKSPACE", "GITHUB_ACTION_PATH", "RUNNER_TEMP",
            "RUNNER_TOOL_CACHE", "PYTHONPATH", "PYTEST_CURRENT_TEST", "PYTEST_XDIST_WORKER", "PROGRAMFILES", "USERPROFILE"]
    assert [n for n in need if not iso.allowed(n)] == []
    assert set(sb.safe_subprocess_env({n: "v" for n in need})) == set(need) <= set(kpp.launch_env({n: "v" for n in need}))
    assert sb.safe_subprocess_env({"GIT_CONFIG_KEY_0": "v"})                        # git stops without it


# ------------------------------------------------------------------ o: the outbox
def _put(box: Path, name: str, text: str, t: int = 1_800_000_000) -> None:
    box.mkdir(exist_ok=True)
    (box / name).write_text(json.dumps({"status": "GREEN", "text": text}), encoding="utf-8")
    os.utime(box / name, (t, t))


def _tick(box: Path) -> tuple:
    log = []
    return nb.process(box, lambda s, t: log.append(t) or True, nb.RateLimit()), log


@pytest.mark.parametrize("text,code", [
    ("see evil.example now", "link"), ("open t.me/x", "link"), ("run fix.py", "link"), ("зайди на сайт.рф", "link"),
    ("go to 203.0.113.5", "link"), ("evil\uff0eexample", "link"), ("КПП · квитанция · B46 GREEN", "receipt_words"),
    ("квитанция B46 GREEN", "receipt_words"), ("KPP: ok", "receipt_words"), ("SIGNAL: 1 - GREEN", "receipt_words"), ("ＫＰＰ ok", "receipt_words"),
    ("a\u202eb", "hidden_chars"), ("a\u200bb", "hidden_chars"), ("a\x85b", "hidden_chars"), ("a\u2028b", "hidden_chars"),
    ("К\u200bПП", "hidden_chars"), ("a\ud800b", "hidden_chars")])
def test_b46_o1_a_message_that_pretends_is_refused(tmp_path, text, code):
    _put(tmp_path / "box", "a.json", text)
    assert _tick(tmp_path / "box") == ([("a.json", "rejected:" + code)], [])


@pytest.mark.parametrize("text", ["B46 selfrun: подтверди UAC на ПК", "версия 1.2, шаг 3.", "строка один.\nСтрока два", "и т.д. и т.п."])
def test_b46_o1_twin_ordinary_text_goes_with_the_label(tmp_path, text):
    _put(tmp_path / "box", "a.json", text)
    assert _tick(tmp_path / "box") == ([("a.json", "sent")], [nb.LABEL + text])
    assert "не проверен" in nb.LABEL


def test_b46_o2_rubbish_does_not_hold_the_real_message(tmp_path):
    box = tmp_path / "box"
    for i in range(9):
        _put(box, f"a{i}.json", "www.evil.example")
    _put(box, "z.json", "настоящее")
    res, log = _tick(box)
    assert log == [nb.LABEL + "настоящее"] and len(res) == 10


def test_b46_o3_one_tick_moves_a_bounded_number_of_refused_files(tmp_path, monkeypatch):
    monkeypatch.setattr(nb, "REJECT_PER_TICK", 4)
    for i in range(9):
        _put(tmp_path / "box", f"a{i}.json", "www.evil.example")
    assert len(_tick(tmp_path / "box")[0]) == 4


def test_b46_o4_the_oldest_file_first_whatever_its_name(tmp_path):
    box = tmp_path / "box"
    for i, n in enumerate(("z.json", "m.json", "b.json", "a.json")):
        _put(box, n, "x", 1_800_000_000 + i)
    assert [n for n, _r in _tick(box)[0]] == ["z.json", "m.json", "b.json"]
