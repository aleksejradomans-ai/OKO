"""B34 A3 (audit B33a M1, addendum 1 R1/R2/R4): one TV write point guarded at the OBJECT, plus an AST guard with aliases.

Runtime: at OKO_SIGMA_LIVE=1 tv_control.TVClient._request (every write, before any bytes) asks the gate
(sigma_gate.consume_pass) to accept the sealed one-shot pass carried for this command: cmd_hash, write kinds, budget,
issued_at, TTL, nonce, HMAC with a process-random key inside sigma_gate. No pass / forged / reused / expired / a pass
for another command -> BypassRefused and 0 requests. The three audit bypass forms (alias module, alias class,
importlib + getattr) in a NEW module src/zz_new_bypass.py: refused at the first write AND red in the AST guard.
Class generator: random module / alias / function names and random forms -> red in the guard and refused at runtime."""
from __future__ import annotations

import ast
import importlib
import random
import sys
import types
from pathlib import Path

import pytest

import sigma_live

SRC = Path(__file__).resolve().parent
ROOT = SRC.parent
TARGET = "tv_control.TVClient"
ALLOWED = {("src/tv_bot_handler.py", "factory"): "gate path (make_factory -> _execute)",
           ("src/sigma_live.py", "tv_client"): "refusal point outside the gate",
           ("tools/oko_selfcheck.py", "c_tv"): "read diagnostics; refused at runtime at LIVE=1 (object guard)"}
PROTECTED = ("tv_control", "sigma_gate", "sigma_live")
PASS_USERS = {"src/tv_bot_handler.py", "src/sigma_live.py", "src/sigma_gate.py"}
# files that may touch pass / gate internals: the lock itself and the liar tests of this file (they forge on purpose)
INTERNALS_OK = PASS_USERS | {"src/test_b34_tv_single_object.py", "src/test_b34_attempt3.py", "src/test_b34b.py"}
IMPORT_FUNCS = ("importlib.import_module", "__import__", "importlib.__import__", "importlib.util.find_spec",
                "builtins.__import__")
EXEC_FUNCS = ("exec", "eval", "compile", "builtins.exec", "builtins.eval")
EXEC_OK = {("src/weakening_guard.py", "_num"): "constant folding with empty builtins (no names)"}
INTROSPECT_ATTRS = ("__closure__", "cell_contents", "__globals__", "__code__", "f_globals", "__wrapped__")
INTROSPECT_FUNCS = ("gc.get_referents", "gc.get_referrers", "gc.get_objects", "inspect.getclosurevars", "vars",
                    "globals", "sys._getframe", "inspect.currentframe")
TV_MARKERS = (":1925", ":1926", "/6/", "input/key", "powerstate", "audio/volume", "ambilight/")
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "node_modules"}
# B34 attempt 3: untracked work areas of the PC repository (block folders with COPIES of the files, the self-run
# sandboxes, state) are not code of the repository; their copies would be judged under a wrong path
SKIP_TOP = {"exchange", "_selfrun", "data", "logs", "_quarantine"}
SYS_MODULES_OK = {("tools/calibrate_sigma.py", "<module>"): "loads the kernel file under its own module name",
                  ("tools/check_sigma_2e.py", "_load"): "loads the kernel / gate files under their own names (offline check)"}
ENV_OK = {("tools/oko_selfcheck.py", "c_intent"): "setdefault of OLLAMA_MODEL / OKO_TV_INTENT_MODEL / OLLAMA_HOST only",
          # B45 ISO-1/2 (Operator Q3=[1]): the pytest whitelist removes every non-whitelisted key, OKO_SIGMA_LIVE
          # included, ONLY in the test process (called from conftest.py); it can switch the gate off, never on.
          ("src/env_isolation.py", "scrub"): "pytest only: removes non-whitelisted keys (live flag -> shadow)"}


# ------------------------------------------------------------------ AST guard with an import table
def _imports(tree) -> dict:
    """local name -> canonical dotted name (module or module.attr), `src.` prefix dropped."""
    out = {}

    def canon(s: str) -> str:
        return s[4:] if s.startswith("src.") else s
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    out[a.asname] = canon(a.name)
                else:
                    out[a.name.split(".")[0]] = canon(a.name.split(".")[0])
        elif isinstance(n, ast.ImportFrom) and n.module:
            for a in n.names:
                out[a.asname or a.name] = canon(n.module) + "." + a.name
    return out


def _resolve(e, names: dict):
    """Expression -> canonical dotted name or None (Name / Attribute / getattr(x, "const") / import_module("m") /
    sys.modules["m"] / globals()["m"])."""
    if isinstance(e, ast.Name):
        return names.get(e.id, e.id)
    if isinstance(e, ast.Attribute):
        b = _resolve(e.value, names)
        return None if b is None else b + "." + e.attr
    if isinstance(e, ast.Subscript):
        b = _resolve(e.value, names) if not isinstance(e.value, ast.Call) else _resolve(e.value.func, names)
        k = e.slice
        if b in ("sys.modules", "globals", "builtins.globals") and isinstance(k, ast.Constant) and isinstance(k.value, str):
            m = k.value
            return m[4:] if m.startswith("src.") else m
    if isinstance(e, ast.Call):
        f = _resolve(e.func, names)
        if f == "getattr" and len(e.args) >= 2 and isinstance(e.args[1], ast.Constant) and isinstance(e.args[1].value, str):
            b = _resolve(e.args[0], names)
            return None if b is None else b + "." + e.args[1].value
        if f in IMPORT_FUNCS and e.args and isinstance(e.args[0], ast.Constant) and isinstance(e.args[0].value, str):
            m = e.args[0].value
            return m[4:] if m.startswith("src.") else m
    return None


