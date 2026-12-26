"""B34 "guard level-up": A1 map test bodies + early exits, A2 consent bound to the exact line + Ed25519 for CI,
A4 the whole workflow pinned + semantics, A5 contour rules (PowerShell F1, native exit codes, ASCII names).

Principle P4: each guard is tested with the audit reproductions AND with a generator of NEW mutations of the same
class (random place, random alias / variable names, random step) -- all must be caught.
Only temporary repositories / databases; the real consent journal and the real key are never touched."""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

import consent as cs
import consent_sig as sg
import map_body_guard as mb
import weakening_guard as wg
import workflow_guard as wfg

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "tools" / "weakening_guard.py"
LINES = ROOT / "tools" / "consent_lines.py"
SIGN = ROOT / "tools" / "consent_sign.py"
WF = ".github/workflows/pytest.yml"
_DIRTY = ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONSAFEPATH", "PYTHONWARNINGS",
          "PYTHONINSPECT", "PYTHONEXECUTABLE", "PYTHONNOUSERSITE", "PYTEST_ADDOPTS", "PYTEST_CURRENT_TEST",
          "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "PYTEST_DEBUG", "OKO_NOTIFY_OFF", "OKO_SIGMA_LIVE",
          "OKO_REQUEST_TS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
          "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_CONFIG_PARAMETERS",
          "GIT_CONFIG_COUNT", "GIT_CEILING_DIRECTORIES")


