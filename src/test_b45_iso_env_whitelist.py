"""B45 ISO-1 / ISO-2 (audit 21856aa + B44b MEDIUM; Operator Q3=[1] 21.12.2026): tests never see the live environment.

Class: isolation by a list of forbidden keys (before B45 conftest.py overrode 5 keys; every other key of the live .env
and of the service leaked: OKO_LAYER_EVENTS_DB -> 33 rows in the live layer journal, OKO_SIGMA_LIVE=1 -> 28 failed
locally while CI was green). Invariant (src/env_isolation.py): the environment of the test process is a WHITELIST;
dotenv reads nothing outside the temp dir; config.py does not call load_dotenv() under the isolation flag.

Liars:
  i1  pytest started with live keys in its environment (OKO_LAYER_EVENTS_DB, OKO_SIGMA_LIVE=1, OKO_SIGMA_STATE_PATH,
      a made-up OKO_NEW_KEY_FROM_ENV and an unknown non-OKO key) -> the probe test sees none of them
  i2  ISO-2 parity: the Σ test files pass with OKO_SIGMA_LIVE=1 in the parent environment exactly as without it
  i3  dotenv: load_dotenv() without a path / with a path outside the temp dir loads nothing; inside the temp dir works
  i5  B45c: a live .env that EXISTS (found by the search, or named by its path outside the temp dir) gives no key
  i6  B45c: each of the two conftest.py files alone removes the live keys (neither relies on the other)
  i4  mutant «the old 5-key list»: the same environment keeps OKO_LAYER_EVENTS_DB -> the liar proves it can turn red
The probe reports only inside the child pytest (PYTEST_B45_PROBE_OUT is whitelisted by the PYTEST_ prefix).
Standard library + pytest + python-dotenv; no network; nothing outside tmp_path is written.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import env_isolation as iso

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
LIVE_KEYS = {"AI_BASE_DIR": "LIVE_BASE", "OKO_LAYER_EVENTS_DB": "LIVE_DB", "OKO_SIGMA_LIVE": "1", "OKO_SIGMA_STATE_PATH": "LIVE_STATE",
             "OKO_NEW_KEY_FROM_ENV": "x", "SOME_SERVICE_SECRET": "x"}


def _child_env(tmp_path: Path, extra: dict) -> dict:
    env = dict(os.environ)
    env.pop(iso.FLAG, None)                       # the child must apply the isolation itself, not inherit our flag
    env.update({k: (str(tmp_path / v) if v.startswith("LIVE_") else v) for k, v in extra.items()})
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _pytest(args: list, env: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    """A child pytest with its OWN --basetemp: the shared one (<temp>/pytest-of-<user>) may hold a `pytest-current` link
    of another account, and pytest then ends with PermissionError after green tests (PC, selfrun#1 of B45c, 23.12)."""
    bt = tempfile.mkdtemp(prefix="bt_", dir=tmp_path)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", bt, *args],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=600)


# ------------------------------------------------------------------------------------------------ the probe
def test_b45_iso_probe_writes_what_the_test_process_sees():
    """Never skipped (B45c): in an ordinary run it checks this very process, in the child of i1 it also reports."""
    import config  # noqa: F401  (the import that used to call load_dotenv() on the live .env)
    assert os.environ.get(iso.FLAG) == "1" and os.environ["TELEGRAM_TOKEN"] == iso.TEST_DEFAULTS["TELEGRAM_TOKEN"]
    out = os.environ.get("PYTEST_B45_PROBE_OUT")
    if out:
        seen = {k: os.environ[k] for k in os.environ if k.startswith("OKO_") or k == "SOME_SERVICE_SECRET"}
        Path(out).write_text(json.dumps(seen, sort_keys=True), encoding="utf-8")


def _probe(tmp_path: Path, extra: dict) -> dict:
    out = tmp_path / "probe.json"
    env = _child_env(tmp_path, extra)
    env["PYTEST_B45_PROBE_OUT"] = str(out)
    r = _pytest([f"{SRC / Path(__file__).name}::test_b45_iso_probe_writes_what_the_test_process_sees"], env, tmp_path)
    assert r.returncode == 0 and out.is_file(), r.stdout[-2000:] + r.stderr[-2000:]
    return json.loads(out.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------ i1
def test_b45_iso_i1_live_keys_never_reach_the_test_process(tmp_path):
    seen = _probe(tmp_path, LIVE_KEYS)
    state = seen.pop("OKO_SIGMA_STATE_PATH")                          # B45d: the test's own state, never the live one
    assert state != str(tmp_path / "LIVE_STATE") and Path(state).parent.parent.name.startswith("oko_pytest_"), state
    assert seen == {iso.FLAG: "1", "OKO_SIGMA_SHADOW": "0"}, seen
    assert not (tmp_path / "LIVE_DB").exists() and not (tmp_path / "LIVE_STATE").exists()


# ------------------------------------------------------------------------------------------------ i2 (ISO-2 parity)
# EXEC 21.12 on 2872a74 with OKO_SIGMA_LIVE=1 in the parent environment: 121 failed in 17 files, among them
# test_tv_bot_handler 19, test_tv_messages 14, test_tv_nav 3 (the ISO-2 parity gap of the audit) -- red before B45.
@pytest.mark.parametrize("files", [["src/test_tv_bot_handler.py", "src/test_tv_messages.py", "src/test_tv_nav.py"]])
def test_b45_iso_i2_sigma_tests_same_result_with_and_without_live_flag(tmp_path, files):
    plain = _pytest(files, _child_env(tmp_path, {}), tmp_path)
    live = _pytest(files, _child_env(tmp_path, {"OKO_SIGMA_LIVE": "1"}), tmp_path)
    last = lambda r: (r.stdout.strip().splitlines() or [""])[-1].split(" in ")[0]  # noqa: E731
    assert plain.returncode == 0, plain.stdout[-2000:]
    assert live.returncode == 0 and last(live) == last(plain), (last(plain), last(live), live.stdout[-2000:])


# ------------------------------------------------------------------------------------------------ i3 dotenv guard
def test_b45_iso_i3_dotenv_reads_nothing_outside_the_temp_dir(monkeypatch):
    import dotenv
    assert getattr(dotenv.load_dotenv, "_oko_guard", False), "conftest did not install the dotenv guard"
    outside = ROOT / ".env"                                          # the place of the live .env of the bot
    monkeypatch.delenv("B45_FROM_DOTENV", raising=False)
    assert dotenv.load_dotenv() is False and dotenv.dotenv_values() == {}
    assert dotenv.load_dotenv(outside) is False and dotenv.dotenv_values(outside) == {}
    assert dotenv.dotenv_values(ROOT / ".env.example") != {}         # explicit non-.env file: read (test_b08i)
    with tempfile.TemporaryDirectory() as d:     # the system temp dir itself: tmp_path is outside it under --basetemp (E-07)
        inside = Path(d) / ".env"
        inside.write_text("B45_FROM_DOTENV=ok\n", encoding="utf-8")
        assert dotenv.dotenv_values(inside) == {"B45_FROM_DOTENV": "ok"}      # explicit temp file still works
        assert dotenv.load_dotenv(inside) is True and os.environ["B45_FROM_DOTENV"] == "ok"


def test_b45_iso_i3_config_does_not_call_load_dotenv_under_the_flag():
    text = (SRC / "config.py").read_text(encoding="utf-8")
    assert 'if os.environ.get("OKO_TEST_ISOLATION") != "1":\n    load_dotenv()' in text
    assert os.environ.get(iso.FLAG) == "1"


# ------------------------------------------------------------------------------------------------ i5 / i6 (B45c)
def test_b45_iso_i5_existing_live_env_file_found_by_the_search_is_not_read(tmp_path, monkeypatch):
    """The cloud and CI have no .env, the PC has one: the search result is a real file here."""
    import dotenv
    import dotenv.main
    live = tmp_path / ".env"
    live.write_text("B45_LIVE_KEY=leak\n", encoding="utf-8")
    monkeypatch.setattr(dotenv.main, "find_dotenv", lambda *a, **k: str(live))
    monkeypatch.delenv("B45_LIVE_KEY", raising=False)
    assert dotenv.load_dotenv() is False and dotenv.dotenv_values() == {}
    assert "B45_LIVE_KEY" not in os.environ


def test_b45_iso_i5_existing_live_env_file_named_by_its_path_is_not_read(tmp_path, monkeypatch):
    import dotenv
    live = tmp_path / ".env"
    live.write_text("B45_LIVE_KEY=leak\n", encoding="utf-8")
    monkeypatch.setattr(iso, "_inside_temp", lambda path: False)       # the same file, seen as outside the temp dir
    monkeypatch.delenv("B45_LIVE_KEY", raising=False)
    assert dotenv.load_dotenv(live) is False and dotenv.dotenv_values(str(live)) == {}
    assert "B45_LIVE_KEY" not in os.environ


@pytest.mark.parametrize("conftest", ["conftest.py", "src/conftest.py"])
def test_b45_iso_i6_each_conftest_alone_removes_the_live_keys(tmp_path, conftest):
    code = ("import json, os, runpy, sys; runpy.run_path(sys.argv[1]); "
            "print(json.dumps([sorted(k for k in os.environ if k.startswith('OKO_') or k == 'SOME_SERVICE_SECRET'), "
            "os.environ.get('AI_BASE_DIR', '')]))")
    r = subprocess.run([sys.executable, "-c", code, str(ROOT / conftest)], cwd=str(ROOT), capture_output=True,
                       env=_child_env(tmp_path, LIVE_KEYS), text=True, encoding="utf-8", errors="replace", timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    names, base_dir = json.loads(r.stdout.strip().splitlines()[-1])
    assert names == ["OKO_SIGMA_SHADOW", "OKO_SIGMA_STATE_PATH", iso.FLAG]
    assert Path(base_dir).name.startswith("oko_pytest_") and Path(base_dir).is_dir()     # never the live BASE_DIR


# ------------------------------------------------------------------------------------------------ whitelist unit
@pytest.mark.parametrize("name, ok", [
    ("PATH", True), ("SYSTEMROOT", True), ("PYTHONUTF8", True), ("PYTEST_ADDOPTS", True), ("GITHUB_SHA", True),
    ("LC_ALL", True), ("TEMP", True), ("OKO_SIGMA_LIVE", False), ("OKO_LAYER_EVENTS_DB", False),
    ("TELEGRAM_TOKEN", False), ("ADMIN_USER_IDS", False), ("OLLAMA_HOST", False), ("AI_BASE_DIR", False),
    ("SOME_SERVICE_SECRET", False), ("GARMIN_PASSWORD", False),
])
def test_b45_iso_whitelist_decides(name, ok):
    assert iso.allowed(name) is ok


def test_b45_iso_scrub_removes_everything_not_whitelisted():
    env = {"PATH": "p", "OKO_A": "1", "X_UNKNOWN": "2", "PYTHONPATH": "s"}
    assert iso.scrub(env) == ["OKO_A", "X_UNKNOWN"] and env == {"PATH": "p", "PYTHONPATH": "s"}


# ------------------------------------------------------------------------------------------------ i4 mutant
def _old_conftest_on(env: dict) -> dict:
    """The 2872a74 conftest: 5 keys by hand, everything else kept."""
    env = dict(env)
    env.update({"AI_BASE_DIR": "tmp", "TELEGRAM_TOKEN": "test-token-not-real", "ADMIN_USER_IDS": "",
                "OKO_SIGMA_SHADOW": "0"})
    env.pop("OKO_SIGMA_SHADOW_PATH", None)
    return env


def test_b45_iso_i4_mutant_old_blacklist_keeps_the_live_journal_key():
    leaked = _old_conftest_on({"OKO_LAYER_EVENTS_DB": "live.db", "OKO_SIGMA_LIVE": "1"})
    assert leaked["OKO_LAYER_EVENTS_DB"] == "live.db" and leaked["OKO_SIGMA_LIVE"] == "1"   # the leak of the audit
    fixed = dict(leaked)
    iso.scrub(fixed)
    assert "OKO_LAYER_EVENTS_DB" not in fixed and "OKO_SIGMA_LIVE" not in fixed