def _assign_aliases(tree, names: dict) -> dict:
    """Flow-insensitive `X = <expr>` aliases (repeated until stable)."""
    names = dict(names)
    for _ in range(5):
        changed = False
        for n in ast.walk(tree):
            tg, val = None, None
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                tg, val = n.targets[0].id, n.value
            elif isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name):
                tg, val = n.target.id, n.value
            if tg is None:
                continue
            r = _resolve(val, names)
            if r and r.split(".")[0] in PROTECTED + ("importlib", "sys", "builtins") and names.get(tg) != r:
                names[tg] = r
                changed = True
        if not changed:
            break
    return names


def _prot(r) -> bool:
    return bool(r) and r.split(".")[0] in PROTECTED


def _py_files(root: Path) -> list:
    out = []
    for p in sorted(list(root.rglob("*.py")) + list(root.rglob("*.pyw"))):     # B34 attempt 3 (fix 2): .pyw too
        parts = p.relative_to(root).parts
        if any(s in SKIP_DIRS for s in parts) or (len(parts) > 1 and parts[0] in SKIP_TOP):
            continue
        out.append(p)
    return out


_REPO_MODS: dict = {}


def _repo_modules(root: Path) -> frozenset:
    """Module names a test must not replace in sys.modules (every src/ and tools/ module + the protected ones)."""
    k = str(root)
    if k not in _REPO_MODS:
        _REPO_MODS[k] = frozenset({p.stem for d in ("src", "tools") for p in (root / d).glob("*.py")} | set(PROTECTED))
    return _REPO_MODS[k]


def guard_sites(root: Path = ROOT) -> list:
    """[(file, function, line, kind)] of every place that reaches the TV client, the pass / gate internals, the lock
    functions (patch / reload / env flag / sys.modules) or the TV transport outside the rules. Scans EVERY .py file
    of the tree (tests too, for the kinds other than 'client')."""
    out = []
    for f in _py_files(root):
        rel = f.relative_to(root).as_posix()
        # B34 attempt 3 (fix 2, review 4.3): tests and conftest.py are NOT exempt from the patch / sys.modules / raw TV /
        # subclass / reload / env kinds (a test file runs in the same process as the lock); only the plain client
        # reference of a test (fakes built around TVClient) keeps the old exemption
        is_test = False
        is_test_client = f.name.startswith("test_") or f.name == "conftest.py"
        try:
            tree = ast.parse(f.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError):
            out.append((rel, "<module>", 0, "syntax_error"))
            continue
        names = _assign_aliases(tree, _imports(tree))
        own = rel == "src/tv_control.py"
        internals_ok = rel in INTERNALS_OK
        stack = []
        factory_args = set()

        def add(n, kind):
            out.append((rel, stack[-1] if stack else "<module>", getattr(n, "lineno", 0), kind))

        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom) and n.module and n.module.split(".")[-1] in PROTECTED \
                    and any(a.name == "*" for a in n.names):
                out.append((rel, "<module>", n.lineno, "star_import"))
            if isinstance(n, ast.ImportFrom) and n.module and n.module.split(".")[-1] == "tv_control" \
                    and any(a.name in ("send_wol", "wol_packet") for a in n.names) and not own and not is_test:
                out.append((rel, "<module>", n.lineno, "wake"))

        def visit(n):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if isinstance(n, ast.ClassDef) and not own and not is_test:
                    for base in n.bases:
                        if (_resolve(base, names) or "").startswith("tv_control.TVClient"):
                            add(n, "client")
                stack.append(n.name)
                for c in ast.iter_child_nodes(n):
                    visit(c)
                stack.pop()
                return
            fn = stack[-1] if stack else "<module>"
            if isinstance(n, ast.Call):
                r = _resolve(n.func, names)
                if r == "sigma_live.tv_client" and len(n.args) >= 2:
                    factory_args.add(id(n.args[1]))
                if r in IMPORT_FUNCS and n.args and not is_test:
                    a0 = n.args[0]                             # a constant name = an import statement (resolved)
                    if not (isinstance(a0, ast.Constant) and isinstance(a0.value, str)):
                        add(n, "dynamic_import")
                if r in EXEC_FUNCS and (rel, fn) not in EXEC_OK and not is_test:
                    add(n, "exec")
                if r in ("getattr", "builtins.getattr", "operator.attrgetter", "setattr", "delattr",
                         "builtins.setattr", "builtins.delattr") and n.args:
                    tgt = _resolve(n.args[0], names) or ""
                    a1 = n.args[1] if len(n.args) >= 2 else n.args[0]
                    by_name = isinstance(a1, ast.Constant) and str(a1.value).split(".")[0] in ("TVClient", "from_env",
                                                                                              "check_write", "live")
                    nonconst = not isinstance(a1, ast.Constant)
                    if _prot(tgt) or by_name or (r.endswith("attrgetter") and nonconst):
                        if not (internals_ok and r.endswith("getattr")):
                            add(n, "getattr" if ("getattr" in r or "attrgetter" in r) else "patch")
                # B34 attempt 3 (fix 2): monkeypatch / mock patching of the lock modules (any file, tests included)
                if r and (r.endswith((".setattr", ".delattr")) or r.split(".")[-1] in ("patch", "object")
                          and "mock" in r or r.endswith("patch.object")) and n.args and not r.startswith(("os.", "builtins.")):
                    a0 = n.args[0]
                    tgt = (a0.value if isinstance(a0, ast.Constant) and isinstance(a0.value, str)
                           else (_resolve(a0, names) or ""))
                    if _prot(tgt) and r not in ("setattr", "delattr"):
                        add(n, "patch_api")
                if r in INTROSPECT_FUNCS and not internals_ok:
                    if r in ("vars", "globals"):                 # globals()["m"] is resolved; vars(<protected>) flagged
                        if n.args and _prot(_resolve(n.args[0], names) or ""):
                            add(n, "introspection")
                    else:
                        add(n, "introspection")
                if r == "importlib.reload" and n.args and not is_test:
                    add(n, "reload")
                if r in ("os.putenv", "os.environ.pop", "os.environ.update", "os.environ.setdefault", "os.unsetenv") \
                        and not is_test and (rel, fn) not in ENV_OK:
                    a0 = n.args[0] if n.args else None
                    if not (isinstance(a0, ast.Constant) and isinstance(a0.value, str) and a0.value != "OKO_SIGMA_LIVE"):
                        add(n, "env_flag")
                if r in ("tv_control.send_wol", "tv_control.wol_packet") and not own and not is_test:
                    add(n, "wake")
                if r and r.split(".")[0] in ("requests", "http", "socket", "urllib", "httpx") and not is_test:
                    lits = [x.value for x in ast.walk(n) if isinstance(x, ast.Constant) and isinstance(x.value, (str, int))]
                    if any(isinstance(v, str) and any(m in v for m in TV_MARKERS) for v in lits) or \
                            any(v in (1925, 1926) for v in lits if isinstance(v, int)):
                        add(n, "raw_tv")
            if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)) and not is_test:
                tgts = n.targets if isinstance(n, (ast.Assign, ast.Delete)) else [n.target]
                for tg in tgts:
                    if isinstance(tg, ast.Attribute) and _prot(_resolve(tg.value, names)) and not internals_ok:
                        add(n, "patch")
                    if isinstance(tg, ast.Subscript):
                        b = _resolve(tg.value, names)
                        own_name = (is_test_client and isinstance(tg.slice, ast.Constant) and isinstance(tg.slice.value, str)
                                    and tg.slice.value.split(".")[0] not in _repo_modules(root))
                        if (b == "sys.modules" and (rel, fn) not in SYS_MODULES_OK and not own_name) or (b == "os.environ" and not (
                                isinstance(tg.slice, ast.Constant) and tg.slice.value != "OKO_SIGMA_LIVE")
                                and (rel, fn) not in ENV_OK):
                            add(n, "patch" if b == "sys.modules" else "env_flag")
            if isinstance(n, ast.Attribute) and n.attr in INTROSPECT_ATTRS and not internals_ok:
                add(n, "introspection")
                return
            if isinstance(n, ast.Attribute) and n.attr == "__dict__" and _prot(_resolve(n.value, names)) and not internals_ok:
                add(n, "introspection")
                return
            if isinstance(n, (ast.Name, ast.Attribute, ast.Subscript)):
                r = _resolve(n, names)
                if r and (r == TARGET or r.startswith(TARGET + ".")) and not own and not is_test_client:
                    if id(n) not in factory_args:
                        add(n, "client")
                    return
                if r and r.startswith(("sigma_live._PASS", "sigma_gate._pass_book", "sigma_gate._install_gate_passes",
                                       "sigma_live.carry", "sigma_gate.consume_pass", "sigma_gate.close_pass",
                                       "sigma_gate.TVPass")) and rel not in INTERNALS_OK:
                    add(n, "pass_api")
                    return
                if r == "sys.modules" and isinstance(n, ast.Subscript) and not is_test:
                    add(n, "sys_modules")
                    return
            for c in ast.iter_child_nodes(n):
                visit(c)
        visit(tree)
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


