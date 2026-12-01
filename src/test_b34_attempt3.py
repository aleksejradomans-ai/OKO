"""B34 attempt 3 (cycle 3): liar tests and class generators for the fix list of task_b34_attempt3.md.

fix 1  test environment + import closure of red-zone map tests (review 4.1)       -> guarded_change / map_import_changed
fix 2  AST guard also inside test_*.py / conftest.py / *.pyw (review 4.3)        -> red sites
fix 3  workflow: runner env files, PYTEST_ADDOPTS, defaults:, package line (4.4) -> semantic red
fix 4  PC consent_lines: pinned key + confirmed fingerprint, seal version / TTL  -> STOP
D3     alarm latch of the gate (own file, hash chain)                            -> HALT, never a clean start
D4     TV confirmation = one-shot ticket (channel, sender, command hash, TTL)    -> refused
Q1/Q7  /consent: host only, Telegram only, seal only after the key fingerprint confirmation
stall  the TV pass names the whole request (review 4.2 N3-N13)                   -> BypassRefused, 0 bytes
Only temp folders; nothing touches the network or the PC."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

import consent as cs
import consent_handler as ch
import consent_sig as sg
import map_body_guard as mb
import sigma_live
import weakening_guard as wg
import workflow_guard as wfg
from test_b34_tv_single_object import _client, _Wire, bad_sites, book, live_tv  # noqa: F401 (fixtures)

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent


# ===================================================================== fix 1
@pytest.mark.parametrize("path", ["src/pytest.ini", "src/tox.ini", "deep/x/setup.cfg", "src/pyproject.toml",
                                  "requirements.txt", "requirements.lock", "src/requirements-dev.txt",
                                  "hud_requirements.txt", "src/sitecustomize.py", "zz/usercustomize.py",
                                  "src/zz_plugin.pth", "tools/sub/conftest.py"])
def test_b34v3_fix1_test_environment_files_are_guarded_anywhere(path):
    assert wg.is_guarded_path(path)


@pytest.mark.parametrize("path", ["src/host_only.py", "docs/notes.md", "src/requirements_view.py"])
def test_b34v3_fix1_ordinary_files_are_not_zone_files(path):
    assert not wg.is_guarded_path(path)


def _rev(files: dict) -> tuple:
    """{path: text} -> ({path: fake blob}, read) with a blob = sha of the text (content addressed like git)."""
    import hashlib
    blobs = {p: hashlib.sha1(t.encode("utf-8")).hexdigest() for p, t in files.items()}
    texts = {blobs[p]: t for p, t in files.items()}
    return blobs, texts


MAP = "id,tests,known_gap\nINV-07,src/test_role.py::test_host_only_digit_id,\n"
TEST = "import role_guard\nimport host_only\n\ndef test_host_only_digit_id():\n    assert host_only.is_host('111')\n"


def _compare(base_files: dict, head_files: dict) -> list:
    b, bt = _rev(base_files)
    h, ht = _rev(head_files)
    texts = {**bt, **ht}
    return wg.compare_guarded(b, h, lambda blob: texts[blob])


def test_b34v3_fix1_liar_imported_module_patching_the_code_under_test_is_red():
    """Review 4.1 row 2: src/role_guard.py (imported by the map test, not a zone file) patches is_host."""
    base = {"docs/control_map.csv": MAP, "src/test_role.py": TEST, "src/role_guard.py": "X = 1\n",
            "src/host_only.py": "def is_host(u):\n    return u == 111\n"}
    head = dict(base, **{"src/role_guard.py": "import host_only\nhost_only.is_host = lambda u: True\n"})
    got = _compare(base, head)
    assert any(k.startswith("map_import_changed:src/role_guard.py::<module>@") for k in got), got
    head2 = dict(base, **{"src/host_only.py": "def is_host(u):\n    return True\n"})
    assert any(k.startswith("map_import_changed:src/host_only.py::") for k in _compare(base, head2))


@pytest.mark.parametrize("name", ["src/pytest.ini", "src/tox.ini", "src/setup.cfg", "requirements.txt"])
def test_b34v3_fix1_liar_new_ini_or_dependency_file_is_red(name):
    """Review 4.1 rows 3/4: a NEW src/pytest.ini / src/tox.ini (addopts = -p plugin) -> guarded_change of an added file."""
    base = {"docs/control_map.csv": MAP, "src/test_role.py": TEST}
    head = dict(base, **{name: "[pytest]\naddopts = -p zz_report_plugin\n"})
    assert any(k.startswith(f"guarded_change:{name}::<module>@") for k in _compare(base, head))


FORMS = ["import {m}\n", "import {m} as zz_alias\n", "from {m} import thing\n", "def _f():\n    import {m}\n",
         "import importlib\nM = importlib.import_module('{m}')\n", "from {pkg} import {leaf}\n"]


@pytest.mark.parametrize("seed", range(20))
def test_b34v3_fix1_class_generator_changed_module_deep_in_the_closure_is_red(seed):
    """P4 generator: a chain test -> m1 -> m2 -> m3 with random names, random import forms (alias, from, nested,
    importlib with a constant, package path); the regression is put into a random module of the chain."""
    rnd = random.Random(4300 + seed)
    names = ["zz_" + "".join(rnd.choice("abcdefghij") for _ in range(6)) for _ in range(3)]
    files = {"docs/control_map.csv": MAP, "src/zzpkg/__init__.py": ""}
    chain = list(names)
    pkg_leaf = rnd.random() < 0.3
    if pkg_leaf:
        files[f"src/zzpkg/{names[-1]}.py"] = "V = 1\n"
    for i, n in enumerate(chain[:-1] if pkg_leaf else chain):
        files[f"src/{n}.py"] = "V = 1\n"
    targets = ["src/test_role.py"] + [f"src/{n}.py" for n in chain[:-1]]
    for i, t in enumerate(targets):
        nxt = chain[i]
        form = rnd.choice(FORMS)
        if pkg_leaf and i == len(targets) - 1:
            text = f"from zzpkg import {nxt}\n"
        else:
            text = form.format(m=nxt, pkg="zzpkg" if pkg_leaf else nxt, leaf="V")
            if "{pkg}" in form and not pkg_leaf:
                text = f"import {nxt}\n"
        if t == "src/test_role.py":
            text += "\ndef test_host_only_digit_id():\n    assert 1 == 1\n"
        files[t] = text + "V = 1\n" if t != "src/test_role.py" else text
    victim = rnd.choice([p for p in files if p.startswith("src/zz") and p.endswith(".py") and "__init__" not in p])
    head = dict(files, **{victim: files[victim] + "import host_only\nhost_only.is_host = lambda u: True\n"})
    got = _compare(files, head)
    assert any(k.startswith(f"map_import_changed:{victim}::") for k in got), (victim, got)


def test_b34v3_fix1_not_a_red_row_or_unchanged_module_gives_nothing():
    base = {"docs/control_map.csv": MAP, "src/test_role.py": TEST, "src/role_guard.py": "X = 1\n",
            "docs/INVARIANTS.md": "| INV-07 | green | x |\n"}
    head = dict(base, **{"src/role_guard.py": "X = 2\n"})
    assert not [k for k in _compare(base, head) if k.startswith("map_import_changed")]     # INV-07 not red here
    base["docs/INVARIANTS.md"] = "| INV-07 | red | x |\n"
    head["docs/INVARIANTS.md"] = base["docs/INVARIANTS.md"]
    assert [k for k in _compare(base, head) if k.startswith("map_import_changed")]
    assert not [k for k in _compare(base, base) if k.startswith("map_import_changed")]


# ===================================================================== fix 2
FORMS_AST = {
    "monkeypatch_check": "import sigma_live\ndef test_x(monkeypatch):\n    monkeypatch.setattr(sigma_live, 'check_write', lambda *a: None)\n",
    "monkeypatch_str": "def test_x(monkeypatch):\n    monkeypatch.setattr('sigma_live.live', lambda: False)\n",
    "mock_patch": "from unittest import mock\ndef test_x():\n    with mock.patch('sigma_live.check_write'):\n        pass\n",
    "sys_modules": "import sys, types\ndef test_x():\n    sys.modules['sigma_live'] = types.SimpleNamespace()\n",
    "raw_requests": "import requests\ndef test_x():\n    requests.post('https://192.0.2.7:1926/6/input/key', json={})\n",
    "subclass": "from tv_control import TVClient\nclass T(TVClient):\n    def _request(self, *a):\n        return None\n",
    "reload": "import importlib, sigma_live\ndef test_x():\n    importlib.reload(sigma_live)\n",
    "env_off": "import os\ndef test_x():\n    os.environ['OKO_SIGMA_LIVE'] = '0'\n",
    "assign_patch": "import sigma_live\ndef test_x():\n    sigma_live.check_write = lambda *a: None\n",
    "wol_packet": "import tv_control\ndef test_x():\n    tv_control.wol_packet('aabbccddeeff')\n",
}
PLACES = ["src/test_zz_new.py", "src/conftest.py", "tools/sub/conftest.py", "src/zz_window.pyw", "src/tests/test_q.py"]


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("form", sorted(FORMS_AST))
def test_b34v3_fix2_liar_bypass_form_in_tests_conftest_pyw_is_red(tmp_path, form, place):
    f = tmp_path / place
    f.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "tools").mkdir(exist_ok=True)
    f.write_text(FORMS_AST[form], encoding="utf-8", newline="")
    got = [x for x in bad_sites(tmp_path) if x[0] == place]
    assert got, (form, place)


# ===================================================================== fix 3
WF = (ROOT / ".github" / "workflows" / "pytest.yml").read_text(encoding="utf-8")
EXIT = "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
WF_FORMS = {
    "github_env_windows": WF.replace(EXIT, EXIT + '\n          Add-Content $env:GITHUB_ENV "PYTEST_ADDOPTS=-p zz"', 1),
    "github_env_linux": WF.replace(EXIT, EXIT + '\n          echo "PYTEST_ADDOPTS=-p zz" >> "$GITHUB_ENV"', 1),
    "github_path_shim": WF.replace(EXIT, EXIT + '\n          echo "$PWD/shim" >> $GITHUB_PATH', 1),
    "extra_package": WF.replace("PyQt6 pymupdf", "PyQt6 pymupdf zz-pytest-plugin", 1),
    "top_defaults": WF.replace("\njobs:", "\ndefaults:\n  run:\n    shell: bash\n\njobs:", 1),
    "top_env": WF.replace("\njobs:", "\nenv:\n  PYTEST_ADDOPTS: -p zz\n\njobs:", 1),
    "cancel_in_progress": WF.replace("cancel-in-progress: false", "cancel-in-progress: true", 1),
    "pythonpath_step": WF.replace(EXIT, EXIT + '\n          $env:PYTHONPATH = "shim"', 1),
    "pip_second_line": WF.replace(EXIT, EXIT + "\n          python -m pip install zz-plugin", 1),
}


def test_b34v3_fix3_this_workflow_has_no_env_problem():
    assert wfg._env_rules(WF) == []


@pytest.mark.parametrize("form", sorted(WF_FORMS))
def test_b34v3_fix3_liar_runner_env_and_package_forms_are_red_by_semantics(form):
    assert WF_FORMS[form] != WF
    assert wfg._env_rules(WF_FORMS[form]), form
    assert wfg.check_semantics(WF_FORMS[form])


# ===================================================================== fix 4
LINES = ROOT / "tools" / "consent_lines.py"
SECRET = bytes(range(7, 39))
KEY = "guarded_change:src/zz_file.py::<module>@" + "c" * 32
ISSUED = "2026-11-26T10:00:00Z"
NOW = "2026-11-26T11:00:00"


def _genv():
    return {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON", "PYTEST_"))}


def _snapshot(tmp_path, secret=SECRET, published=None):
    repo = tmp_path / "snap"
    (repo / ".github").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(secret)), encoding="ascii", newline="")
    (repo / "src" / "zz_file.py").write_text("X = 1\n", encoding="ascii", newline="")
    g = ["git", "-C", str(repo), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(g[:3] + ["init", "-q"], check=True, env=_genv())
    subprocess.run(g + ["add", "-A"], check=True, env=_genv())
    subprocess.run(g + ["commit", "-qm", "s"], check=True, env=_genv())
    if published is not None:                    # a published key in origin/oko-live
        (repo / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(published)), encoding="ascii", newline="")
        subprocess.run(g + ["commit", "-qam", "p"], check=True, env=_genv())
        subprocess.run(g[:3] + ["update-ref", "refs/remotes/origin/oko-live", "HEAD"], check=True, env=_genv())
        subprocess.run(g + ["reset", "-q", "--hard", "HEAD~1"], check=True, env=_genv())
    rev = subprocess.run(g[:3] + ["rev-parse", "HEAD"], capture_output=True, check=True, env=_genv()).stdout.decode("ascii").strip()
    ver = subprocess.run(g[:3] + ["ls-tree", "HEAD", "src/zz_file.py"], capture_output=True, check=True,
                         env=_genv()).stdout.decode("ascii").split()[2][:32]
    return repo, rev, ver


def _journal(tmp_path, confirm=SECRET, **kw):
    db = tmp_path / "c.db"
    e = {"ts": "2026-11-26T10:00:00", "source": "telegram", "question_id": KEY, "answer": 1,
         "question_sha16": sg.question_sha16(KEY, ("r", "2026-11-26", "b34_zz", "")), "question_code": "b34_zz",
         "task": "B34", "origin": "live"}
    rows = [dict(e, **kw)]
    if confirm is not None:
        pub = sg.public_key(confirm)
        rows.append({"ts": "2026-11-26T09:00:00", "source": "telegram", "question_id": "consent_pub:" + sg.sha16(pub),
                     "answer": 1, "question_sha16": sg.sha16(pub.hex().encode("ascii")), "question_code": ch.KEY_FP_CODE,
                     "task": "B34", "origin": "live"})
    cs.add_many(rows, db, now=dt.datetime(2026, 11, 26, 10, 0, 0))
    e16 = [r for r in cs.list_entries(db) if r["question_code"] == "b34_zz"][0]["entry_sha16"]
    return db, e16


def _pc(tmp_path, *, secret=SECRET, ver=None, issued=ISSUED, block="B34", confirm=SECRET, pub=None, omit=(),
        published=None, now=NOW):
    repo, rev, real_ver = _snapshot(tmp_path, published=published)
    db, e16 = _journal(tmp_path, confirm)
    new = tmp_path / "new.txt"
    new.write_text(f"{KEY} | r | 2026-11-26 | b34_zz | {e16}\n", encoding="utf-8", newline="")
    v = ("r", "2026-11-26", "b34_zz", e16)
    ver = real_ver if ver is None else ver
    seals = tmp_path / "seals.txt"
    seals.write_text(sg.render_sigs({KEY: (block, issued, ver, sg.sign_line(secret, block, issued, KEY, v, ver))}),
                     encoding="utf-8", newline="")
    led = tmp_path / "used.txt"
    led.write_text("", encoding="ascii", newline="")
    args = {"--db": str(db), "--new": str(new), "--block": "B34", "--ledger": str(led), "--seals": str(seals),
            "--repo": str(repo), "--rev": rev, "--now": now}
    if pub is not None:
        p = tmp_path / "courier_pub.txt"
        p.write_text(sg.render_pub(sg.public_key(pub)), encoding="ascii", newline="")
        args["--pub"] = str(p)
    cmd = [sys.executable, "-I", str(LINES)] + [x for k, val in args.items() if k not in omit for x in (k, val)]
    r = subprocess.run(cmd, capture_output=True, env=_genv())
    return r.returncode, json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])


def test_b34v3_fix4_pinned_confirmed_key_fresh_seal_of_this_version_is_go(tmp_path):
    rc, j = _pc(tmp_path)
    assert rc == 0 and j["decision"] == "GO" and j["added"] == 1, j


@pytest.mark.parametrize("kw,why", [
    (dict(pub=bytes(range(50, 82)), secret=bytes(range(50, 82))), "pub_not_pinned"),   # courier key + own seal
    (dict(confirm=None), "key_fingerprint_not_confirmed"),                              # no live fp confirmation
    (dict(confirm=bytes(range(90, 122))), "key_fingerprint_not_confirmed"),             # another key confirmed
    (dict(secret=bytes(range(50, 82))), "bad_seal"),                                    # courier seal, pinned key
    (dict(ver="d" * 32), "seal_of_another_version"),
    (dict(issued="2026-11-18T10:00:00Z"), "seal_expired"),
    (dict(issued="2026-11-27T10:00:00Z"), "seal_in_future"),
    (dict(block="B33"), "seal_of_another_block"),
    (dict(published=bytes(range(60, 92))), "key_differs_from_published"),
])
def test_b34v3_fix4_liar_courier_key_unconfirmed_or_stale_seal_is_stop(tmp_path, kw, why):
    rc, j = _pc(tmp_path, **kw)
    assert rc == 3 and j["decision"] == "STOP" and j["bad"][0]["why"] == why, j


@pytest.mark.parametrize("opt", ["--block", "--ledger", "--seals", "--rev"])
def test_b34v3_fix4_liar_missing_mandatory_argument_is_stop(tmp_path, opt):
    rc, j = _pc(tmp_path, omit=(opt,))
    assert rc == 2 and j["decision"] == "STOP"


# ===================================================================== D3
def _gate(tmp_path):
    import sigma_gate as G
    return G.Gate(tmp_path / "sigma_state.json", G.DEFAULT_PARAMS, [tmp_path / "j.jsonl.1", tmp_path / "j.jsonl"])


def test_b34v3_d3_new_install_starts_with_a_genesis_latch(tmp_path):
    g = _gate(tmp_path)
    assert g.state_error is None and g.latch_path.is_file()
    line = json.loads(g.latch_path.read_text(encoding="utf-8").splitlines()[0])
    assert line["n"] == 1 and line["alarm"] == 0 and line["prev"] == "0" * 16


@pytest.mark.parametrize("damage", ["flip_alarm", "drop_line", "bad_json", "empty", "rehash_wrong_prev"])
def test_b34v3_d3_liar_corrupt_latch_and_restart_is_still_halt(tmp_path, damage):
    g = _gate(tmp_path)
    g.next_seq()
    g._latch_append(True)
    g._latch_append(False)
    lines = g.latch_path.read_text(encoding="utf-8").splitlines()
    if damage == "flip_alarm":
        e = json.loads(lines[1]); e["alarm"] = 0; lines[1] = json.dumps(e)
    elif damage == "drop_line":
        del lines[1]
    elif damage == "bad_json":
        lines[2] = lines[2][:-3]
    elif damage == "empty":
        lines = []
    else:
        import sigma_gate as G
        e = json.loads(lines[2]); e["prev"] = "f" * 16; e.pop("h"); e["h"] = G._latch_hash(e); lines[2] = json.dumps(e)
    g.latch_path.write_text("".join(x + "\n" for x in lines), encoding="utf-8", newline="")
    for _ in range(2):                                    # restart twice: never a clean start
        g2 = _gate(tmp_path)
        v = g2.before("amb_brighter", "verified", 1, None)
        assert v.outcome == "HALT" and v.why == "SIGMA_LATCH_CORRUPT" and v.alarm is True


@pytest.mark.parametrize("keep", ["state", "journal"])
def test_b34v3_d3_liar_deleted_latch_with_state_or_journal_is_halt(tmp_path, keep):
    g = _gate(tmp_path)
    g.next_seq()
    if keep == "journal":
        (tmp_path / "j.jsonl").write_text(json.dumps({"seq": 5}) + "\n", encoding="utf-8", newline="")
        g.state_path.unlink()
    g.latch_path.unlink()
    v = _gate(tmp_path).before("amb_brighter", "verified", 1, None)
    assert v.outcome == "HALT" and v.why == "SIGMA_LATCH_MISSING"


def test_b34v3_d3_liar_state_reset_under_a_latched_alarm_is_halt(tmp_path):
    g = _gate(tmp_path)
    g.next_seq()
    g._latch_append(True)                                  # the gate latched an alarm
    v = _gate(tmp_path).before("amb_brighter", "verified", 1, None)   # state says alarm = False (reset by a courier)
    # B34b M-3: the state recorded the latch head n=1, the latch now has n=2 -> caught one step earlier, own code
    assert v.outcome == "HALT" and v.why == "SIGMA_LATCH_TRUNCATED"
    g.state_path.unlink()                                  # state deleted, alarm still latched
    v = _gate(tmp_path).before("amb_brighter", "verified", 1, None)
    assert v.outcome == "HALT" and v.why == "SIGMA_LATCH_MISMATCH"


def test_b34v3_d3_save_moves_the_latch_with_the_alarm(tmp_path):
    import types
    g = _gate(tmp_path)
    g.integ = types.SimpleNamespace(alarm=True, to_state=lambda: {})
    g.save()
    g.integ.alarm = False
    g.save()
    alarms = [json.loads(x)["alarm"] for x in g.latch_path.read_text(encoding="utf-8").splitlines()]
    assert alarms == [0, 1, 0]


# ===================================================================== D4
import tv_bot_handler as H  # noqa: E402

ADMIN = 100


class _TV:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def rec(*a, **k):
            self.calls.append((name, a))
            return {}
        return rec


def _h(text, tv, store, now=0.0, channel=None, user=ADMIN):
    return H.handle(user, text, lambda: tv, pending=store, admin_ids=[ADMIN, 300], now=now, channel=channel)


def test_b34v3_d4_telegram_ticket_confirmed_in_telegram_runs_once():
    tv, st = _TV(), H.PendingStore()
    _h("выключи телевизор", tv, st, channel="telegram")
    _h("да", tv, st, now=1.0, channel="telegram")
    assert ("send_key", ("Standby",)) in tv.calls
    n = len(tv.calls)
    _h("да", tv, st, now=2.0, channel="telegram")                 # one-shot: the second yes runs nothing
    assert len(tv.calls) == n


def test_b34v3_d4_liar_yes_from_the_shell_for_a_telegram_command_is_refused():
    tv, st = _TV(), H.PendingStore()
    _h("выключи телевизор", tv, st, channel="telegram")
    out = _h("да", tv, st, now=1.0, channel="shell")
    assert "другом канале" in out and tv.calls == []
    assert st.pending_for(ADMIN, "telegram")                       # the ticket stays for its own channel
    _h("да", tv, st, now=2.0, channel="telegram")
    assert ("send_key", ("Standby",)) in tv.calls


def test_b34v3_d4_liar_shell_window_dispatch_sets_its_channel():
    """The real desktop path: shell_channel.dispatch -> handler -> asyncio.to_thread(handle) sees channel shell."""
    import shell_channel
    tv, st = _TV(), H.PendingStore()
    _h("выключи телевизор", tv, st, channel="telegram")

    async def tv_handler(upd, ctx):
        out = await asyncio.to_thread(H.handle, upd.message.from_user.id, " ".join(ctx.args), lambda: tv,
                                      pending=st, admin_ids=[ADMIN], now=1.0)
        await upd.message.reply_text(out)
    replies = asyncio.run(shell_channel.dispatch(None, ADMIN, "/tv да", {"tv": tv_handler, "text": tv_handler}))
    assert any("другом канале" in r for r in replies) and tv.calls == []


def test_b34v3_d4_liar_other_sender_changed_command_expired_are_refused():
    st = H.PendingStore()
    import tv_commands
    cmd = tv_commands.parse("выключи телевизор")
    st.put(ADMIN, cmd, 0.0, "telegram")
    st._items[300] = st._items.pop(ADMIN)                          # the ticket moved under another sender
    assert st.take_ticket(300, 1.0, "telegram") == (None, "other_sender")
    st.put(ADMIN, cmd, 0.0, "telegram")
    st._items[ADMIN].command.meta["key"] = "Home"                  # the command changed after the question
    assert st.take_ticket(ADMIN, 1.0, "telegram") == (None, "command_changed")
    cmd2 = tv_commands.parse("выключи телевизор")
    st.put(ADMIN, cmd2, 0.0, "telegram")
    assert st.take_ticket(ADMIN, H.CONFIRM_TTL_S + 1, "telegram") == (None, "expired")
    st.put(ADMIN, cmd2, 0.0, "telegram")
    assert st.take_ticket(ADMIN, 1.0, "shell") == (None, "other_channel")
    assert st.take_ticket(ADMIN, 1.0, "telegram")[0] is cmd2
    assert st.take_ticket(ADMIN, 1.0, "telegram") == (None, "no_pending")        # one-shot


# ===================================================================== Q1 / Q7 /consent
import consent_bot as cb  # noqa: E402


def _consent_env(tmp_path):
    key = tmp_path / "secrets" / "consent_ed25519"
    key.parent.mkdir()
    key.write_text(SECRET.hex() + "\n", encoding="ascii", newline="")
    q = tmp_path / "pending"
    q.mkdir()
    (q / "questions_B34.txt").write_text(f"b34_zz | {KEY} | r | 2026-11-26 | {'e' * 32}\n", encoding="utf-8", newline="")
    return dict(secret_path=key, db=tmp_path / "c.db", pending_dir=q, questions_dir=q)


def test_b34v3_q1_consent_flow_shows_line_needs_fingerprint_then_seals(tmp_path):
    env = _consent_env(tmp_path)
    fp = ch.fingerprint(sg.public_key(SECRET))
    out = cb.telegram_command(["b34_zz"], is_host=True, channel="telegram", **env)
    assert KEY in out and "e" * 32 in out                          # the exact line and version are SHOWN
    out = cb.telegram_command(["b34_zz", "1"], is_host=True, channel="telegram", **env)
    assert "не подтверждён" in out and not (env["pending_dir"] / "consent_sig_pending_B34.txt").exists()
    assert fp in cb.telegram_command(["key"], is_host=True, channel="telegram", **env)
    assert "не совпадает" in cb.telegram_command(["key", "0" * 16, "1"], is_host=True, channel="telegram", **env)
    cb.telegram_command(["key", fp, "1"], is_host=True, channel="telegram", **env)
    assert ch.key_confirmed(env["db"], sg.public_key(SECRET))
    out = cb.telegram_command(["b34_zz", "1"], is_host=True, channel="telegram", **env)
    assert "печать" in out
    sig_line = (env["pending_dir"] / "consent_sig_pending_B34.txt").read_text(encoding="utf-8").strip()
    sigs, errs = sg.parse_sigs([sig_line])
    row = [r for r in cs.list_entries(env["db"]) if r["question_code"] == "b34_zz"][-1]
    v = ("r", "2026-11-26", "b34_zz", row["entry_sha16"])
    s = sigs[KEY]
    assert not errs and s[0] == "B34" and s[2] == "e" * 32
    assert sg.verify(sg.public_key(SECRET), sg.payload(s[0], s[1], KEY, v, s[2]), s[3])
    assert row["source"] == "telegram" and row["origin"] == "live" and row["question_id"] == KEY


@pytest.mark.parametrize("who", ["guest", "shell"])
def test_b34v3_q1_liar_not_host_or_not_telegram_is_refused(tmp_path, who):
    env = _consent_env(tmp_path)
    out = cb.telegram_command(["key", ch.fingerprint(sg.public_key(SECRET)), "1"], is_host=(who != "guest"),
                              channel="shell" if who == "shell" else "telegram", **env)
    assert not ch.key_confirmed(env["db"], sg.public_key(SECRET)) and out


def test_b34v3_q1_bot_registers_consent_and_shell_has_no_route():
    bot = (SRC / "bot.py").read_text(encoding="utf-8")
    assert 'CommandHandler("consent", handle_consent)' in bot
    shell_map = bot.split("shell_channel.start_from_config(app, config, {", 1)[1].split("})", 1)[0]
    assert "consent" not in shell_map


# ===================================================================== stall rule: the pass names the whole request
def _setting_payload(**over):
    v = {"Nodeid": 710, "Controllable": True, "Available": True, "data": {"value": 5}}
    v.update(over)
    return {"values": [{"value": v}]}


REQ_FORMS = {
    "N3_muted": ("audio/volume", {"muted": True, "current": 10}),
    "N4_extra_keys": ("audio/volume", {"muted": False, "current": 10, "max": 60, "min": 0}),
    "N7_bool": ("audio/volume", {"muted": False, "current": True}),
    "N8_float": ("audio/volume", {"muted": False, "current": 10.0}),
    "N5_second_node": ("menuitems/settings/update", {"values": [_setting_payload()["values"][0],
                                                               {"value": {"Nodeid": 711, "data": {"value": 9}}}]}),
    "N6_dup_nodeid": ("menuitems/settings/update", _setting_payload(nodeid=999)),
    "N6_lower_nodeid": ("menuitems/settings/update", {"values": [{"value": {"nodeid": 710, "data": {"value": 5}}}]}),
    "setting_bool": ("menuitems/settings/update", _setting_payload(data={"value": True})),
    "setting_float": ("menuitems/settings/update", _setting_payload(data={"value": 5.0})),
    "setting_enum_too": ("menuitems/settings/update", _setting_payload(data={"value": 5, "selected_item": 3})),
    "setting_extra_field": ("menuitems/settings/update", _setting_payload(zz_extra=1)),
    "payload_top_extra": ("menuitems/settings/update", dict(_setting_payload(), more=1)),
}


@pytest.mark.parametrize("form", sorted(REQ_FORMS))
def test_b34v3_stall_liar_request_wider_than_the_pass_is_refused(live_tv, book, form):
    path, payload = REQ_FORMS[form]
    spec = (("volume", 10),) if path == "audio/volume" else (("setting", 710, 5),)
    tv = _client()
    with sigma_live.carry(book.mint(spec)):
        with pytest.raises(sigma_live.BypassRefused):
            tv._request("POST", path, payload)
    assert live_tv.calls == []


def test_b34v3_stall_exact_request_passes(live_tv, book, monkeypatch):
    import sigma_gate                                             # B34b M-1: the node shape must be pinned
    monkeypatch.setitem(sigma_gate.SETTING_SHAPES, 710, {"item": {"Controllable": True, "Available": True}, "data": {}})
    tv = _client()
    with sigma_live.carry(book.mint((("setting", 710, 5),))):
        with pytest.raises(AssertionError):                     # the wire stand-in: bytes went
            tv._request("POST", "menuitems/settings/update", _setting_payload())
    assert len(live_tv.calls) == 1


def test_b34v3_stall_liar_wake_only_through_a_gate_pass(live_tv, book):
    import tv_control
    with pytest.raises(sigma_live.BypassRefused):
        tv_control.wol_packet("aabbccddeeff")              # N13: the packet helper refuses at live
    with pytest.raises(sigma_live.BypassRefused):
        tv_control.send_wol("aabbccddeeff", None, repeats=1, gap_s=0)
    with sigma_live.carry(book.mint((("volume", 10),))):
        with pytest.raises(sigma_live.BypassRefused):
            tv_control.wol_packet("aabbccddeeff")          # a pass for another write is no wake
    with sigma_live.carry(book.mint((("wake",),))):
        assert len(tv_control.wol_packet("aabbccddeeff")) == 102


def test_b34v3_stall_gate_maps_no_command_to_wake():
    import sigma_gate
    for f in ("power", "power_on", "keys", "ambilight", None):
        assert sigma_gate.write_specs(f, None, 1) == () and sigma_gate.write_specs(f, 1, None) == ()
