"""B45d (audit B45c: B45c-1..6): what was left of the test isolation.

Invariant: a test process opens no live `.env`, whatever the reader; writes nothing into <repository>/logs; trusts no
inherited flag; carries no credential of the machine. The service is not weakened: file_flag() reads its file as before.

Liars:
  r1  a REAL `.env` with OKO_SIGMA_LIVE=1 in the root of a copy of the repository -> the Σ tests stay green (B45c: 18 failed)
  r2  every reader of the class gets "no such file" from the root `.env`; the same reader reads an ordinary file
  r3  the list of files that name `.env` is closed: a new reader has to be added here, with a decision
  r4  the refusal: this checkout anywhere, another checkout outside the temp dir; files written by tests are not touched
  r5  the Σ gate state goes to the temp dir; the three writers of B45c-2 leave <copy>/logs absent
  r6  inherited flag: the process is cleaned and gets its own data folder (B45c-3, B45c-4)
  r7  the flag without pytest: config.py refuses to start and names the flag (B45c-5)
  r8  credentials under allowed prefixes, a login inside an address, project keys in the whitelist (B45c-6, A15, A16)
Standard library + pytest + python-dotenv; no network.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import env_isolation as iso

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
FAKE_ENV = ("OKO_SIGMA_LIVE=1\nOKO_CAM_HOST=192.0.2.9\nOKO_CAM_USER=cam\nOKO_SHELL_KEY=k\nOKO_LOG_FILE=live.log\n"
            "AI_BASE_DIR=live_base\nTELEGRAM_TOKEN=live-token\nADMIN_USER_IDS=1\n")


def _child_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in (iso.FLAG, "OKO_SIGMA_STATE_PATH")}
    env.update(extra, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return env


def _run(args: list, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], cwd=str(cwd), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900)


def _pytest(args: list, cwd: Path, env: dict, bt: Path) -> subprocess.CompletedProcess:
    return _run(["-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", str(bt), *args], cwd, env)


@pytest.fixture(scope="module")
def copy_with_live_env():
    """A copy of the checkout with a fake live `.env` in its root, as on the PC. Nothing of the real root is read."""
    d = Path(tempfile.mkdtemp(prefix="b45d_copy_"))
    skip = shutil.ignore_patterns("__pycache__", ".env", "logs", "data", "*.pyc", "exchange", "_selfrun")
    for name in ("src", "tools", "config", "docs"):
        shutil.copytree(ROOT / name, d / "repo" / name, ignore=skip)
    for name in ("conftest.py", "pytest.ini"):
        shutil.copy(ROOT / name, d / "repo" / name)
    (d / "repo" / ".env").write_text(FAKE_ENV, encoding="utf-8")
    yield d / "repo"
    shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------------------------------------ r1 / r5 (whole tests)
def test_b45d_r1_live_env_file_in_the_root_does_not_change_the_sigma_tests(copy_with_live_env):
    repo = copy_with_live_env
    r = _pytest(["src/test_amb_lamps.py", "src/test_b44_tv_tripwire_s71.py"], repo, _child_env(), repo.parent / "bt1")
    assert r.returncode == 0 and " passed" in r.stdout, r.stdout[-3000:] + r.stderr[-1000:]


def test_b45d_r5_gate_state_of_the_suite_never_lands_in_the_repository(copy_with_live_env):
    repo = copy_with_live_env
    r = _pytest(["src/test_b36_honesty.py", "-k", "b36_j1"], repo, _child_env(), repo.parent / "bt5")
    assert r.returncode == 0 and " passed" in r.stdout, r.stdout[-3000:] + r.stderr[-1000:]
    assert not (repo / "logs").exists(), sorted(p.name for p in (repo / "logs").iterdir())


def test_b45d_r5_default_state_path_is_in_the_data_folder_of_this_run():
    import sigma_gate
    p = Path(os.environ[sigma_gate.STATE_ENV])
    assert p.name == sigma_gate.STATE_NAME and iso._inside_temp(p) and ROOT not in p.parents
    base = Path(os.environ["AI_BASE_DIR"])
    assert base.name.startswith("oko_pytest_") and iso._inside_temp(base) and base in p.parents


# ------------------------------------------------------------------------------------------------ r2 the readers
def _tool(name: str):
    spec = importlib.util.spec_from_file_location("b45d_" + name, ROOT / "tools" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    path = list(sys.path)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = path
    return mod


def _r_file_flag(root, mp):
    import sigma_live
    return sigma_live.file_flag(root / ".env")


def _r_camera(root, mp):
    import camera_watcher
    mp.setattr(camera_watcher, "ROOT", root)
    mp.delenv("OKO_CAM_HOST", raising=False)
    return camera_watcher._env("OKO_CAM_HOST")


def _r_hud(root, mp):
    import hud_state
    return hud_state.read_env_file(root / ".env")


def _r_shell(root, mp):
    import shell_client
    return shell_client.read_env(root / ".env")


def _r_tool(name, func):
    def read(root, mp):
        mod = _tool(name)
        if hasattr(mod, "ROOT"):
            mp.setattr(mod, "ROOT", root)
        f = getattr(mod, func)
        return f(root / ".env") if func == "read_env" else f()
    return read


READERS = {"sigma_live.file_flag": _r_file_flag, "camera_watcher._env": _r_camera, "hud_state.read_env_file": _r_hud,
           "shell_client.read_env": _r_shell, "tools/notify.read_env": _r_tool("notify", "read_env"),
           "tools/cam_probe.env": _r_tool("cam_probe", "env"), "tools/oko_shell_cli.env": _r_tool("oko_shell_cli", "env"),
           "open": lambda root, mp: open(root / ".env", encoding="utf-8").read(),
           "open bytes": lambda root, mp: open(os.fsencode(root / ".env"), "rb").read(),
           "Path.read_bytes": lambda root, mp: (root / ".env").read_bytes(),
           "os.open": lambda root, mp: os.close(os.open(root / ".env", os.O_RDONLY)) or "opened"}


@pytest.mark.parametrize("name", sorted(READERS))
def test_b45d_r2_no_reader_opens_the_live_env(tmp_path, monkeypatch, name):
    (tmp_path / ".env").write_text(FAKE_ENV, encoding="utf-8")
    assert READERS[name](tmp_path, monkeypatch), "control: an ordinary file of a test is read"
    monkeypatch.setattr(iso, "ROOT", tmp_path.resolve())                       # now the same file is the live one
    try:
        got = READERS[name](tmp_path, monkeypatch)
    except FileNotFoundError:
        got = None
    assert not got, (name, got)


# ------------------------------------------------------------------------------------------------ r3 closed list
KNOWN = {"src/amb_music.py", "src/audio_bridge.py", "src/camera_watcher.py", "src/env_isolation.py", "src/hud_state.py",
         "src/run_system.py", "src/sandbox_environment.py", "src/shell_client.py", "src/tv_control.py",
         "tools/cam_probe.py", "tools/notify.py", "tools/notify_wait.py", "tools/oko_selfcheck.py",
         "tools/oko_shell_cli.py"}


def _names_env(text: str) -> bool:
    """A string constant of the code (not a comment, not a docstring) that is exactly `.env` or ends with `/.env`."""
    tree = ast.parse(text)
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and re.fullmatch(r"(.*[/\\])?\.env", n.value)
               for n in ast.walk(tree))


def test_b45d_r3_the_list_of_env_readers_is_closed():
    files = [p for d in ("src", "tools") for p in sorted((ROOT / d).glob("*.py")) if not p.name.startswith("test_")]
    seen = {p.relative_to(ROOT).as_posix() for p in files if _names_env(p.read_text(encoding="utf-8-sig"))}
    assert seen == KNOWN, f"new: {sorted(seen - KNOWN)}, gone: {sorted(KNOWN - seen)}: add the reader to READERS and KNOWN"


@pytest.mark.parametrize("text, want", [("P = ROOT / '.env'\n", True), ("P = 'C:/x/.env'\n", True),
                                        ("# .env\nP = '.env.example'\n", False), ("P = 'see .env'\n", False)])
def test_b45d_r3_liar_the_scan_sees_a_new_reader(text, want):
    assert _names_env(text) is want


def test_b45d_r3_the_guard_is_installed_only_by_pytest():
    users = [p.relative_to(ROOT).as_posix() for d in (ROOT, SRC, ROOT / "tools") for p in sorted(d.glob("*.py"))
             if re.search(r"^\s*(import|from)\s+env_isolation\b", p.read_text(encoding="utf-8-sig"), re.M)]
    assert [u for u in users if not Path(u).name.startswith("test_")] == ["conftest.py", "src/conftest.py"], users


# ------------------------------------------------------------------------------------------------ r4 what is refused
def test_b45d_r4_what_counts_as_the_live_env(tmp_path, monkeypatch):
    other = tmp_path / "other"
    (other / "src").mkdir(parents=True)
    (other / "src" / "config.py").write_text("", encoding="utf-8")
    (tmp_path / "toy").mkdir()
    assert iso.live_env_file(ROOT / ".env") and iso.live_env_file(str(ROOT / "src" / ".." / ".env"))
    assert not iso.live_env_file(ROOT / ".env.example") and not iso.live_env_file(3)
    monkeypatch.setattr(iso, "_inside_temp", lambda p: False)
    assert iso.live_env_file(other / ".env") and not iso.live_env_file(tmp_path / "toy" / ".env")
    monkeypatch.setattr(iso, "_inside_temp", lambda p: True)
    assert not iso.live_env_file(other / ".env")
    assert iso.live_env_file(ROOT / ".env")                                    # a checkout inside the temp dir too


def test_b45d_r4_inside_temp_is_a_real_check():
    assert iso._inside_temp(Path(tempfile.gettempdir()) / "x" / ".env")
    assert not iso._inside_temp(Path(ROOT.anchor) / "b45d_nowhere" / ".env")


# ------------------------------------------------------------------------------------------------ r6 inherited flag
_SHOW = ("import json, os, sys; sys.path.insert(0, sys.argv[1]); import env_isolation as i; import dotenv; a = i.apply();"
         "g = getattr(dotenv.load_dotenv, '_oko_guard', False); b = i.apply();"
         "print(json.dumps([a['again'], b['again'], dict(os.environ), g]))")


def _apply_in_child(**extra) -> tuple:
    r = _run(["-c", _SHOW, str(SRC)], ROOT, _child_env(**extra))
    assert r.returncode == 0, r.stderr[-2000:]
    return tuple(json.loads(r.stdout.strip().splitlines()[-1]))


def test_b45d_r6_inherited_flag_does_not_switch_the_cleaning_off(tmp_path):
    live = str(tmp_path / "live_base")
    first, second, env, guard = _apply_in_child(OKO_TEST_ISOLATION="1", AI_BASE_DIR=live, TELEGRAM_TOKEN="live",
                                                OKO_SIGMA_LIVE="1", OKO_LAYER_EVENTS_DB="live.db")
    assert (first, second, guard) == (False, True, True)
    assert env["AI_BASE_DIR"] != live and env["TELEGRAM_TOKEN"] == iso.TEST_DEFAULTS["TELEGRAM_TOKEN"]
    assert "OKO_SIGMA_LIVE" not in env and "OKO_LAYER_EVENTS_DB" not in env


def test_b45d_r6_every_worker_gets_its_own_data_folder():
    inherited = {k: os.environ[k] for k in (iso.FLAG, "AI_BASE_DIR", "OKO_SIGMA_STATE_PATH")}
    dirs = [_apply_in_child(**inherited)[2] for _ in range(2)]
    for key in ("AI_BASE_DIR", "OKO_SIGMA_STATE_PATH"):
        assert len({d[key] for d in dirs} | {inherited[key]}) == 3, key


# ------------------------------------------------------------------------------------------------ r7 the flag in a service
def _import_config(tmp_path, **extra):
    env = _child_env(AI_BASE_DIR=str(tmp_path), TELEGRAM_TOKEN="t", **extra)
    return _run(["-c", "import sys; sys.path.insert(0, sys.argv[1]); import config; print('started')", str(SRC)], tmp_path, env)


def test_b45d_r7_flag_without_pytest_is_refused_by_name(tmp_path):
    r = _import_config(tmp_path, OKO_TEST_ISOLATION="1")
    assert r.returncode == 1 and "OKO_TEST_ISOLATION" in r.stderr and "started" not in r.stdout, r.stderr[-1000:]


@pytest.mark.parametrize("extra", [{}, {"OKO_TEST_ISOLATION": "0"},
                                   {"OKO_TEST_ISOLATION": "1", "OKO_SIGMA_STATE_PATH": os.environ["OKO_SIGMA_STATE_PATH"]}])
def test_b45d_r7_service_without_the_flag_and_child_of_a_test_start(tmp_path, extra):
    r = _import_config(tmp_path, **extra)
    assert r.returncode == 0 and "started" in r.stdout, r.stderr[-1000:]


# ------------------------------------------------------------------------------------------------ r8 the whitelist
@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "GITHUB_PAT", "ACTIONS_RUNTIME_TOKEN", "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
                                  "RUNNER_TOKEN", "CONDA_TOKEN", "PIP_PASSWORD", "PYTEST_SECRET", "github_token"])
def test_b45d_r8_credentials_are_never_whitelisted(name):
    assert iso.allowed(name) is False


def test_b45d_r8_login_inside_an_address_is_removed():
    env = {"HTTPS_PROXY": "http://user:pw@proxy:1", "HTTP_PROXY": "http://proxy:1", "PIP_INDEX_URL": "https://tok@host/s",
           "PATH": "/bin:user@host"}
    assert iso.scrub(env) == ["HTTPS_PROXY", "PIP_INDEX_URL"] and set(env) == {"HTTP_PROXY", "PATH"}


SYSTEM_NAMES = {"APPDATA", "COMPUTERNAME", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "SYSTEMROOT",
                "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE", "USERNAME", "HOME", "USER", "GITHUB_ACTIONS",
                "GITHUB_ENV", "GITHUB_EVENT_NAME", "GITHUB_REF", "GITHUB_SHA", "GITHUB_STEP_SUMMARY", "PYTEST_CURRENT_TEST",
                "CI", "COMSPEC", "PYTHONPATH", "TZ", "LANG", "RUNNER_OS", "SESSIONNAME", "PYTEST_XDIST_WORKER"}


def _env_names(text: str) -> set:
    """Names of variables the code reads: os.getenv("X"), os.environ.get("X"), os.environ["X"], _env("X"), X_ENV = "X"."""
    return set(re.findall(r"""(?:getenv|environ\.get|_env\w*|environ\.setdefault)\(\s*["']([A-Za-z_][\w()]*)["']""", text)
               + re.findall(r"""environ\[\s*["']([A-Za-z_]\w*)["']""", text)
               + re.findall(r"""^\w*ENV\w*\s*=\s*["']([A-Z][A-Z0-9_]{3,})["']""", text, re.M))


def test_b45d_r8_no_key_of_the_project_is_whitelisted():
    example = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M))
    code = set()
    for d in ("src", "tools"):
        for p in sorted((ROOT / d).glob("*.py")):
            if not p.name.startswith("test_"):
                code |= _env_names(p.read_text(encoding="utf-8-sig"))
    keys = {k for k in example | code if k.upper() not in SYSTEM_NAMES}
    assert len(example) >= 30 and {"TV_HOST", "OKO_SIGMA_LIVE", "TELEGRAM_TOKEN"} <= keys
    assert [k for k in sorted(keys) if iso.allowed(k)] == []
    assert [k for k in sorted(iso.ALLOWED_EXACT) if k.startswith("OKO_")] == ["OKO_B33V3_RED"]