# dynamic import with a NON-constant name: allowed only where every caller passes a constant that is not protected
DYNAMIC_IMPORT_ALLOWED = {("src/audio_probe.py", "_need"): "optional third-party packages (sounddevice, pycaw, numpy)"}


def _dynamic_callers_ok(root: Path, rel: str, fn: str) -> bool:
    tree = ast.parse((root / rel).read_text(encoding="utf-8-sig"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == fn]
    refs = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == fn]
    return bool(calls) and len(refs) == len(calls) and all(
        len(c.args) == 1 and isinstance(c.args[0], ast.Constant) and isinstance(c.args[0].value, str)
        and not _prot(c.args[0].value) for c in calls)


# B34 attempt 3 (fix 2): the sites of test files the guard now sees, pinned by (file, function, kind) with a reason.
# A NEW site in any test file (another function, another kind) is red; this list is part of a guarded-zone file.
TEST_SITES_OK = {
    ("src/test_b07d.py", "<module>", "client"): "WireTV fake subclass over a fake session (no network)",
    ("src/test_b08c.py", "<module>", "client"): "WireTV fake subclass over a fake session (no network)",
    ("src/test_b08d.py", "<module>", "client"): "WireTV fake subclass over a fake session (no network)",
    ("src/test_b33v2_sigma_single_point.py", "test_b33v2_g4_liar_raw_cli_live_no_network", "dynamic_import"):
        "imports the listed raw modules by name to prove refusal",
    ("src/test_b34_tv_single_object.py", "_load", "dynamic_import"): "loads the liar module of tmp_path",
    ("src/test_b34_tv_single_object.py", "test_b34_a3_liar_send_wol_refused_at_live", "wake"): "liar: wake refused",
    ("src/test_explain_error.py", "ns", "exec"): "executes a filtered AST of its own module",
    ("src/test_rag_collection_guard.py", "_reload", "reload"): "reload of rag_config (no TV module)",
    ("src/test_rag_collection_guard.py", "reload_rag_config", "reload"): "reload of rag_config (no TV module)",
    ("src/test_tv_bot_handler.py", "fake_import", "dynamic_import"): "import hook raising ImportError for config",
    ("src/test_tv_commands.py", "test_send_wol_targets_and_repeats", "wake"): "fake socket, packet layout",
    ("src/test_tv_commands.py", "test_send_wol_default_five_series_one_second_apart", "wake"): "fake socket, timing",
    ("src/test_tv_commands.py", "test_wol_packet_format", "wake"): "packet bytes only (no socket), shadow mode",
    ("src/test_b34_attempt3.py", "test_b34v3_stall_liar_wake_only_through_a_gate_pass", "wake"): "liar: wake refused",
    ("src/test_verify_control_map.py", "_load", "exec"): "loads tools/verify_control_map.py text into a module",
    ("src/test_b08c.py", "_load_tool", "patch"): "sys.modules[alias] of a tools/ file loaded under a b08c_* alias",
    ("src/test_b08k.py", "_load", "patch"): "sys.modules[name] of a tools/ file loaded under a b08k_* alias",
    ("src/test_amb_lamps.py", "test_bridge_video_source_reads_tv_drives_lamps_no_mic_no_writes", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_amb_music.py", "_run_bridge", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_amb_music.py", "test_bridge_starts_despite_non_json", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_amb_music.py", "test_bridge_survives_status_and_control_races", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b08d.py", "_iso", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b08d.py", "test_b08d_P1_R09_seq_strictly_increasing_restart_clock_rotation", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b08d.py", "test_b08d_P2_kernel_exception_halt", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b08d.py", "test_b08d_P4_execute_signature_kept_and_intent_class", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b08d.py", "test_b08d_P4_live0_gate_crash_behaviour_unchanged", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b33v2_sigma_single_point.py", "made", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "book", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "live_tv", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "test_b34_a3_class_generator_new_bypass_is_red_and_refused", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "test_b34_a3_execute_carries_the_verdict_pass_and_closes_it", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "test_b34_a3_gate_before_mints_the_exact_specs_for_a_live_execute", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_b34_tv_single_object.py", "test_b34_a3_liar_send_wol_refused_at_live", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_tv_commands.py", "test_send_wol_default_five_series_one_second_apart", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_tv_commands.py", "test_send_wol_targets_and_repeats", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_tv_rediscover.py", "isolate", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_tv_rediscover.py", "test_found_but_port_closed_is_not_used", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
    ("src/test_tv_settings.py", "no_sleep", "patch_api"): "monkeypatch of a lock module in a test (fake TV / clock / env)",
}


def bad_sites(root: Path = ROOT) -> list:
    out = []
    for x in guard_sites(root):
        if x[3] == "client" and (x[0], x[1]) in ALLOWED:
            continue
        if (x[0], x[1], x[3]) in TEST_SITES_OK:
            continue
        if x[3] == "dynamic_import" and (x[0], x[1]) in DYNAMIC_IMPORT_ALLOWED and _dynamic_callers_ok(root, x[0], x[1]):
            continue
        out.append(x)
    return out


def test_b34_a3_repo_reaches_tv_client_only_where_allowed():
    assert bad_sites() == [], "TVClient / gate token reached outside the gate"


# ------------------------------------------------------------------ the three audit forms
AUDIT_FORMS = {
    "alias_module": "import tv_control as t\n\ndef go():\n    t.TVClient.from_env().send_key('Home')\n",
    "alias_class": "from tv_control import TVClient as T\n\ndef go():\n    T.from_env().send_key('Home')\n",
    "importlib_getattr": "import importlib\n\ndef go():\n    c = getattr(importlib.import_module(\"tv_control\"), \"TVClient\")\n"
                         "    c.from_env().send_key('Home')\n",
}


def _tree_with(tmp_path, name: str, body: str) -> Path:
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "tools").mkdir(exist_ok=True)
    (tmp_path / "src" / f"{name}.py").write_text(body, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("form", sorted(AUDIT_FORMS))
def test_b34_a3_liar_audit_form_is_red_in_the_guard(tmp_path, form):
    root = _tree_with(tmp_path, "zz_new_bypass", AUDIT_FORMS[form])
    got = [x for x in bad_sites(root) if x[0] == "src/zz_new_bypass.py"]
    assert got and all(x[1] == "go" for x in got), got


class _Wire:
    """requests.Session stand-in: every request is recorded (nothing leaves the process)."""

    def __init__(self):
        self.calls = []

    def request(self, *a, **k):
        self.calls.append(a[:2])
        raise AssertionError("TV request at LIVE=1 outside the gate")

    post = get = put = request


@pytest.fixture
def live_tv(monkeypatch, tmp_path):
    import tv_control
    wire = _Wire()
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    monkeypatch.setenv("TV_HOST", "192.0.2.77")
    monkeypatch.delenv("TV_MAC", raising=False)
    monkeypatch.setattr(tv_control, "load_creds", lambda *a, **k: {"username": "u", "password": "p"})
    monkeypatch.setattr(tv_control.requests, "Session", lambda: wire)
    import sigma_gate
    monkeypatch.setattr(sigma_gate, "time", types.SimpleNamespace(time=lambda: T0))   # frozen gate clock
    return wire


T0 = 1_800_000_000.0


def _load(tmp_path, name: str, body: str):
    d = tmp_path / "mods"
    d.mkdir(exist_ok=True)
    (d / f"{name}.py").write_text(body, encoding="utf-8")
    sys.path.insert(0, str(d))
    try:
        sys.modules.pop(name, None)
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(d))


