"""env_isolation.py -- B45 ISO-1 / ISO-2 (audit 21856aa + B44b MEDIUM; Operator Q3=[1] 21.12.2026).

The test process never sees the live environment of the bot: no key of the live `.env` and no key of the service.

Class (ISO): isolation of tests by a list of FORBIDDEN keys (src/conftest.py before B45 overrode 5 keys) -- every new
key of `.env` leaked into the tests automatically (audit: OKO_LAYER_EVENTS_DB -> 33 rows in the live layer journal;
OKO_SIGMA_LIVE=1 -> 28 failed locally while CI was green).
Invariant: in pytest the process environment is a WHITELIST (operating system, Python, pytest, CI toolchain); every
other key is removed before the first import of project code; `dotenv.load_dotenv` / `dotenv_values` read nothing
without an explicit path and never a file named `.env` outside the temp directory of this run; src/config.py skips its own load_dotenv() when
the isolation flag is set (two layers).

B45d (audit B45c): the project has readers of `.env` that do not use dotenv (sigma_live.file_flag, camera_watcher._env,
hud_state, shell_client, tools/notify.py ...). guard_open() therefore refuses the OPEN itself, whatever the reader:
in this process `.env` of this checkout, or of any other checkout of the project outside the temp dir, does not exist
(FileNotFoundError). The readers are not changed: in the service file_flag() reads the live file as before.
Limit: the refusal lives in the pytest process; a child process that is not pytest inherits the clean environment, the
flag and the dotenv rule of config.py, not the refusal of the open.

Used by both conftest.py files (repository root and src/). Standard library only.
"""
from __future__ import annotations

import errno
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from secret_names import SECRET_NAME_RE

ROOT = Path(__file__).resolve().parent.parent

FLAG = "OKO_TEST_ISOLATION"          # set by apply(); src/config.py does not call load_dotenv() when it is "1"

# Exact names and prefixes the test process may inherit: operating system, Python, pytest, CI runner, proxies / TLS.
ALLOWED_EXACT = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS", "TEMP", "TMP", "TMPDIR",
    "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "USERNAME", "USERDOMAIN", "USER", "LOGNAME", "SHELL", "PWD",
    "OLDPWD", "SHLVL", "TERM", "COLORTERM", "COLUMNS", "LINES", "LANG", "LANGUAGE", "TZ", "HOSTNAME",
    "COMPUTERNAME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC", "DRIVERDATA",
    "NUMBER_OF_PROCESSORS", "PSMODULEPATH", "SESSIONNAME", "LOGONSERVER", "CI", "VIRTUAL_ENV", "NO_COLOR",
    "FORCE_COLOR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "ALL_PROXY",
    "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
    "XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "LD_LIBRARY_PATH", "_",
    "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
    "OKO_B33V3_RED",     # the only OKO_ name: a switch of one test helper (test_weakening_guard_b33), read by no module
})
ALLOWED_PREFIXES = ("PYTHON", "PYTEST_", "PIP_", "LC_", "GITHUB_", "RUNNER_", "ACTIONS_", "CONDA", "PROGRAMFILES",
                    "COMMONPROGRAMFILES", "PROGRAMW6432", "COMMONPROGRAMW6432", "ImageOS", "ImageVersion")

# Test values every run gets (what the old conftest set by hand): no real token, no admins, Σ shadow journal off.
TEST_DEFAULTS = {"TELEGRAM_TOKEN": "test-token-not-real", "ADMIN_USER_IDS": "", "OKO_SIGMA_SHADOW": "0"}


# B45d (B45c-6): a credential is never whitelisted, even under an allowed prefix (GITHUB_TOKEN, RUNNER_TOKEN, ...);
# B46: the words are the common list of src/secret_names.py.
_URL_LOGIN = re.compile(r"://[^/\s@]+@")               # a login inside an address: proxy, package index


def allowed(name: str) -> bool:
    up = name.upper()
    if SECRET_NAME_RE.search(up):
        return False
    if name in ALLOWED_EXACT or up in ALLOWED_EXACT:
        return True
    return any(up.startswith(p.upper()) for p in ALLOWED_PREFIXES)


def scrub(environ=None) -> list:
    """Remove every key that is not whitelisted. -> sorted list of removed NAMES (values never logged)."""
    env = os.environ if environ is None else environ
    gone = sorted(k for k in list(env) if not allowed(k) or _URL_LOGIN.search(str(env.get(k) or "")))
    for k in gone:
        env.pop(k, None)
    return gone


def _inside_temp(path) -> bool:
    try:
        p = Path(path).resolve()
        t = Path(tempfile.gettempdir()).resolve()
    except Exception:  # noqa: BLE001 - unresolvable path is not inside the temp dir
        return False
    return p == t or t in p.parents


ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})      # published, hold no values


def env_name(name: str) -> bool:
    """`.env`, a copy next to it (`.env.old_1`, `.env.local`) or `live.env`; not a published template."""
    n = name.rstrip(" .").lower()
    return n not in ENV_TEMPLATES and (n == ".env" or n.startswith(".env.") or n.endswith(".env"))


_ENV_IDS = {"root": None, "mtime": None, "ids": frozenset()}


def _live_ids() -> frozenset:
    """(device, file number) of the settings files in the root now; read again when the root folder changed."""
    try:
        m = os.stat(ROOT).st_mtime_ns
        if (_ENV_IDS["root"], _ENV_IDS["mtime"]) != (ROOT, m):
            st = [os.stat(e.path) for e in os.scandir(ROOT) if env_name(e.name) and e.is_file()]
            _ENV_IDS.update(root=ROOT, mtime=m, ids=frozenset((x.st_dev, x.st_ino) for x in st if x.st_ino))
    except OSError:
        return frozenset()
    return _ENV_IDS["ids"]