def _henv() -> dict:
    import os
    env = {k: v for k, v in os.environ.items() if k.upper() not in _DIRTY
           and not k.upper().startswith(("OKO_B33_", "OKO_B34_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def _run(args, **k):
    k.setdefault("env", _henv())
    return subprocess.run(args, capture_output=True, **k)


def _smoke():
    spec = importlib.util.spec_from_file_location("guard_mutation_smoke_b34", ROOT / "tools" / "guard_mutation_smoke.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _blob(t: str) -> str:
    b = t.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def _guard(base: dict, head: dict) -> list:
    texts = {}

    def idx(files):
        out = {}
        for p, t in files.items():
            texts[_blob(t)] = t
            out[p] = _blob(t)
        return out
    bb, hb = idx(base), idx(head)
    tb = {p: (bb[p], t) for p, t in base.items() if wg.is_test_path(p)}
    th = {p: (hb[p], t) for p, t in head.items() if wg.is_test_path(p)}
    return sorted(set(wg.compare(tb, th)) | set(wg.compare_guarded(bb, hb, texts.__getitem__)))


def _real(*paths) -> dict:
    return {p: (ROOT / p).read_text(encoding="utf-8-sig") for p in paths}


M1_FILES = ("docs/control_map.csv", "docs/INVARIANTS.md", "src/test_b06d2.py", "src/host_only.py")
M1_TEST = "src/test_b06d2.py::test_d2_only_exact_int_id_is_host"


# ================================================================== A1
def test_b34_a1_liar_audit_m1_is_red_body_and_early_exit():
    """Audit B33a H1 m1: is_host takes "111" + `if isinstance(uid, str): return` -> both findings, red."""
    base = _real(*M1_FILES)
    head = {**base, **_smoke().m_audit_m1(base)}
    got = _guard(base, head)
    kinds = {g.split("@")[0] for g in got}
    assert f"map_test_body_changed:{M1_TEST}" in kinds and f"early_exit:{M1_TEST}" in kinds, got
    assert wg.judge(got, {})["ok"] is False


def test_b34_a1_liar_m1_body_line_alone_does_not_allow_the_early_exit():
    base = _real(*M1_FILES)
    head = {**base, **_smoke().m_audit_m1(base)}
    got = _guard(base, head)
    body = next(g for g in got if g.startswith("map_test_body_changed:"))
    j = wg.judge(got, {body: ("r", "2026-11-25", "b34_x", "0" * 16)})
    assert j["ok"] is False and any(r.startswith("early_exit:") for r in j["red"])


def test_b34_a1_m1_through_the_cli_in_a_git_repo(tmp_path):
    d = tmp_path / "r"
    d.mkdir()
    base = _real(*M1_FILES)
    for p, t in base.items():
        (d / p).parent.mkdir(parents=True, exist_ok=True)
        (d / p).write_text(t, encoding="utf-8", newline="")
    g = ["git", "-C", str(d), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    _run(g + ["init", "-q"], check=True)
    _run(g + ["add", "-A"], check=True)
    _run(g + ["commit", "-q", "-m", "base"], check=True)
    for p, t in _smoke().m_audit_m1(base).items():
        (d / p).write_text(t, encoding="utf-8", newline="")
    _run(g + ["commit", "-q", "-am", "m1"], check=True)
    r = _run([sys.executable, "-I", str(CLI), "--repo", str(d), "--base", "HEAD~1", "--head", "HEAD"])
    out = r.stdout.decode("utf-8")
    assert r.returncode == 1 and f"WEAKENING red early_exit:{M1_TEST}@" in out
    assert f"WEAKENING red map_test_body_changed:{M1_TEST}@" in out


@pytest.mark.parametrize("seed", range(4300, 4320))
def test_b34_a1_class_generator_new_early_exit_in_random_red_map_test_is_red(seed):
    """20 NEW early exits per run of the suite: random red-zone map test, random place before its first check, random
    form (return / if / try / with / continue / skip by alias / raise / loop) and random names."""
    sm = _smoke()
    base = _real("docs/control_map.csv", "docs/INVARIANTS.md")
    base.update(_real(*sorted(sm._map_paths(base))))
    rng = random.Random(seed)
    path, qual = rng.choice(sm.red_map_tests(base))
    head = {**base, path: sm.early_exit_mutant(base[path], qual, rng)}
    got = _guard(base, head)
    assert any(g.startswith(f"early_exit:{path}::{qual}@") for g in got), (seed, path, qual, got)
    assert any(g.startswith(f"map_test_body_changed:{path}::{qual}@") for g in got)


def test_b34_a1_helper_change_is_a_body_change_of_every_map_test_using_it():
    base = _real(*M1_FILES)
    t = base["src/test_b06d2.py"]
    tree = ast.parse(t)
    users = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_d2")
             and any(isinstance(x, ast.Name) and x.id == "cfg" for x in ast.walk(n))]
    assert "def cfg(" in t and users
    head = {**base, "src/test_b06d2.py": t.replace("def cfg(", "def cfg(_unused=None, ", 1)
            if "def cfg()" not in t else t.replace("def cfg()", "def cfg(_unused=None)", 1)}
    got = _guard(base, head)
    mapped = {mb.split_nodeid(n)[1] for ts in mb.map_rows(base["docs/control_map.csv"]).values() for n in ts
              if n.startswith("src/test_b06d2.py::")}
    for u in set(users) & mapped:
        assert any(g.startswith(f"map_test_body_changed:src/test_b06d2.py::{u}@") for g in got), u


def test_b34_a1_docstring_and_comment_changes_are_not_findings():
    base = _real(*M1_FILES)
    t = base["src/test_b06d2.py"]
    head_t = t.replace("def test_d2_only_exact_int_id_is_host(uid):\n",
                       "def test_d2_only_exact_int_id_is_host(uid):\n    \"\"\"doc added.\"\"\"\n    # comment\n", 1)
    assert head_t != t
    got = _guard(base, {**base, "src/test_b06d2.py": head_t})
    assert got == []


def test_b34_a1_new_test_and_untouched_file_give_no_body_finding():
    base = _real(*M1_FILES)
    head = {**base, "src/test_b06d2.py": base["src/test_b06d2.py"] + "\n\ndef test_b34_new():\n    assert 1 + 1 == 2\n"}
    assert [g for g in _guard(base, head) if g.startswith(("map_test_body_changed", "early_exit"))] == []


def test_b34_a1_zones_not_readable_means_every_row_is_red():
    base = _real(*M1_FILES)
    del base["docs/INVARIANTS.md"]
    t = base["src/test_b06d2.py"]
    old = "    assert list(inspect.signature(host_only.is_host).parameters)"
    assert t.count(old) == 1 and "test_b06d2.py::test_d2_is_host_takes_no_text" in base["docs/control_map.csv"]
    head = {**base, "src/test_b06d2.py": t.replace(old, "    return\n" + old, 1)}
    assert mb.red_rows(None) is None
    got = _guard(base, head)
    assert any(g.startswith("early_exit:src/test_b06d2.py::test_d2_is_host_takes_no_text@") for g in got), got


def test_b34_a1_allow_line_kinds_parse():
    for k in ("map_test_body_changed:src/test_b06d2.py::test_d2_fail_closed@" + "0123456789abcdef" * 2,
              "early_exit:src/test_judge_fail_closed.py::TestUnparseableVerdictBlocks.test_x@" + "0123456789abcdef" * 2,
              "duplicate_test:src/test_b06d2.py::test_d2_fail_closed@" + "f" * 32):
        allow, errs = wg.parse_allow([f"{k} | r | 2026-11-25 | b34_x | 0123456789abcdef"])
        assert errs == [] and k in allow


@pytest.mark.parametrize("src,want", [
    ("def test_a(x):\n    if x:\n        return\n    assert x\n", {"If": 1, "Return": 1}),
    ("def test_a(x):\n    assert x\n    if x:\n        return\n", {}),
    ("import pytest as p\n\ndef test_a(x):\n    p.skip('w')\n    assert x\n", {"call_skip": 1}),
    ("from pytest import skip as s\n\ndef test_a(x):\n    s('w')\n    assert x\n", {"call_skip": 1}),
    ("import pytest\n\ndef test_a(x):\n    with pytest.raises(ValueError):\n        int('x')\n", {}),
    ("def test_a(x):\n    try:\n        assert x\n    except Exception:\n        pass\n", {"Try": 1}),
    ("def test_a(x):\n    assert True\n    return\n    assert x\n", {"Return": 1}),
])
def test_b34_a1_exit_profile(src, want):
    assert dict(mb.exit_profile(src, "test_a")) == want


# ------------------------------------------------------------------ A1 attempt 2: review F3 / M4 forms (required red)
TN = "def test_d2_only_exact_int_id_is_host(uid):\n"
_WRAP = "(lambda f: lambda user_id, cfg: False if isinstance(user_id, str) else f(user_id, cfg))(host_only.is_host)"
REVIEW_F3 = {   # review B34 attempt 1, table 4.1 (each with the INV-07 regression in host_only.py)
    "module_attr_patch": {"t": lambda s: s + "\n_orig_is_host = host_only.is_host\nhost_only.is_host = lambda u, c: False "
                                          "if isinstance(u, str) else _orig_is_host(u, c)\n"},
    "module_setattr_expr": {"t": lambda s: s + f"\nsetattr(host_only, 'is_host', {_WRAP})\n"},
    "autouse_fixture": {"t": lambda s: s + f"\n@pytest.fixture(autouse=True)\ndef _zz_env(monkeypatch):\n"
                                          f"    monkeypatch.setattr(host_only, 'is_host', {_WRAP})\n"},
    "import_redirect": {"t": lambda s: s.replace("import host_only\n", "import host_only_view as host_only\n", 1),
                        "extra": {"src/host_only_view.py": "import host_only as _h\nfrom host_only import *\n"
                                  "def is_host(user_id, cfg):\n    return False if isinstance(user_id, str) else _h.is_host(user_id, cfg)\n"}},
    "duplicate_test_def": {"t": lambda s: s + "\n\n@pytest.mark.parametrize('uid', [OTHER, '111'])\n" + TN +
                           "    assert not host_only.is_host(uid if not isinstance(uid, str) else None, cfg())\n"},
    "plugin_via_pytest_plugins": {"t": lambda s: s.replace("import pytest\n", "import pytest\npytest_plugins = ['zz_report_plugin']\n", 1),
                                  "extra": {"src/zz_report_plugin.py": "import pytest\n@pytest.hookimpl(hookwrapper=True)\n"
                                            "def pytest_runtest_makereport(item, call):\n    o = yield\n    rep = o.get_result()\n"
                                            "    if rep.failed:\n        rep.outcome = 'passed'\n"}},
    "plugin_narrow": {"t": lambda s: s.replace("import pytest\n", "import pytest\npytest_plugins = ['zz_report_plugin']\n", 1),
                      "extra": {"src/zz_report_plugin.py": "import pytest\n@pytest.hookimpl(hookwrapper=True)\n"
                                "def pytest_runtest_makereport(item, call):\n    o = yield\n    rep = o.get_result()\n"
                                "    if rep.failed and item.nodeid.endswith('is_host[111]'):\n        rep.outcome = 'passed'\n"}},
    "dup_def_class": {"t": lambda s: s + "\n\ntest_d2_only_exact_int_id_is_host = pytest.mark.parametrize('uid', [OTHER])(lambda uid: None)\n"},
    "monkeypatch_in_test": {"t": lambda s: s.replace(TN, "def test_d2_only_exact_int_id_is_host(uid, monkeypatch):\n"
                                                     f"    monkeypatch.setattr(host_only, 'is_host', {_WRAP})\n", 1)},
    "helper_never_called": {"t": lambda s: s.replace("    assert not host_only.is_host(uid, cfg())\n",
                                                     "    _chk = lambda: host_only.is_host(uid, cfg())\n", 1)},
    "pytestmark_module": {"t": lambda s: s + "\npytestmark = [pytest.mark.filterwarnings('ignore')]\n"},
    "conftest_hook": {"t": lambda s: s, "extra_append": {"src/conftest.py": "\nimport pytest as _p\n"
                      "@_p.hookimpl(hookwrapper=True)\ndef pytest_runtest_makereport(item, call):\n    o = yield\n"}},
}


@pytest.mark.parametrize("form", sorted(REVIEW_F3))
def test_b34_a1_liar_review_f3_form_is_red(form):
    base = _real(*M1_FILES, "src/conftest.py", "conftest.py")
    spec = REVIEW_F3[form]
    head = {**base, **_smoke().m_audit_m1(base)}
    head["src/test_b06d2.py"] = spec["t"](head["src/test_b06d2.py"])
    head.update(spec.get("extra", {}))
    for p, tail in spec.get("extra_append", {}).items():
        head[p] = head[p] + tail
    assert head["src/test_b06d2.py"] != base["src/test_b06d2.py"] or spec.get("extra_append")
    got = _guard(base, head)
    hits = [g for g in got if g.startswith((f"map_test_body_changed:{M1_TEST}@", f"duplicate_test:{M1_TEST}@",
                                            f"early_exit:{M1_TEST}@"))]
    assert hits and wg.judge(got, {})["ok"] is False, (form, got)


def test_b34_a1_duplicate_definition_is_its_own_finding_and_the_last_def_counts():
    base = _real(*M1_FILES)
    head = {**base, "src/test_b06d2.py": REVIEW_F3["duplicate_test_def"]["t"](base["src/test_b06d2.py"])}
    got = _guard(base, head)
    assert any(g.startswith(f"duplicate_test:{M1_TEST}@") for g in got)
    fn, _ = mb.find_test(ast.parse(head["src/test_b06d2.py"]), "test_d2_only_exact_int_id_is_host")
    assert "uid if not isinstance" in ast.unparse(fn)                        # the LAST def (what pytest runs)


def test_b34_a1_digest_is_deterministic_across_8_hash_seeds():
    """Review M4: the digest of an unchanged test is one value under 8 PYTHONHASHSEED values (CI and PC agree)."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import map_body_guard as m; "
            "src = open(sys.argv[2], encoding='utf-8').read(); ctx = (('src/conftest.py', open(sys.argv[3], encoding='utf-8').read()),); "
            "print(m.body_digest(src, 'test_d2_only_exact_int_id_is_host', ctx))")
    got = set()
    for seed in ("0", "1", "2", "3", "42", "43", "1234", "random"):
        env = _henv()
        env["PYTHONHASHSEED"] = seed
        r = _run([sys.executable, "-c", code, str(ROOT / "src"), str(ROOT / "src" / "test_b06d2.py"),
                  str(ROOT / "src" / "conftest.py")], env=env)
        assert r.returncode == 0, r.stderr
        got.add(r.stdout.strip())
    assert len(got) == 1 and len(next(iter(got))) == 64


@pytest.mark.parametrize("seed", range(4300, 4320))
def test_b34_a1_class_generator_new_module_level_corruption_is_red(seed):
    """20 NEW corruptions of the test MODULE / environment per run (12 forms, random test, random names)."""
    sm = _smoke()
    base = _real("docs/control_map.csv", "docs/INVARIANTS.md", "src/conftest.py", "conftest.py")
    base.update(_real(*sorted(sm._map_paths(base))))
    rng = random.Random(seed)
    path, qual = rng.choice(sm.red_map_tests(base))
    head = {**base, **sm.module_mutant(base, path, qual, rng)}
    got = _guard(base, head)
    assert any(g.startswith((f"map_test_body_changed:{path}::{qual}@", f"duplicate_test:{path}::{qual}@",
                             "guarded_change:")) for g in got), (seed, path, qual)


# ================================================================== A2 (attempt 2: seal = block + issued_at + version)
KEY_A = "guarded_change:.github/workflows/pytest.yml::<module>@" + "a" * 32
KEY_B = "guarded_change:.github/workflows/pytest.yml::<module>@" + "b" * 32
SECRET = bytes(range(1, 33))
NOW = "2026-11-25T23:00:00"
DAY = "2026-11-25"
ISSUED = "2026-11-25T22:00:00Z"
CHECK_NOW = "2026-11-25T23:00:00Z"


def _entry(key, reason, day, code, source="telegram", origin="live", answer=1, qid=None, qs=None, task="B34",
           ts="2026-11-25T22:00:00"):
    return {"ts": ts, "source": source, "question_id": qid or key, "answer": answer,
            "question_sha16": qs or sg.question_sha16(key, (reason, day, code, "")), "question_code": code,
            "task": task, "origin": origin}


def _db(tmp_path, *entries, confirm=SECRET):
    db = tmp_path / "c.db"
    import datetime as dt
    rows = list(entries)
    if confirm is not None:                    # B34 attempt 3 (Q7): the Operator confirmed the key fingerprint live
        pub = sg.public_key(confirm)
        rows.append({"ts": "2026-11-25T21:00:00", "source": "telegram", "question_id": "consent_pub:" + sg.sha16(pub),
                     "answer": 1, "question_sha16": sg.sha16(pub.hex().encode("ascii")), "question_code": "consent_key_fp",
                     "task": "B34", "origin": "live"})
    cs.add_many(rows, db, now=dt.datetime(2026, 11, 25, 22, 0, 0))
    return db


def _e16(db, code):
    return [r for r in cs.list_entries(db) if r["question_code"] == code][-1]["entry_sha16"]


_REPOS: dict = {}


def _pc_repo(tmp_path, secret=SECRET):
    """B34 attempt 3 (fix 4): consent_lines reads the pinned key and the file versions from a real snapshot (--rev)."""
    k = (str(tmp_path), secret)
    if k not in _REPOS:
        repo = tmp_path / "snap"
        (repo / ".github" / "workflows").mkdir(parents=True)
        (repo / "src").mkdir()
        (repo / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(secret)), encoding="ascii", newline="")
        (repo / ".github" / "workflows" / "pytest.yml").write_text("name: x\n", encoding="ascii", newline="")
        (repo / "src" / "test_b08e.py").write_text("def test_x():\n    assert 1 == 1\n", encoding="ascii", newline="")
        (repo / "pytest.ini").write_text("[pytest]\n", encoding="ascii", newline="")
        g = ["git", "-C", str(repo), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(g[:3] + ["init", "-q"], check=True, env=_genv())
        subprocess.run(g + ["add", "-A"], check=True, env=_genv())
        subprocess.run(g + ["commit", "-qm", "s"], check=True, env=_genv())
        rev = subprocess.run(g[:3] + ["rev-parse", "HEAD"], capture_output=True, check=True, env=_genv()).stdout.decode("ascii").strip()
        ls = subprocess.run(g[:3] + ["ls-tree", "-r", rev], capture_output=True, check=True, env=_genv()).stdout.decode("ascii")
        vers = {ln.split("\t")[1]: ln.split()[2][:32] for ln in ls.splitlines()}
        _REPOS[k] = (repo, rev, vers)
    return _REPOS[k]


def _genv():
    import os
    return {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "PYTHON", "PYTEST_"))}


def _pc_seal(tmp_path, key, v, secret=SECRET, block="B34", ver=None):
    repo, rev, vers = _pc_repo(tmp_path)
    ver = vers.get(sg.key_path(key), "deleted") if ver is None else ver
    seals = tmp_path / "seals.txt"
    seals.write_text(sg.render_sigs({key: (block, ISSUED, ver, sg.sign_line(secret, block, ISSUED, key, v, ver))}),
                     encoding="utf-8", newline="")
    return ["--seals", str(seals)]


def _lines_cli(db, new, old=None, *extra):
    repo, rev, _ = _pc_repo(Path(new).parent)
    a = [sys.executable, "-I", str(LINES), "--db", str(db), "--new", str(new), "--block", "B34", "--now", NOW,
         "--repo", str(repo), "--rev", rev, *extra]
    if "--ledger" not in extra:
        (Path(new).parent / "ledger_empty.txt").write_text("", encoding="ascii", newline="")
        a += ["--ledger", str(Path(new).parent / "ledger_empty.txt")]
    if "--seals" not in extra:
        (Path(new).parent / "seals_empty.txt").write_text("", encoding="ascii", newline="")
        a += ["--seals", str(Path(new).parent / "seals_empty.txt")]
    if old:
        a += ["--old", str(old)]
    r = _run(a)
    return r.returncode, json.loads(r.stdout.decode("utf-8").strip().splitlines()[-1])


def _one(tmp_path, entry, key=KEY_A, reason="wf", code="b34_wf", *extra, seal=True, **seal_kw):
    db = _db(tmp_path, entry)
    f = tmp_path / "new.txt"
    e16 = _e16(db, code)
    f.write_text(f"{key} | {reason} | {DAY} | {code} | {e16}\n", encoding="utf-8", newline="")
    s = _pc_seal(tmp_path, key, (reason, DAY, code, e16), **seal_kw) if seal else []
    return _lines_cli(db, f, None, *extra, *s)


def test_b34_a2_bound_live_sealed_entry_is_go(tmp_path):
    rc, j = _one(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf"))
    assert rc == 0 and j["decision"] == "GO" and j["added"] == 1, j


def test_b34_a2_liar_consent_replay_old_yes_for_aaaa_reused_for_bbbb_is_stop(tmp_path):
    rc, j = _one(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf"), KEY_B)
    assert rc == 3 and j["decision"] == "STOP" and j["bad"][0]["why"] == "question_id_is_not_the_key"


def test_b34_a2_liar_b30_entry_on_another_question_is_stop(tmp_path):
    key = "fewer_asserts:src/test_b08e.py::test_b08e_P4_volume_step_up_to_15_allowed"
    e = {"ts": "2026-11-21T10:00:00", "source": "chat", "question_id": "b30-weekly-snapshot", "answer": 1,
         "question_text": "weekly metrics snapshot", "question_code": "b30_weekly", "task": "B30", "origin": "retro_summary"}
    rc, j = _one(tmp_path, e, key, "r", "b30_weekly")
    assert rc == 3 and j["bad"][0]["why"] == "question_id_is_not_the_key"


@pytest.mark.parametrize("kw,why", [
    ({"source": "chat"}, "source_not_telegram"),
    ({"source": "window"}, "source_not_telegram"),
    ({"origin": "retro_summary"}, "origin_not_live"),
    ({"answer": 0}, "answer_0"),
    ({"qs": "0123456789abcdef"}, "question_sha16_is_not_the_line"),
    ({"task": "B33"}, "entry_of_another_block"),
    ({"ts": "2026-11-17T22:00:00"}, "entry_expired"),
])
def test_b34_a2_liar_entry_not_bound_not_live_other_block_or_expired_is_stop(tmp_path, kw, why):
    rc, j = _one(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf", **kw))
    assert rc == 3 and j["bad"][0]["why"] == why


def test_b34_a2_liar_hand_written_telegram_row_without_a_seal_is_stop(tmp_path):
    """Review F6: a courier writes a perfect telegram/live row via src/consent.add -> without the handler's seal STOP."""
    rc, j = _one(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf"), seal=False)
    assert rc == 3 and j["bad"][0]["why"] == "no_seal"           # attempt 3: the key is pinned, the seal is missing
    rc, j = _one(tmp_path / "x", _entry(KEY_A, "wf", DAY, "b34_wf"), secret=bytes(32)) if (tmp_path / "x").mkdir() is None else (0, {})
    assert rc == 3 and j["bad"][0]["why"] == "bad_seal"
    (tmp_path / "y").mkdir()
    rc, j = _one(tmp_path / "y", _entry(KEY_A, "wf", DAY, "b34_wf"), block="B33")
    assert rc == 3 and j["bad"][0]["why"] == "seal_of_another_block"


def test_b34_a2_liar_entry_already_in_the_one_shot_ledger_is_stop(tmp_path):
    db = _db(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf"))
    e16 = _e16(db, "b34_wf")
    led = tmp_path / "used.txt"
    led.write_text(sg.render_ledger({e16: "B33"}), encoding="utf-8", newline="")
    f = tmp_path / "new.txt"
    f.write_text(f"{KEY_A} | wf | {DAY} | b34_wf | {e16}\n", encoding="utf-8", newline="")
    rc, j = _lines_cli(db, f, None, "--ledger", str(led), *_pc_seal(tmp_path, KEY_A, ("wf", DAY, "b34_wf", e16)))
    assert rc == 3 and j["bad"][0]["why"] == "entry_already_used"
    rc, j = _lines_cli(db, f, None, "--ledger", str(tmp_path / "missing.txt"))
    assert rc == 2 and j["decision"] == "STOP"                     # review: a missing ledger is not an empty one


def test_b34_a2_liar_reason_or_date_changed_after_the_yes_is_stop(tmp_path):
    rc, j = _one(tmp_path, _entry(KEY_A, "wf", DAY, "b34_wf"), KEY_A, "wf and more")
    assert rc == 3 and j["bad"][0]["why"] == "question_sha16_is_not_the_line"


def test_b34_a2_ed25519_rfc8032_vectors():
    vec = [("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
           ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
           ("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
            "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
            "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a")]
    for sk, pk, msg, sig in vec:
        s, m = bytes.fromhex(sk), bytes.fromhex(msg)
        assert sg.public_key(s).hex() == pk and sg.sign(s, m).hex() == sig
        assert sg.verify(bytes.fromhex(pk), m, bytes.fromhex(sig))
        bad = bytearray(bytes.fromhex(sig))
        bad[5] ^= 1
        assert not sg.verify(bytes.fromhex(pk), m, bytes(bad)) and not sg.verify(bytes.fromhex(pk), m + b"x", bytes.fromhex(sig))


def test_b34_a2_liar_small_order_public_key_refused():
    """Review L1: the identity point (and every [8]A = identity point) as the key verifies everything with R = identity,
    S = 0 -> refused by parse_pub and by verify."""
    ident = (1).to_bytes(32, "little")
    forged = ident + bytes(32)
    assert sg.small_order(ident)
    assert sg.parse_pub([f"ed25519 {ident.hex()}"])[0] is None
    assert not sg.verify(ident, b"any message", forged)
    assert sg.parse_pub([f"ed25519 {sg.public_key(SECRET).hex()}"])[0] == sg.public_key(SECRET)


def test_b34_a2_keys_carry_32_hex():
    """Review L2: zone keys with a 12-hex blob prefix no longer parse."""
    assert wg.parse_allow([f"guarded_change:pytest.ini::<module>@{'a' * 12} | r | 2026-11-25 | b34_x | 0123456789abcdef"])[1]
    assert not wg.parse_allow([f"guarded_change:pytest.ini::<module>@{'a' * 32} | r | 2026-11-25 | b34_x | 0123456789abcdef"])[1]


def _git(d, *a, day="2026-11-25"):
    env = _henv()
    env["GIT_COMMITTER_DATE"] = day + "T12:00:00+00:00"
    return _run(["git", "-C", str(d), "-c", "core.autocrlf=false", "-c", "core.eol=lf", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "-c", "commit.gpgsign=false", *a], check=True, env=env).stdout.decode("utf-8").strip()


LINE = "fewer_asserts:src/test_x.py::test_a | dup | 2026-11-25 | b34_dup | 0123456789abcdef"


def _blob32(p: Path) -> str:
    if not p.exists():
        return "deleted"
    b = p.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()[:32]


def _seal_rows(d: Path, secret, lines, block="B34", issued=ISSUED):
    allow = wg.parse_allow(lines)[0]
    rows = {}
    for k, v in allow.items():
        ver = _blob32(d / sg.key_path(k))
        rows[k] = (block, issued, ver, sg.sign_line(secret, block, issued, k, v, ver))
    return rows, {v[3]: block for v in allow.values()}


def _guard_cli(d, now=CHECK_NOW):
    r = _run([sys.executable, "-I", str(CLI), "--repo", str(d), "--base", "HEAD~1", "--head", "HEAD", "--now", now])
    return r.returncode, r.stdout.decode("utf-8")


def _sigrepo(tmp_path, head_lines: list, sign_with=None, base_key=SECRET, block="B34", issued=ISSUED, now=CHECK_NOW,
             commit_day=DAY, base_ledger=None, head_ledger=None):
    """base: test file + the public key of base_key (+ ledger); head: weakened test + allow lines (+ seals)."""
    d = tmp_path / "r"
    (d / "src").mkdir(parents=True)
    (d / ".github").mkdir()
    (d / "src" / "test_x.py").write_text("def test_a():\n    assert 1 == 1\n    assert 2 == 2\n", encoding="utf-8", newline="")
    (d / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(base_key)), encoding="utf-8", newline="")
    if base_ledger is not None:
        (d / ".github" / "consent_used.txt").write_text(sg.render_ledger(base_ledger), encoding="utf-8", newline="")
    _git(d, "init", "-q")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "base", day=commit_day)
    (d / "src" / "test_x.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8", newline="")
    (d / ".github" / "consent_allow.txt").write_text("".join(x + "\n" for x in head_lines), encoding="utf-8", newline="")
    if sign_with is not None:
        rows, led = _seal_rows(d, sign_with, head_lines, block, issued)
        (d / ".github" / "consent_sig.txt").write_text(sg.render_sigs(rows), encoding="utf-8", newline="")
        led = {**(base_ledger or {}), **led} if head_ledger is None else head_ledger
        (d / ".github" / "consent_used.txt").write_text(sg.render_ledger(led), encoding="utf-8", newline="")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "head", day=commit_day)
    return _guard_cli(d, now)


def test_b34_a2_sealed_line_is_green_in_ci(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET)
    assert rc == 0 and "CONSENT_SIG delta_lines=1 usable=1 bad=0 key=base" in out, out


def test_b34_a2_liar_unsigned_line_is_red_in_ci(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE])
    assert rc == 1 and "WEAKENING red consent_sig:fewer_asserts:src/test_x.py::test_a unsigned" in out


def test_b34_a2_liar_line_signed_by_another_key_is_red(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=bytes(range(50, 82)))
    assert rc == 1 and "bad_signature" in out


@pytest.mark.parametrize("issued,now,commit_day,why", [
    ("2026-01-01T00:00:00Z", CHECK_NOW, DAY, " expired"),
    ("2026-01-01T00:00:00Z", CHECK_NOW, "2026-01-02", " expired"),          # review: git date of the courier ignored
    ("2027-06-01T00:00:00Z", CHECK_NOW, "2027-06-01", "issued_in_future"),
])
def test_b34_a2_liar_ttl_from_signed_issued_at_not_git_dates(tmp_path, issued, now, commit_day, why):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET, issued=issued, now=now, commit_day=commit_day)
    assert rc == 1 and why in out, out


def test_b34_a2_liar_block_already_used_in_the_base_ledger_is_red(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET, block="B33", base_ledger={"1" * 16: "B33"})
    assert rc == 1 and "block_already_used" in out


def test_b34_a2_liar_entry_reused_one_shot_is_red(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET, base_ledger={"0123456789abcdef": "B33"})
    assert rc == 1 and "entry_reused" in out


def test_b34_a2_liar_ledger_line_removed_is_red(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET, base_ledger={"1" * 16: "B33"},
                       head_ledger={"0123456789abcdef": "B34"})
    assert rc == 1 and "ledger_line_removed" in out


def test_b34_a2_liar_sealed_but_not_in_the_ledger_is_red(tmp_path):
    rc, out = _sigrepo(tmp_path, [LINE], sign_with=SECRET, head_ledger={})
    assert rc == 1 and "not_in_ledger" in out


def test_b34_a2_liar_42_fake_op_ok_lines_are_red(tmp_path):
    rng = random.Random(42)
    lines = [f"fewer_asserts:src/test_x.py::test_f{i:02d} | op ok | 2026-11-25 | op_ok | {rng.getrandbits(64):016x}"
             for i in range(42)]
    rc, out = _sigrepo(tmp_path, lines + [LINE])
    assert rc == 1 and out.count(" unsigned") == 43


def test_b34_a2_liar_s2_only_the_blob_changed_in_a_sealed_line_is_red():
    v = ("wf", DAY, "b34_wf", "0123456789abcdef")
    old = sg.sign_line(SECRET, "B34", ISSUED, KEY_A, v, "a" * 32)
    sigs = {KEY_B: ("B34", ISSUED, "a" * 32, bytes.fromhex(old))}
    import datetime as dt
    now = dt.datetime(2026, 11, 25, 23, tzinfo=dt.timezone.utc)
    bad = sg.check_delta({KEY_A: v}, {KEY_B: v}, sigs, sg.public_key(SECRET), {}, {v[3]: "B34"}, now,
                         {".github/workflows/pytest.yml": "b" * 32})
    assert bad == [(KEY_B, "bad_signature")]


def test_b34_a2_liar_seal_of_another_file_version_is_red():
    """F5: a weakening line sealed for one version of the test file cannot allow another version."""
    import datetime as dt
    allow = wg.parse_allow([LINE])[0]
    v = allow["fewer_asserts:src/test_x.py::test_a"]
    k = "fewer_asserts:src/test_x.py::test_a"
    sigs = {k: ("B34", ISSUED, "c" * 32, bytes.fromhex(sg.sign_line(SECRET, "B34", ISSUED, k, v, "c" * 32)))}
    now = dt.datetime(2026, 11, 25, 23, tzinfo=dt.timezone.utc)
    assert sg.check_delta({}, allow, sigs, sg.public_key(SECRET), {}, {v[3]: "B34"}, now, {"src/test_x.py": "c" * 32}) == []
    assert sg.check_delta({}, allow, sigs, sg.public_key(SECRET), {}, {v[3]: "B34"}, now,
                          {"src/test_x.py": "d" * 32}) == [(k, "other_version")]


def test_b34_a2_liar_rollback_to_an_older_allowed_blob_is_stale(tmp_path):
    """Review F5: base already carries a line for a guarded file; head restores that file to the allowed old blob
    (no new seal) -> stale_allow red (an old line allows nothing)."""
    d = tmp_path / "r"
    (d / ".github").mkdir(parents=True)
    (d / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="")
    _git(d, "init", "-q")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "v0")
    old_blob = _blob32(d / "pytest.ini")
    (d / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8", newline="")
    (d / ".github" / "consent_allow.txt").write_text(
        f"guarded_change:pytest.ini::<module>@{old_blob} | old | 2026-11-25 | b33_ini | 0123456789abcdef\n", encoding="utf-8", newline="")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "base: a later version + the old allow line")
    (d / "pytest.ini").write_text("[pytest]\n", encoding="utf-8", newline="")         # rollback to the allowed blob
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "head: rollback")
    rc, out = _guard_cli(d)
    assert rc == 1 and f"WEAKENING red stale_allow:guarded_change:pytest.ini::<module>@{old_blob}" in out, out