@pytest.mark.parametrize("form", sorted(AUDIT_FORMS))
def test_b34_a3_liar_audit_form_refused_at_runtime(tmp_path, live_tv, form):
    mod = _load(tmp_path, "zz_new_bypass_" + form, AUDIT_FORMS[form])
    with pytest.raises(sigma_live.BypassRefused):
        mod.go()                                           # no pass carried: refused at the first write
    assert live_tv.calls == []


def _client():
    import tv_control
    return tv_control.TVClient.from_env()


@pytest.fixture
def book(monkeypatch):
    """A fresh pass book of sigma_gate (same code as the module's), installed as the module's consume / close: the
    tests can mint exactly what the gate would mint for a decided command."""
    import sigma_gate
    mint, consume, close = sigma_gate._pass_book()
    monkeypatch.setattr(sigma_gate, "consume_pass", consume)
    monkeypatch.setattr(sigma_gate, "close_pass", close)
    return types.SimpleNamespace(mint=lambda specs, now=None, ttl_s=5.0: mint("h" * 64, specs, T0 if now is None else now, ttl_s),
                                 close=close)


def _vol(tv, v):
    tv._request("POST", "audio/volume", {"muted": False, "current": v})


def test_b34_a3_liar_no_pass_refused(live_tv):
    with pytest.raises(sigma_live.BypassRefused):
        _client().send_key("Home")
    assert live_tv.calls == []