def _same_as_live(path) -> bool:
    """B46 (ISO-2): the file itself, whatever its name: a symbolic or a hard link to a settings file of the root."""
    ids = _live_ids()
    if not ids:
        return False
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return False
    return (st.st_dev, st.st_ino) in ids


def live_env_file(path) -> bool:
    """Is it a settings file of a checkout: by the name (env_name) in the root of THIS checkout (wherever it lies), or,
    outside the temp dir, next to src/config.py of another one; or by the file itself (a link to one of the root).
    Files that tests write themselves are not touched."""
    try:
        p = Path(os.path.abspath(os.fsdecode(path)))
    except (TypeError, ValueError):                 # a file descriptor, a broken name
        return False
    if not env_name(p.name):
        return _same_as_live(path)
    if os.path.normcase(str(p.parent)) == os.path.normcase(str(ROOT)) or p.parent.resolve() == ROOT:
        return True
    return _same_as_live(path) or ((p.parent / "src" / "config.py").is_file() and not _inside_temp(p))


_OPEN_GUARD = {"on": False}


def _on_event(event: str, args) -> None:
    if event != "open" or not args or isinstance(args[0], int):
        return
    path = args[0] if isinstance(args[0], (str, bytes)) else getattr(args[0], "__fspath__", str)()
    if live_env_file(path):
        raise FileNotFoundError(errno.ENOENT, "the live .env is closed to tests (env_isolation, B45d)", path)


def guard_open() -> bool:
    """Every open() of the live `.env` in this process fails as "no such file" (B45c-1). A Python audit hook: covers
    open, io.open, pathlib and os.open; it cannot be removed, therefore it is installed ONLY from apply() (pytest)."""
    if not _OPEN_GUARD["on"]:
        sys.addaudithook(_on_event)
        _OPEN_GUARD["on"] = True
    return True


def guard_dotenv() -> bool:
    """dotenv.load_dotenv / dotenv_values: no path, or a `.env` outside the temp dir -> read nothing. -> patched?"""
    try:
        import dotenv
        import dotenv.main as _dm
    except Exception:  # noqa: BLE001 - python-dotenv not installed: nothing to guard
        return False
    if getattr(dotenv.load_dotenv, "_oko_guard", False):
        return True
    real_load, real_values = _dm.load_dotenv, _dm.dotenv_values

    def refused(path) -> bool:
        # Q3: no path = the search for the live .env -> refused; an explicit file named ".env" outside the temp dir
        # (the live .env of the bot, amb_music ENV_FILE) -> refused; other explicit files (.env.example) -> read.
        if path is None:
            return True
        return live_env_file(path) or (Path(str(path)).name.lower() == ".env" and not _inside_temp(path))

    def load_dotenv(dotenv_path=None, *a, **k):
        if refused(dotenv_path):
            return False
        return real_load(dotenv_path, *a, **k)

    def dotenv_values(dotenv_path=None, *a, **k):
        if refused(dotenv_path):
            return {}
        return real_values(dotenv_path, *a, **k)

    load_dotenv._oko_guard = True
    dotenv_values._oko_guard = True
    for mod in (dotenv, _dm):
        mod.load_dotenv, mod.dotenv_values = load_dotenv, dotenv_values
    return True


_APPLIED = {"pid": 0}


STALE_S = 24 * 3600                      # no run lives that long; a parent may still read the folder of its child


def drop_stale(temp: str, now: float) -> list:
    """B46 (B45d-4): data folders of earlier test runs (also of killed ones) do not pile up. Only real folders named
    oko_pytest_* directly in the temp dir and untouched for STALE_S; a link is never followed. -> removed names."""
    gone = []
    for e in os.scandir(temp):
        try:
            if e.name.startswith("oko_pytest_") and e.is_dir(follow_symlinks=False) \
                    and now - e.stat(follow_symlinks=False).st_mtime > STALE_S:
                shutil.rmtree(e.path, ignore_errors=True)
                gone.append(e.name)
        except OSError:                  # taken away by a parallel process
            continue
    return sorted(gone)


def apply() -> dict:
    """Called first thing by both conftest.py files. The second call of the SAME process (src/conftest.py after the root
    one) keeps what the first one set. B45d (B45c-3, B45c-4): an inherited flag proves nothing -- a process started with
    it (a console, a service, a pytest-xdist worker, a nested pytest) is cleaned and gets its OWN data folder.
    -> {"removed": [...], "dotenv_guard": bool, "again": bool}."""
    if _APPLIED["pid"] == os.getpid() and os.environ.get(FLAG) == "1":
        return {"removed": [], "dotenv_guard": guard_dotenv(), "again": True}
    removed = scrub()
    base = tempfile.mkdtemp(prefix="oko_pytest_")
    drop_stale(os.path.dirname(base), time.time())
    os.environ["OKO_TEST_ISOLATION"] = "1"   # = FLAG (literal: the TV-lock guard reads env writes by name)
    os.environ["AI_BASE_DIR"] = base
    os.environ["TELEGRAM_TOKEN"] = TEST_DEFAULTS["TELEGRAM_TOKEN"]
    os.environ["ADMIN_USER_IDS"] = TEST_DEFAULTS["ADMIN_USER_IDS"]
    os.environ["OKO_SIGMA_SHADOW"] = TEST_DEFAULTS["OKO_SIGMA_SHADOW"]
    # B45d (B45c-2): the state of the Σ gate (and its alarm journal next to it) never falls back to <repository>/logs
    os.environ["OKO_SIGMA_STATE_PATH"] = os.path.join(base, "sigma", "sigma_state.json")
    _APPLIED["pid"] = os.getpid()
    guard_open()
    return {"removed": removed, "dotenv_guard": guard_dotenv(), "again": False}
