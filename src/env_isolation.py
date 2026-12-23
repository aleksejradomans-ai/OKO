"""env_isolation.py -- B45 ISO-1 / ISO-2 (audit 21856aa + B44b MEDIUM; Operator Q3=[1] 21.12.2026).

The test process never sees the live environment of the bot: no key of the live `.env` and no key of the service.

Class (ISO): isolation of tests by a list of FORBIDDEN keys (src/conftest.py before B45 overrode 5 keys) -- every new
key of `.env` leaked into the tests automatically (audit: OKO_LAYER_EVENTS_DB -> 33 rows in the live layer journal;
OKO_SIGMA_LIVE=1 -> 28 failed locally while CI was green).
Invariant: in pytest the process environment is a WHITELIST (operating system, Python, pytest, CI toolchain); every
other key is removed before the first import of project code; `dotenv.load_dotenv` / `dotenv_values` read nothing
without an explicit path and never a file named `.env` outside the temp directory of this run; src/config.py skips its own load_dotenv() when
the isolation flag is set (two layers).

Used by both conftest.py files (repository root and src/). Standard library only; never raises.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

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
})
ALLOWED_PREFIXES = ("PYTHON", "PYTEST_", "PIP_", "LC_", "GITHUB_", "RUNNER_", "ACTIONS_", "CONDA", "PROGRAMFILES",
                    "COMMONPROGRAMFILES", "PROGRAMW6432", "COMMONPROGRAMW6432", "ImageOS", "ImageVersion")

# Test values every run gets (what the old conftest set by hand): no real token, no admins, Σ shadow journal off.
TEST_DEFAULTS = {"TELEGRAM_TOKEN": "test-token-not-real", "ADMIN_USER_IDS": "", "OKO_SIGMA_SHADOW": "0"}


def allowed(name: str) -> bool:
    if name in ALLOWED_EXACT or name.upper() in ALLOWED_EXACT:
        return True
    up = name.upper()
    return any(up.startswith(p.upper()) for p in ALLOWED_PREFIXES)


def scrub(environ=None) -> list:
    """Remove every key that is not whitelisted. -> sorted list of removed NAMES (values never logged)."""
    env = os.environ if environ is None else environ
    gone = sorted(k for k in list(env) if not allowed(k))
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
        return Path(str(path)).name.lower() == ".env" and not _inside_temp(path)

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


def apply() -> dict:
    """Called first thing by both conftest.py files. Idempotent: the second call (src/conftest.py after the root one)
    keeps what the first one set. -> {"removed": [...], "dotenv_guard": bool, "again": bool}."""
    if os.environ.get(FLAG) == "1":
        return {"removed": [], "dotenv_guard": guard_dotenv(), "again": True}
    removed = scrub()
    os.environ["OKO_TEST_ISOLATION"] = "1"   # = FLAG (literal: the TV-lock guard reads env writes by name)
    os.environ["AI_BASE_DIR"] = tempfile.mkdtemp(prefix="oko_pytest_")
    os.environ["TELEGRAM_TOKEN"] = TEST_DEFAULTS["TELEGRAM_TOKEN"]
    os.environ["ADMIN_USER_IDS"] = TEST_DEFAULTS["ADMIN_USER_IDS"]
    os.environ["OKO_SIGMA_SHADOW"] = TEST_DEFAULTS["OKO_SIGMA_SHADOW"]
    return {"removed": removed, "dotenv_guard": guard_dotenv(), "again": False}