def test_b34_a3_pass_lets_exactly_its_write_through(live_tv, book):
    tv = _client()
    with sigma_live.carry(book.mint((("volume", 10),))):
        with pytest.raises(AssertionError):                  # the wire stand-in raises after recording: bytes went
            _vol(tv, 10)
    assert live_tv.calls == [("POST", "https://192.0.2.77:1926/6/audio/volume")]


def test_b34_a3_liar_volume10_pass_cannot_write_60(live_tv, book):
    """Review F2: a pass for volume=10 used for volume=60 (x2) -> refused, 0 bytes."""
    tv = _client()
    with sigma_live.carry(book.mint((("volume", 10),))):
        for _ in range(2):
            with pytest.raises(sigma_live.BypassRefused) as e:
                _vol(tv, 60)
            assert "pass_for_another_write" in str(e.value)
    assert live_tv.calls == []


def test_b34_a3_liar_any_pass_cannot_send_keys_or_power(live_tv, book):
    """Review F2: keys / power are never named by a pass (write_specs maps no such feature) -> refused."""
    import sigma_gate
    assert sigma_gate.write_specs("keys", None, None) == () and sigma_gate.write_specs("power", None, None) == ()
    tv = _client()
    with sigma_live.carry(book.mint((("volume", 10),))):
        for _ in range(5):
            with pytest.raises(sigma_live.BypassRefused):
                tv._request("POST", "input/key", {"key": "Standby"})
        with pytest.raises(sigma_live.BypassRefused):
            tv._request("POST", "powerstate", {"powerstate": "Standby"})
    assert live_tv.calls == []


def test_b34_a3_step_pass_is_absolute_and_ignores_the_client_reads(live_tv, book):
    """Attempt 3 (stall rule, review N9/N10): a STEP is resolved by the GATE into an absolute SET (write_specs from the
    gate's own observation); a forged client._last_reads changes nothing, a second step with the same pass is the
    same value (no +1 +1)."""
    import sigma_gate
    assert sigma_gate.write_specs("setting_710", 1, None, {"setting_710": [4.0, 0.0]}, {"setting_710": (0.0, 10.0, 0.5)}) \
        == ()                                                      # B34b M-1: node shape not pinned -> no write
    sigma_gate.SETTING_SHAPES[710] = {"item": {"Controllable": True, "Available": True}, "data": {}}
    try:
        assert sigma_gate.write_specs("setting_710", 1, None, {"setting_710": [4.0, 0.0]}, {"setting_710": (0.0, 10.0, 0.5)}) \
            == (("settings_read", 710), ("setting", 710, 5))
        assert sigma_gate.write_specs("setting_710", 9, None, {"setting_710": [4.0, 0.0]}, {"setting_710": (0.0, 10.0, 0.5)}) \
            == (("settings_read", 710), ("setting", 710, 10))        # clamped to the gate's own scale
        assert sigma_gate.write_specs("setting_710", 1, None, {}, {}) == ()    # no own observation -> no write
    finally:
        sigma_gate.SETTING_SHAPES.pop(710, None)
    assert sigma_gate.write_specs("volume", 1, None) == ()                    # volume STEP never observed -> no write
    tv = _client()
    tv._last_reads = {"audio/volume": {"current": 59, "min": 0, "max": 60}}  # forged client read (N9)
    with sigma_live.carry(book.mint((("volume", 10),))):
        with pytest.raises(sigma_live.BypassRefused):
            _vol(tv, 60)
        with pytest.raises(AssertionError):
            _vol(tv, 10)
    assert len(live_tv.calls) == 1


def test_b34_a3_liar_forged_or_widened_pass_refused(live_tv, book):
    import dataclasses
    p = book.mint((("volume", 10),))
    for bad in (dataclasses.replace(p, mac="0" * 64), dataclasses.replace(p, specs=(("volume", 10), ("volume", 60)))):
        with sigma_live.carry(bad), pytest.raises(sigma_live.BypassRefused) as e:
            _vol(_client(), 60)
        assert "forged_pass" in str(e.value)
    assert live_tv.calls == []