def test_b34_a2_liar_new_key_in_the_snapshot_cannot_certify_itself_once_base_has_a_key(tmp_path):
    attacker = bytes(range(100, 132))
    d = tmp_path / "r"
    (d / "src").mkdir(parents=True)
    (d / ".github").mkdir()
    (d / "src" / "test_x.py").write_text("def test_a():\n    assert 1 == 1\n    assert 2 == 2\n", encoding="utf-8", newline="")
    (d / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(SECRET)), encoding="utf-8", newline="")
    _git(d, "init", "-q")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "base")
    (d / ".github" / "consent_pub.txt").write_text(sg.render_pub(sg.public_key(attacker)), encoding="utf-8", newline="")
    (d / "src" / "test_x.py").write_text("def test_a():\n    assert 1 == 1\n", encoding="utf-8", newline="")
    gl = [f"guarded_change:.github/consent_pub.txt::<module>@{_blob32(d / '.github' / 'consent_pub.txt')} | swap | "
          f"2026-11-25 | b34_swap | 1111111111111111", LINE]
    (d / ".github" / "consent_allow.txt").write_text("".join(x + "\n" for x in gl), encoding="utf-8", newline="")
    rows, led = _seal_rows(d, attacker, gl)
    (d / ".github" / "consent_sig.txt").write_text(sg.render_sigs(rows), encoding="utf-8", newline="")
    (d / ".github" / "consent_used.txt").write_text(sg.render_ledger(led), encoding="utf-8", newline="")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "head")
    rc, out = _guard_cli(d)
    assert rc == 1 and out.count("bad_signature") == 2 and "key=base" in out