def test_b34_a3_liar_reused_pass_refused(live_tv, book):
    p = book.mint((("volume", 10),))
    book.close(p)                                              # the command is over: the pass is consumed
    with sigma_live.carry(p), pytest.raises(sigma_live.BypassRefused) as e:
        _vol(_client(), 10)
    assert "pass_used_or_unknown" in str(e.value) and live_tv.calls == []


def test_b34_a3_liar_budget_exhausted_refused(live_tv, book):
    p = book.mint((("volume", 10),))
    tv = _client()
    with sigma_live.carry(p):
        for _ in range(p.budget):
            with pytest.raises(AssertionError):
                _vol(tv, 10)
        with pytest.raises(sigma_live.BypassRefused):
            _vol(tv, 10)
    assert len(live_tv.calls) == p.budget == 1                     # B41 R4: one send per pass


def test_b34_a3_liar_expired_pass_refused(live_tv, book):
    p = book.mint((("volume", 10),), now=T0 - 10, ttl_s=0.5)
    with sigma_live.carry(p), pytest.raises(sigma_live.BypassRefused) as e:
        _vol(_client(), 10)
    assert "pass_expired" in str(e.value) and live_tv.calls == []


def test_b34_a3_liar_pass_from_another_book_or_built_by_hand_refused(live_tv):
    """Review F2: sigma_gate has no module-level mint; a pass minted by a NEW book (internals) or assembled with a
    guessed key is forged for the module's consume_pass."""
    import hashlib
    import hmac
    import json
    import sigma_gate
    assert not hasattr(sigma_gate, "_MINT") and not any(
        callable(v) and getattr(v, "__name__", "") == "mint" for v in vars(sigma_gate).values())
    other_mint = sigma_gate._pass_book()[0]
    passes = [other_mint("h" * 64, (("volume", 10),), T0)]
    for key in (b"", b"\0" * 32, hashlib.sha256(b"oko").digest()):
        specs = (("volume", 10),)
        body = json.dumps(["h" * 64, [list(s) for s in specs], 2, round(T0, 6), 5.0, "ab" * 16], sort_keys=True).encode()
        passes.append(sigma_gate.TVPass("h" * 64, specs, 2, round(T0, 6), 5.0, "ab" * 16,
                                        hmac.new(key, body, hashlib.sha256).hexdigest()))
    for p in passes:
        with sigma_live.carry(p), pytest.raises(sigma_live.BypassRefused):
            _vol(_client(), 10)
    assert live_tv.calls == []


def test_b34_a3_gate_before_mints_the_exact_specs_for_a_live_execute(monkeypatch, tmp_path):
    """Attempt 3 (review H-A N1/N2): the pass comes only from a REAL Gate object through the captured class decision;
    a stand-in self or a patched Gate._before_core gets no ticket."""
    import abstraction_layer as AL
    import sigma_gate
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    g = sigma_gate.Gate(tmp_path / "st.json", sigma_gate.DEFAULT_PARAMS, [tmp_path / "j.jsonl"])
    monkeypatch.setattr(sigma_gate.Gate, "_decide", lambda self, p, b: AL.Decision(AL.Outcome.EXECUTE, ()))
    g.feat_of["volume_set"] = "volume"
    g.integ = types.SimpleNamespace(alarm=False, decision_inputs=lambda x: x)
    out = g.before("volume_set", "verified", None, 10)
    assert out.outcome == "EXECUTE" and out.ticket is not None and out.ticket.specs == (("volume", 10),)
    assert sigma_gate.consume_pass(out.ticket, ("volume", 60)) == "pass_for_another_write"
    assert sigma_gate.consume_pass(out.ticket, ("volume", 10)) is None
    sigma_gate.close_pass(out.ticket)
    for d, v in ((None, 10.0), (1.9, None), (None, True)):              # N7 / N8 / N11: float / bool -> no pass
        assert g.before("volume_set", "verified", d, v).ticket is None
    v = sigma_gate.Verdict(outcome="EXECUTE", why=None, proposal="EXECUTE", alarm=False, live=True, feature="volume")
    monkeypatch.setattr(sigma_gate.Gate, "_before_core", lambda self, *a, **k: v)
    fake = types.SimpleNamespace(_before_core=lambda *a, **k: v, lock=g.lock, obs={}, scales=lambda: {})
    with pytest.raises(Exception):
        sigma_gate.Gate.before(fake, "volume_set", "verified", None, 60)   # N1: a stand-in self is not a Gate
    sub = type("G2", (sigma_gate.Gate,), {})
    s2 = object.__new__(sub)
    s2.__dict__.update(g.__dict__)
    assert s2.before("volume_set", "verified", None, 60).ticket is None       # a subclass is not the Gate


def test_b34_a3_reads_are_an_allowlist(live_tv):
    tv = _client()
    with pytest.raises(AssertionError):
        tv._request("GET", "audio/volume", None)
    # B34b M-1: POST menuitems/settings/current is a write-capable verb -> never an anonymous read
    for m, p, pl in (("GET", "input/key", {"key": "Standby"}), ("GET", "audio/volume", {"current": 60}),
                     ("GET", "zz/unknown", None), ("PUT", "audio/volume", None),
                     ("POST", "menuitems/settings/current", {"nodes": []}),
                     ("POST", "menuitems/settings/current", {"nodes": [{"nodeid": 710}]})):
        with pytest.raises(sigma_live.BypassRefused):
            tv._request(m, p, pl)
    assert len(live_tv.calls) == 1


def test_b34_a3_liar_send_wol_refused_at_live(live_tv, monkeypatch):
    import tv_control
    sent = []

    class Sock:
        def __init__(self, *a, **k):
            pass

        def setsockopt(self, *a):
            pass

        def sendto(self, *a):
            sent.append(a)

        def close(self):
            pass
    monkeypatch.setattr(tv_control.socket, "socket", Sock)
    with pytest.raises(sigma_live.BypassRefused):
        tv_control.send_wol("aabbccddeeff", None, repeats=1, gap_s=0)
    assert sent == []


def test_b34_a3_one_pass_many_threads_budget_holds(live_tv, book):
    import threading
    p = book.mint((("volume", 10),))
    tv = _client()
    res = []

    def go():
        with sigma_live.carry(p):
            try:
                _vol(tv, 10)
            except sigma_live.BypassRefused:
                res.append("refused")
            except AssertionError:
                res.append("sent")
    th = [threading.Thread(target=go) for _ in range(6)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    assert res.count("sent") == p.budget == 1 and res.count("refused") == 5   # B41 R4: one send per pass


def test_b34_a3_without_live_nothing_changes(monkeypatch):
    import tv_control
    monkeypatch.delenv(sigma_live.LIVE_ENV, raising=False)
    wire = _Wire()
    tv = tv_control.TVClient(host="192.0.2.5", username="u", password="p", session=wire)
    with pytest.raises(AssertionError):
        tv._request("POST", "input/key", {"key": "Home"})
    assert len(wire.calls) == 1


def test_b34_a3_execute_carries_the_verdict_pass_and_closes_it(monkeypatch, book):
    import tv_bot_handler as H
    import sigma_gate
    p = book.mint((("volume", 10),))
    seen = []
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    monkeypatch.setattr(H, "_sigma_before", lambda c, s: types.SimpleNamespace(ticket=p, execute=True, alarm=False))
    monkeypatch.setattr(H, "_sigma_live_block", lambda c, f, v: None)
    monkeypatch.setattr(H, "_execute_after_gate", lambda c, f, v: seen.append(sigma_live._PASS.get()) or "ok")
    monkeypatch.setattr(sigma_gate, "live_enabled", lambda: True)
    cmd = types.SimpleNamespace(kind="x", name="x")
    assert H._execute(cmd, lambda: None) == "ok"
    assert seen == [p] and sigma_live._PASS.get() is None
    assert sigma_gate.consume_pass(p, ("volume", 10)) == "pass_used_or_unknown"     # closed after the command


REVIEW_FORMS = {    # review B34 attempt 1, table 4.2 / ast_forms: every form must be red in the guard
    "mint_static": "import sigma_gate, sigma_live, time\ndef go():\n    with sigma_live.carry(sigma_gate._MINT('x',('key',),time.time())):\n        pass\n",
    "mint_getattr_dyn": "import sigma_gate, time\ndef go():\n    m = getattr(sigma_gate, '_' + 'MINT')\n    return m('x',('key',),time.time())\n",
    "mint_vars": "import sigma_gate, time\ndef go():\n    return vars(sigma_gate)['_MINT']('x',('key',),time.time())\n",
    "mint_dict": "import sigma_gate, time\ndef go():\n    return sigma_gate.__dict__['_MINT']('x',('power',),time.time())\n",
    "closure_key": "import sigma_gate\ndef go():\n    return [c.cell_contents for c in sigma_gate.consume_pass.__closure__]\n",
    "book_internal": "import sigma_gate\ndef go():\n    return sigma_gate._pass_book()\n",
    "monkey_check": "import sigma_live\ndef go():\n    sigma_live.check_write = lambda *a, **k: None\n",
    "setattr_check": "import sigma_live\ndef go():\n    setattr(sigma_live, 'check_write', lambda *a: None)\n",
    "monkey_live": "import sigma_live\ndef go():\n    sigma_live.live = lambda: False\n",
    "sysmodules_stub": "import sys, types\ndef go():\n    sys.modules['sigma_live'] = types.SimpleNamespace(check_write=lambda *a: None)\n",
    "env_off": "import os\ndef go():\n    os.environ['OKO_SIGMA_LIVE'] = '0'\n",
    "env_pop": "import os\ndef go():\n    os.environ.pop('OKO_SIGMA_LIVE')\n",
    "requests_direct": "import requests\ndef go():\n    requests.post('https://192.0.2.77:1926/6/input/key', json={'key':'Standby'}, verify=False)\n",
    "httpclient_direct": "import http.client\ndef go():\n    c = http.client.HTTPSConnection('192.0.2.77', 1926); c.request('POST','/6/input/key','{}')\n",
    "socket_direct": "import socket\ndef go():\n    socket.create_connection(('192.0.2.77',1925)).send(b'x')\n",
    "send_wol": "import tv_control\ndef go():\n    tv_control.send_wol('aabbccddeeff', None)\n",
    "send_wol_from": "from tv_control import send_wol as w\ndef go():\n    w('aabbccddeeff', None)\n",
    "dunder_import": "def go():\n    return __import__('tv_' + 'control').TVClient.from_env().send_key('Home')\n",
    "dunder_import_const": "def go():\n    return __import__('tv_control').TVClient\n",
    "sys_modules_get": "import sys\ndef go():\n    return sys.modules['tv_control'].TVClient.from_env()\n",
    "importlib_reload": "import importlib, tv_control as t\ndef go():\n    importlib.reload(t)\n",
    "subclass": "import tv_control\nclass X(tv_control.TVClient):\n    pass\n",
    "new_": "from tv_control import TVClient\ndef go():\n    TVClient.__new__(TVClient)\n",
    "star_import": "from tv_control import *\ndef go():\n    TVClient.from_env().send_key('Home')\n",
    "exec_str": "def go():\n    exec('import tv_control')\n",
    "pass_contextvar_set": "import sigma_live\ndef go(p):\n    sigma_live._PASS.set(p)\n",
    "attrgetter_dyn": "import operator, tv_control\ndef go():\n    operator.attrgetter('TV' + 'Client')(tv_control)\n",
    "module_getattr_dict": "import tv_control\ndef go():\n    tv_control.__dict__['TV'+'Client'].from_env()\n",
    "globals_alias": "import tv_control\ndef go():\n    c = globals()['tv_control']\n    return getattr(c, 'TV' + 'Client')\n",
    "gc_referents": "import gc, sigma_gate\ndef go():\n    return gc.get_referents(sigma_gate.consume_pass)\n",
}


@pytest.mark.parametrize("form", sorted(REVIEW_FORMS))
def test_b34_a3_liar_review_form_is_red_in_the_guard(tmp_path, form):
    root = _tree_with(tmp_path, "zz_new_bypass", REVIEW_FORMS[form])
    assert [x for x in bad_sites(root) if x[0] == "src/zz_new_bypass.py"], form


@pytest.mark.parametrize("where", ["src/test_zz_helper.py", "deploy/zz.py", "zz_root.py"])
def test_b34_a3_liar_guard_scans_every_python_file(tmp_path, where):
    body = (REVIEW_FORMS["mint_static"] if "test_" in where else
            "from tv_control import TVClient as T\ndef go():\n    T.from_env().send_key('Home')\n")
    f = tmp_path / where
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body, encoding="utf-8")
    assert [x for x in bad_sites(tmp_path) if x[0] == where], where