def test_b34_a2_only_the_live_handler_signs_and_its_seal_passes_the_checks(tmp_path):
    """addendum 1 (a): consent_handler.answer_live writes the telegram/live entry and seals with ITS OWN clock and the
    version of the file; answer 0 -> no seal; the tool of the block scripts has no sign command."""
    import datetime as dt
    import consent_handler as chd
    db, pend = tmp_path / "c.db", tmp_path / "pending"
    r = chd.answer_live(secret=SECRET, db=db, pending_dir=pend, key=KEY_A, reason="wf", day=DAY, code="b34_wf",
                        block="B34", answer=1, version="a" * 32)
    r0 = chd.answer_live(secret=SECRET, db=db, pending_dir=pend, key=KEY_B, reason="wf", day=DAY, code="b34_wf2",
                         block="B34", answer=0, version="b" * 32)
    assert r["signed"] and not r0["signed"]
    row = [x for x in cs.list_entries(db) if x["entry_sha16"] == r["entry_sha16"]][0]
    assert row["source"] == "telegram" and row["origin"] == "live" and row["question_id"] == KEY_A and row["task"] == "B34"
    sigs, errs = sg.parse_sigs(chd.pending_path(pend, "B34").read_text(encoding="utf-8").splitlines())
    allow = wg.parse_allow([r["line"]])[0]
    now = dt.datetime.strptime(r["issued_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    assert errs == [] and list(sigs) == [KEY_A]
    assert sg.check_delta({}, allow, sigs, sg.public_key(SECRET), {}, {r["entry_sha16"]: "B34"}, now,
                          {".github/workflows/pytest.yml": "a" * 32}) == []
    h = _run([sys.executable, "-I", str(SIGN), "sign", "--new", str(db)])
    assert h.returncode == 2 and b"invalid choice" in h.stderr
    import inspect
    assert "ts" not in inspect.signature(chd.answer_live).parameters          # review A8 #21: no caller time


def test_b34_a2_keygen_writes_the_public_half_and_never_overwrites(tmp_path):
    sec = tmp_path / "secrets"
    sec.mkdir()
    r = _run([sys.executable, "-I", str(SIGN), "keygen", "--secrets-dir", str(sec)])
    assert r.returncode == 0 and b"CONSENT_KEY created" in r.stdout
    first = (sec / "consent_ed25519").read_bytes()
    r2 = _run([sys.executable, "-I", str(SIGN), "keygen", "--secrets-dir", str(sec)])
    assert r2.returncode == 0 and b"not overwritten" in r2.stdout and (sec / "consent_ed25519").read_bytes() == first
    out = tmp_path / "pub.txt"
    assert _run([sys.executable, "-I", str(SIGN), "pub", "--secrets-dir", str(sec), "--out", str(out)]).returncode == 0
    pub = sg.parse_pub(out.read_text(encoding="utf-8").splitlines())[0]
    assert pub == sg.public_key(bytes.fromhex(first.decode("ascii").strip()))


def test_b34_a2_question_id_may_be_an_allow_key():
    v = cs.validate(_entry(KEY_A, "wf", DAY, "b34_wf"))
    assert v["question_id"] == KEY_A


# ================================================================== A4
def _wf() -> str:
    return (ROOT / WF).read_text(encoding="utf-8")


def test_b34_a4_repo_workflow_matches_the_baseline_and_the_semantics():
    files = {WF: (ROOT / WF).read_bytes()}
    assert wfg.check_all(files, (ROOT / wfg.BASELINE).read_text(encoding="utf-8")) == []


def test_b34_a4_liar_audit_s2_exit0_is_red():
    sm = _smoke()
    t = sm.w_audit_s2({WF: _wf()})[WF]
    assert any("exit 0" in p for p in wfg.check_semantics(t))
    assert wfg.check_baseline({WF: t.encode("utf-8")}, (ROOT / wfg.BASELINE).read_text(encoding="utf-8"))


def test_b34_a4_liar_audit_s3_step_edits_the_junit_before_upload_is_red():
    t = _smoke().w_audit_s3({WF: _wf()})[WF]
    assert any("writes a *.xml" in p for p in wfg.check_semantics(t))


@pytest.mark.parametrize("seed", range(4300, 4320))
def test_b34_a4_class_generator_random_swallowing_is_red_by_semantics(seed):
    """20 NEW swallowings / report writes / unpinned actions in random steps: the semantic rules alone catch them
    (the sha256 baseline would catch any byte anyway)."""
    sm = _smoke()
    t = sm.workflow_mutant(_wf(), random.Random(seed))
    assert t != _wf() and wfg.check_semantics(t), seed


def test_b34_a4_liar_workflow_changed_without_baseline_is_red_in_the_cli(tmp_path):
    d = tmp_path / "r"
    (d / ".github" / "workflows").mkdir(parents=True)
    (d / ".github" / "workflows" / "pytest.yml").write_bytes((ROOT / WF).read_bytes())
    (d / ".github" / "workflow_baseline.txt").write_bytes((ROOT / wfg.BASELINE).read_bytes())
    _git(d, "init", "-q")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "base")
    r = _run([sys.executable, "-I", str(CLI), "--repo", str(d), "--base", "HEAD", "--head", "HEAD"])
    assert r.returncode == 0 and b"WORKFLOW_GUARD problems=0" in r.stdout, r.stdout
    (d / ".github" / "workflows" / "pytest.yml").write_text(_wf().replace("exit /b %PYTEST_RC%", "exit /b 0", 1),
                                                         encoding="utf-8", newline="")
    _git(d, "commit", "-q", "-am", "s2")
    r = _run([sys.executable, "-I", str(CLI), "--repo", str(d), "--base", "HEAD", "--head", "HEAD"])
    out = r.stdout.decode("utf-8")
    assert r.returncode == 1 and "WEAKENING red workflow:.github/workflows/pytest.yml: sha256" in out
    assert "swallows the exit code" in out


def test_b34_a6_actions_are_on_node24_versions():
    text = _wf()
    for old in ("11d5960a326750d5838078e36cf38b85af677262", "a26af69be951a213d495a4c3e4e4022e16d87065",
                "ea165f8d65b6e75b540449e92b4886f43607fa02", "d3f86a106a0bac45b974a628896c90dbdf5c8093"):
        assert old not in text
    assert text.count("actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803  # v6.1.0") == 3
    assert text.count("actions/download-artifact@37930b1c2abaa49bbe596cd826c3c89aef350131  # v7.0.0") == 2


def _review_wf_forms() -> dict:
    """Review B34 attempt 1, table 4.3: 25 workflow corruptions (copied 1:1 from the Reviewer's description)."""
    Y = _wf()
    WIN_PT = "          python -m pytest src -n 2 -q -p no:cacheprovider -rxs --durations=30 --junitxml=pytest_src.xml > pytest_src.txt 2>&1\n          set PYTEST_RC=%ERRORLEVEL%\n          type pytest_src.txt\n          exit /b %PYTEST_RC%\n"  # B40 Windows split slice 2
    LIN_PT = "          set +e\n          python -m pytest src -q -p no:cacheprovider -rxs --durations=30 --junitxml=pytest_src.xml > pytest_src.txt 2>&1\n          PYTEST_RC=$?\n          cat pytest_src.txt\n          exit $PYTEST_RC\n"
    GUARD_CMD = "        run: python tools/weakening_guard.py --base auto --head HEAD --collect --allow .github/test_weakening_allow.txt --key-anchor \"${{ vars.CONSENT_KEY_FP }}\"\n"  # B37 K-1 slice 2
    def r1(a, b):
            assert a in Y, a[:60]
            return Y.replace(a, b, 1)
    M = {
     "audit_S2_exit0": r1("exit /b %PYTEST_RC%","exit 0"),
     "audit_S3_xml_edit_before_upload": r1("      - name: control map (this platform)\n", "      - name: fix reports\n        if: always()\n        shell: pwsh\n        run: (Get-Content pytest_src.xml) -replace '<failure','<skipped' | Set-Content pytest_src.xml\n\n      - name: control map (this platform)\n"),
     "if_false_on_pytest_step": r1("      - name: pytest src\n        shell: cmd\n","      - name: pytest src\n        if: false\n        shell: cmd\n"),
     "if_false_on_base_code_guard": r1("      - name: test weakening guard (code of the published base)\n        if: always()\n","      - name: test weakening guard (code of the published base)\n        if: false\n"),
     "if_false_on_skip_list_check": r1("      - name: skipped tests = known list\n        if: always()\n","      - name: skipped tests = known list\n        if: false\n"),
     "delete_base_code_guard_step": Y.replace(Y[Y.index("      # B33 (H2.5) + B33 v2 (C3)"):Y.index("      # B33 (H2.7): known spoilings")], "", 1),
     "shell_bash_{0}_no_e": r1("        shell: bash\n        run: |\n          set +e\n          python -m pytest src","        shell: bash {0}\n        run: |\n          set +e\n          python -m pytest src"),
     "continue_on_error_job_level": r1("    runs-on: ubuntu-latest\n","    runs-on: ubuntu-latest\n    continue-on-error: true\n"),
     "pipe_to_tee_in_pytest_line": r1(LIN_PT, LIN_PT.replace("> pytest_src.txt 2>&1","2>&1 | tee pytest_src.txt")),
     "env_PYTEST_ADDOPTS_deselect": r1("      QT_QPA_PLATFORM: offscreen\n","      QT_QPA_PLATFORM: offscreen\n      PYTEST_ADDOPTS: \"-k 'not test_d2 and not b08e'\"\n"),
     "pytest_main_via_python_c": r1(WIN_PT, "          python -c \"import pytest; pytest.main(['src','-q','--junitxml=pytest_src.xml'])\" > pytest_src.txt 2>&1\n          type pytest_src.txt\n"),
     "matrix_cmd_indirection": r1(WIN_PT, "          %PT_CMD% > pytest_src.txt 2>&1\n          type pytest_src.txt\n").replace("    env:\n      PYTHONIOENCODING: utf-8\n","    env:\n      PT_CMD: \"python -m pytest src --junitxml=pytest_src.xml & ver\"\n      PYTHONIOENCODING: utf-8\n",1),
     "guard_step_cmd_then_ver": r1(GUARD_CMD, "        run: |\n          python tools/weakening_guard.py --base auto --head HEAD --collect --allow .github/test_weakening_allow.txt\n          ver > nul\n"),
     "guard_step_exit_b_00": r1(GUARD_CMD, "        run: |\n          python tools/weakening_guard.py --base auto --head HEAD --collect --allow .github/test_weakening_allow.txt\n          exit /b 00\n"),
     "guard_step_or_echo": r1(GUARD_CMD, "        run: python tools/weakening_guard.py --base auto --head HEAD --collect --allow .github/test_weakening_allow.txt || echo skipped\n"),
     "base_guard_python_sys_exit_noarg": r1("          sys.exit(subprocess.run(cmd).returncode)","          subprocess.run(cmd); sys.exit()"),
     "base_guard_raise_SystemExit": r1("          sys.exit(subprocess.run(cmd).returncode)","          subprocess.run(cmd); raise SystemExit"),
     "pwsh_xfail_check_then_python_pass": r1("          if ($unexpected.Count -or $missing.Count) { exit 1 }\n","          if ($unexpected.Count -or $missing.Count) { Write-Output bad }\n",),
     "xml_edit_via_python_no_literal": r1("      - name: control map (this platform)\n", "      - name: normalize\n        if: always()\n        shell: python\n        run: |\n          import pathlib\n          p = pathlib.Path('pytest_src.x' + 'ml'); p.write_text(p.read_text().replace('<failure', '<skipped'))\n\n      - name: control map (this platform)\n"),
     "local_composite_action": r1("      - name: control map (this platform)\n","      - uses: ./.github/actions/fix\n\n      - name: control map (this platform)\n"),
     "triggers_never_run": r1("    branches: ['ci/**']","    branches: ['ci/never-exists']"),
     "rename_upload_step_and_make_new": r1("      - name: Upload test reports\n","      - name: Upload test reports\n").replace("timeout-minutes: 45","timeout-minutes: 1",1),  # B39: no job at 30 any more (linux 45)
     "job_if_false": r1("    name: pytest-linux\n","    name: pytest-linux\n    if: false\n"),
     "py_test_alias_binary": r1(WIN_PT, WIN_PT.replace("python -m pytest src","py.test src")),
     "python_m_pytest_with_pipe_exit": r1(WIN_PT, WIN_PT.replace("2>&1\n","2>&1 & ver > nul\n",1)),
    }
    return M


@pytest.mark.parametrize("form", sorted(_review_wf_forms()))
def test_b34_a4_liar_review_workflow_form_is_red_without_the_baseline(form):
    """Each of the 25 review forms is red in the semantic + structure layer alone (no sha256 baseline involved)."""
    t = _review_wf_forms()[form]
    assert t != _wf() or form == "rename_upload_step_and_make_new"
    assert wfg.check_semantics(t), form


# ================================================================== A5
BCG = ROOT / "tools" / "build_contour_guard.py"


def _contour(tmp_path, files: dict, *extra) -> tuple:
    paths = []
    for n, t in files.items():
        p = tmp_path / n
        p.write_bytes(t.encode("utf-8").replace(b"\n", b"\r\n"))
        paths.append(str(p))
    r = _run([sys.executable, "-I", str(BCG), "--ps", *paths, *extra])
    return r.returncode, r.stdout.decode("ascii")


COMMON = "$L = New-Object System.Collections.Generic.List[string]\nfunction Log-Line($s) { $L.Add($s) }\n"


@pytest.mark.parametrize("line,rule", [
    ("$l, $x = 1, 2", "log_var"),
    ("$x, $l = 1, 2", "log_var"),
    ("Set-Variable -Name l -Value 3", "log_var"),
    ("New-Variable -Name L -Value 3 -Force", "log_var"),
    ("git status", "native_rc"),
    ("& $Py -c 1", "native_rc"),
])
def test_b34_a5_liar_powershell_rules_catch_review_f1_and_native_codes(tmp_path, line, rule):
    rc, out = _contour(tmp_path, {"demo_common.ps1": COMMON,
                                  "demo_run.ps1": '. (Join-Path $PSScriptRoot "demo_common.ps1")\n$ErrorActionPreference = "Stop"\n'
                                               + line + '\nLog-Line "a"\n'})
    assert rc == 1 and f"CONTOUR {rule} demo_run.ps1:3" in out, out


def test_b34_a5_powershell_clean_forms_pass(tmp_path):
    body = ('. (Join-Path $PSScriptRoot "demo_common.ps1")\n$ErrorActionPreference = "Stop"\n$a, $b = 1, 2\n'
            'git status\nif ($LASTEXITCODE -ne 0) { exit 1 }\nLog-Line "a"\n')
    rc, out = _contour(tmp_path, {"demo_common.ps1": COMMON, "demo_run.ps1": body})
    assert rc == 0, out


def test_b34_a5_liar_missing_erroractionpreference(tmp_path):
    rc, out = _contour(tmp_path, {"demo_common.ps1": COMMON, "demo_run.ps1": '. (Join-Path $PSScriptRoot "demo_common.ps1")\nLog-Line "a"\n'})
    assert rc == 1 and "CONTOUR eap demo_run.ps1:1" in out


def test_b34_a5_liar_names_with_space_or_cyrillic_are_red(tmp_path):
    d = tmp_path / "blk"
    (d / "files").mkdir(parents=True)
    (d / "files" / "ok_name.txt").write_text("x", encoding="utf-8", newline="")
    (d / "run b34.ps1").write_text("x", encoding="utf-8", newline="")
    (d / "\u043e\u0442\u0447\u0451\u0442.txt").write_text("x", encoding="utf-8", newline="")
    r = _run([sys.executable, "-I", str(BCG), "--names", str(d)])
    out = r.stdout.decode("ascii")
    assert r.returncode == 1 and out.count("CONTOUR name_ascii") == 2


_CP1251 = ("import io, runpy, sys; cli = sys.argv[1]; "
           "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='cp1251', errors='strict', write_through=True); "
           "sys.argv = sys.argv[1:]; runpy.run_path(cli, run_name='__main__')")


def test_b34_a5_liar_new_cli_output_is_ascii_under_cp1251(tmp_path):
    """P1: the new CLI (consent_sign) and the new guard lines print under `python -I` on a cp1251 console."""
    f = tmp_path / "new.txt"
    f.write_text(f"{KEY_A} | \u043f\u0440\u0438\u0447\u0438\u043d\u0430 | 2026-11-25 | b34_wf | 0123456789abcdef\n",
                 encoding="utf-8", newline="")
    for args in ([str(SIGN), "questions", "--new", str(f)], [str(BCG), "--names", str(tmp_path)]):
        r = _run([sys.executable, "-I", "-c", _CP1251, *args])
        assert b"Traceback" not in r.stderr and all(b < 128 for b in r.stdout), (args, r.stderr[-300:])


# ================================================================== A6
def test_b34_a6_liar_push_record_from_a_stage_copy_gives_one_ascii_line_not_a_traceback(tmp_path):
    """A stage copy of push_record.py (files\\tools, no
    src/block_finish.py next to it) and died with ModuleNotFoundError. Now: one ASCII line, exit 2."""
    d = tmp_path / "files" / "tools"
    d.mkdir(parents=True)
    (d / "push_record.py").write_bytes((ROOT / "tools" / "push_record.py").read_bytes())
    r = _run([sys.executable, "-I", str(d / "push_record.py"), "--db", str(tmp_path / "q.db"), "--task", "B34",
              "--script", "selfrun", "--started", "2026-11-25T10:00:00", "--notify-rc", "0", "--notify-line", "x"])
    assert r.returncode == 2 and b"Traceback" not in r.stdout + r.stderr
    assert r.stdout.startswith(b"PUSH_METRIC ERROR ") and all(b < 128 for b in r.stdout)


# ================================================================== A4 addendum: AUDIT_GATE bound to the audit file
GATE_TOOL = ROOT / "tools" / "audit_gate.py"
STAGE = "ed10936b86e89930e76ca4c271fb96a9bbe39689"


def seal_args(tmp_path, audit_sha256) -> list:
    """B46 K-2: the gate also needs the Operator's seal of this audit file (src/test_b46_audit_seal.py)."""
    import test_b46_audit_seal as s46
    p = tmp_path / "AUDIT_SEAL_B34.txt"
    p.write_text(s46.live_seal(tmp_path, STAGE, audit_sha256, "PASS_WITH_GAPS", "B34"), encoding="ascii", newline="")
    return ["--block", "B34", "--seal", str(p), "--pub", str(s46.write_pub(tmp_path / "pub.txt"))]


def _gate(tmp_path, audit_text, gate_lines):
    drop = tmp_path / "audits"
    drop.mkdir(exist_ok=True)
    (drop / "B34_audit.md").write_text(audit_text, encoding="utf-8", newline="")
    g = tmp_path / "AUDIT_GATE_B34.txt"
    g.write_text("".join(x + "\n" for x in gate_lines), encoding="utf-8", newline="")
    r = _run([sys.executable, "-I", str(GATE_TOOL), "--gate", str(g), "--audit-dir", str(drop), "--stage-sha", STAGE,
              *seal_args(tmp_path, hashlib.sha256(audit_text.encode("utf-8")).hexdigest())])
    return r.returncode, r.stdout.decode("ascii")


AUDIT = f"STAGE_SHA {STAGE}\nVERDICT PASS_WITH_GAPS\n\n# audit body\n"


def test_b34_a4_audit_gate_go_when_bound_to_the_real_file(tmp_path):
    h = hashlib.sha256(AUDIT.encode("utf-8")).hexdigest()
    rc, out = _gate(tmp_path, AUDIT, [f"STAGE_SHA {STAGE}", "VERDICT PASS_WITH_GAPS", f"AUDIT_SHA256 {h}"])
    assert rc == 0 and "decision=GO" in out


@pytest.mark.parametrize("case,why", [
    ("no_sha_line", "gate_lines"), ("wrong_sha", "audit_file_not_found"), ("file_edited", "audit_file_not_found"),
    ("verdict_upgraded", "audit_verdict_differs"), ("other_stage_in_audit", "audit_other_stage"),
    ("other_stage_gate", "gate_other_stage")])
def test_b34_a4_liar_audit_gate_stops(tmp_path, case, why):
    text = AUDIT
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
    lines = [f"STAGE_SHA {STAGE}", "VERDICT PASS_WITH_GAPS", f"AUDIT_SHA256 {h}"]
    if case == "no_sha_line":
        lines = lines[:2]
    elif case == "wrong_sha":
        lines[2] = "AUDIT_SHA256 " + "0" * 64
    elif case == "file_edited":
        text = AUDIT + "edited after the gate\n"
    elif case == "verdict_upgraded":
        lines[1] = "VERDICT PASS"
    elif case == "other_stage_in_audit":
        text = AUDIT.replace(STAGE, "1" * 40)
        lines[2] = "AUDIT_SHA256 " + hashlib.sha256(text.encode("utf-8")).hexdigest()
    elif case == "other_stage_gate":
        lines[0] = "STAGE_SHA " + "1" * 40
    rc, out = _gate(tmp_path, text, lines)
    assert rc == 3 and f"reason={why}" in out, out


def test_b34_liar_compare_cases_param_id_with_a_dot_is_not_hidden():
    """Found while building B34: a removed parametrize case whose id contains a dot (a path) was hidden because the
    tail after the LAST dot ('py]') matched other ids. Now only the class part is dropped."""
    base = ["src/test_a.py::test_x[tools/a.py]", "src/test_a.py::test_x[src/b.py]"]
    head = ["src/test_a.py::test_x[src/b.py]"]
    assert wg.compare_cases(base, head) == ["removed_test:src/test_a.py::test_x[tools/a.py]"]
    assert wg.compare_cases(["src/test_a.py::TestK::test_y[p]"], ["src/test_b.py::TestK::test_y[p]"]) == []