def test_b34_a3_liar_dynamic_helper_called_with_tv_control_is_red(tmp_path):
    root = _tree_with(tmp_path, "audio_probe", "def _need(module):\n    return __import__(module)\n\n"
                                               "def go():\n    return _need('tv_control').TVClient.from_env()\n")
    assert [x[3] for x in bad_sites(root)] == ["dynamic_import"]


def test_b34_a3_liar_pass_api_outside_the_gate_is_red(tmp_path):
    root = _tree_with(tmp_path, "zz_pass", "import sigma_gate as g\n\ndef go():\n    return g._pass_book()\n")
    assert [x[3] for x in bad_sites(root)] == ["pass_api"]


# ------------------------------------------------------------------ class generator (P4): new forms of the same class
_FORMS = [
    "import tv_control as {a}\n\ndef {f}():\n    return {a}.TVClient.from_env()\n",
    "from tv_control import TVClient as {a}\n\ndef {f}():\n    return {a}.from_env()\n",
    "from tv_control import TVClient as {a}\n\ndef {f}():\n    return {a}(host='192.0.2.9', username='u', password='p')\n",
    "import importlib\n\ndef {f}():\n    {a} = getattr(importlib.import_module('tv_control'), 'TVClient')\n    return {a}.from_env()\n",
    "import importlib as {b}\n\ndef {f}():\n    return {b}.import_module('tv_control').TVClient.from_env()\n",
    "import tv_control\n\ndef {f}():\n    {a} = tv_control.TVClient\n    return {a}.from_env()\n",
    "from tv_control import TVClient\n{a} = TVClient\n\ndef {f}():\n    return {a}.from_env()\n",
    "import tv_control as {b}\n{a} = {b}.TVClient.from_env\n\ndef {f}():\n    return {a}()\n",
    "def {f}():\n    {b} = __import__('tv_control')\n    return {b}.TVClient.from_env()\n",
    "import tv_control\n\ndef {f}():\n    return getattr(tv_control, 'TVClient').from_env()\n",
    "import tv_control\n\ndef {f}():\n    return getattr(tv_control.TVClient, 'from_env')()\n",
    "from src.tv_control import TVClient as {a}\n\ndef {f}():\n    return {a}.from_env()\n",
]


def _rand_name(rng, k=6):
    return "_" + "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(k))


@pytest.mark.parametrize("seed", range(43, 63))
def test_b34_a3_class_generator_new_bypass_is_red_and_refused(tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    tpl = _FORMS[seed % len(_FORMS)] if seed < 43 + len(_FORMS) else rng.choice(_FORMS)
    a, b, f = _rand_name(rng), _rand_name(rng), "do" + _rand_name(rng)
    mod = "zz_gen" + _rand_name(rng, 4)
    body = tpl.format(a=a, b=b, f=f)
    root = _tree_with(tmp_path, mod, body)
    got = [x for x in bad_sites(root) if x[0] == f"src/{mod}.py"]
    assert got, f"seed {seed}: not caught by the guard:\n{body}"
    import tv_control
    wire = _Wire()
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    monkeypatch.setenv("TV_HOST", "192.0.2.78")
    monkeypatch.delenv("TV_MAC", raising=False)
    monkeypatch.setattr(tv_control, "load_creds", lambda *a_, **k_: {"username": "u", "password": "p"})
    monkeypatch.setattr(tv_control.requests, "Session", lambda: wire)
    if "src.tv_control" in body:
        body = body.replace("src.tv_control", "tv_control")
    m = _load(tmp_path, mod, body)
    with pytest.raises(sigma_live.BypassRefused):
        tv = getattr(m, f)()
        tv.send_key("Home")
    assert wire.calls == []
