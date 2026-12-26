"""B44 S1-a (audit B43, LOW): the B43 counter knew a LIST of silent spellings; the audit wrote nine more it did not see
(`break` as the body, the exception under an alias `E = Exception`, `suppress` stored in a name, called with a star or
through `ExitStack.enter_context`), and three mutants of the action contour survived: X04 (the ERR row of the tv_probe
Back reset deleted, the log kept), X05 (the ERROR on a failed microphone close replaced by `_ = e`), X06 (the
tv_snapshot measure: `except Exception: break`). The main catch of `Kpp.launch` gave RED internal without a log line.

Class (rule 25): silence is a PROPERTY, not a spelling. Invariant: a broad handler (bare, Exception, BaseException,
under any alias, inside a tuple) must leave an observable outcome -- raise, return a value, call something (log,
report row, record, reply), bind a result, define a fallback; a body with none of them is silent in any spelling.
Every call of contextlib.suppress (under any name, stored, starred, via ExitStack) with a broad or unknown (starred)
type is silent. The action contour is 0; the rest of src/ + tools/ is a ratchet. Behaviour liars: the places whose
mutants survived (X04) and `Kpp.launch` (log + explicit result) are run, not only read.
Honest limit: the property sees a handler that leaves NOTHING; a place that keeps one of two outcomes (X04: the log
stays, the report row goes) is caught only where a behaviour liar runs it -- B43 q3 (3 places) + this file (2).
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from test_b35_kpp import (  # noqa: F401 -- fixtures reused (env + autouse guards)
    OWNER, _b36_talk_judge_passthrough, b35_no_machine_zone, card, env, make_block, press, write_request,
)
from test_b38_kpp_whitelist import Dropper, _k, _pressed
from test_b43_silence import CONTOUR

ROOT = Path(__file__).resolve().parent.parent
BROAD = ("Exception", "BaseException")
# EXEC on b44 part 2 (21856aa + B44-1 + P-1k + C02/C03), 18.12: the property counter outside the contour.
BASE = {"src/amb_music.py": 5, "src/av_compat.py": 1, "src/bind_layer.py": 1, "src/bot.py": 2, "src/daily_report.py": 1,
        "src/device_watch.py": 1, "src/doc_intake.py": 2, "src/hud_state.py": 1, "src/oko/pipeline.py": 1,
        "src/ollama_probe.py": 2, "src/rebuild_index_bge_m3.py": 1, "src/receipts.py": 1, "src/router.py": 3,
        "src/sandbox_talk.py": 1, "src/weakening_guard.py": 1, "tools/calibrate_sigma.py": 1, "tools/cam_target.py": 2,
        "tools/check_sigma_2e.py": 1, "tools/sigma_patterns.py": 1, "tools/sigma_shadow_stats.py": 1}
BASE_TOTAL = 30


class _Names:
    """Aliases of a module: names bound to a broad exception type, to contextlib.suppress, to the contextlib module."""

    def __init__(self, tree: ast.AST):
        self.broad, self.supp, self.mod = set(BROAD), {"suppress"}, {"contextlib"}
        for x in ast.walk(tree):
            if isinstance(x, ast.ImportFrom) and x.module in ("contextlib", "builtins"):
                for a in x.names:
                    if x.module == "contextlib" and a.name == "suppress":
                        self.supp.add(a.asname or a.name)
                    if x.module == "builtins" and a.name in BROAD:
                        self.broad.add(a.asname or a.name)
            elif isinstance(x, ast.Import):
                for a in x.names:
                    if a.name == "contextlib":
                        self.mod.add(a.asname or a.name)
        changed = True
        while changed:                                   # E = Exception; F = (ValueError, E); s = suppress ...
            changed = False
            for x in ast.walk(tree):
                if isinstance(x, ast.Assign) and all(isinstance(t, ast.Name) for t in x.targets):
                    names = {t.id for t in x.targets}
                    if self.is_broad(x.value) and not names <= self.broad:
                        self.broad |= names
                        changed = True
                    if self.is_mod(x.value) and not names <= self.mod:            # c = __import__('contextlib')
                        self.mod |= names
                        changed = True
                    if self.is_suppress(x.value) and not names <= self.supp:
                        self.supp |= names
                        changed = True

    def is_mod(self, m) -> bool:
        """The contextlib module by a name, or loaded in place: __import__('contextlib'), import_module('contextlib')
        (B46, B44b-2). A module name computed at run time stays unseen."""
        if isinstance(m, ast.Name):
            return m.id in self.mod
        if not (isinstance(m, ast.Call) and m.args and isinstance(m.args[0], ast.Constant) and m.args[0].value == "contextlib"):
            return False
        name = m.func.id if isinstance(m.func, ast.Name) else getattr(m.func, "attr", "")
        return name in ("__import__", "import_module")

    def is_broad(self, t) -> bool:
        if t is None:
            return True
        if isinstance(t, ast.Name):
            return t.id in self.broad
        if isinstance(t, ast.Attribute):
            return t.attr in BROAD
        if isinstance(t, ast.Tuple):
            return any(self.is_broad(e) for e in t.elts)
        return False

    def is_suppress(self, f) -> bool:
        if isinstance(f, ast.Name):
            return f.id in self.supp
        return isinstance(f, ast.Attribute) and f.attr == "suppress" and self.is_mod(f.value)


def _outcome(s, exc: str | None) -> bool:
    """True if the statement leaves something observable behind."""
    if isinstance(s, (ast.Raise, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return True
    if isinstance(s, ast.Return):
        return not (s.value is None or (isinstance(s.value, ast.Constant) and s.value.value is None))
    if isinstance(s, ast.Expr):
        return any(isinstance(n, (ast.Call, ast.Await, ast.Yield, ast.YieldFrom)) for n in ast.walk(s.value))
    if isinstance(s, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        targets = s.targets if isinstance(s, ast.Assign) else [s.target]
        names = [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]
        only_throwaway = names and all(n == "_" for n in names) and all(isinstance(t, ast.Name) for t in targets)
        if only_throwaway:
            return False
        if isinstance(s.value, ast.Name) and s.value.id == exc and all(isinstance(t, ast.Name) for t in targets):
            return any(t.id in _LOADS for t in targets)   # `exc = e` read later is a result; `y = e` never read is not
        return True
    if isinstance(s, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)):
        inner = [n for n in ast.iter_child_nodes(s) if isinstance(n, ast.stmt)]
        test = getattr(s, "test", None) or getattr(s, "iter", None)
        return any(_outcome(n, exc) for n in inner) or (
            test is not None and any(isinstance(n, ast.Call) for n in ast.walk(test)))
    return False                                          # pass, break, continue, `...`, a string, del, global


_LOADS: set = set()


def silent_places(tree: ast.AST) -> list:
    nm = _Names(tree)
    _LOADS.clear()
    _LOADS.update(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load))
    out = []
    for x in ast.walk(tree):
        if isinstance(x, ast.ExceptHandler) and nm.is_broad(x.type) and not any(_outcome(b, x.name) for b in x.body):
            out.append((x.lineno, "except"))
        if isinstance(x, ast.Call) and nm.is_suppress(x.func) and (
                any(isinstance(a, ast.Starred) for a in x.args) or any(nm.is_broad(a) for a in x.args)):
            out.append((x.lineno, "suppress"))
    return out


def _is_test(p: Path) -> bool:
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"


def count_tree(root: Path) -> dict:
    out = {}
    for sub in ("src", "tools"):
        for p in sorted((root / sub).rglob("*.py")):
            if _is_test(p):
                continue
            places = silent_places(ast.parse(p.read_text(encoding="utf-8-sig")))
            if places:
                out[p.relative_to(root).as_posix()] = places
    return out


# ------------------------------------------------------------------ the property on the tree
def test_b44_s1a_action_contour_has_no_silent_handler_by_property():
    found = {k: v for k, v in count_tree(ROOT).items() if k in CONTOUR}
    assert found == {}, f"silent handler in the action contour (file: [(line, form)]): {found}"


def test_b44_s1a_base_is_consistent():
    assert sum(BASE.values()) == BASE_TOTAL and not set(BASE) & set(CONTOUR)


def test_b44_s1a_outside_contour_never_grows_and_lowering_lowers_the_base():
    now = {k: len(v) for k, v in count_tree(ROOT).items() if k not in CONTOUR}
    assert {k: (BASE.get(k, 0), v) for k, v in now.items() if v != BASE.get(k, 0)} == {}


# ------------------------------------------------------------------ the nine spellings of the audit + more
@pytest.mark.parametrize("code", [
    "for i in y:\n    try:\n        x()\n    except Exception:\n        break\n",                    # break
    "E = Exception\ntry:\n    x()\nexcept E:\n    pass\n",                                           # alias
    "E = Exception\nF = (ValueError, E)\ntry:\n    x()\nexcept F:\n    pass\n",                      # alias of alias
    "from builtins import Exception as E\ntry:\n    x()\nexcept E:\n    pass\n",
    "from contextlib import suppress\ns = suppress(Exception)\nwith s:\n    x()\n",                  # stored
    "import contextlib\nerrs = (Exception,)\nwith contextlib.suppress(*errs):\n    x()\n",           # star
    "import contextlib\nwith contextlib.ExitStack() as st:\n    st.enter_context(contextlib.suppress(Exception))\n",
    "from contextlib import suppress\nq = suppress\nwith q(BaseException):\n    x()\n",              # function alias
    "try:\n    x()\nexcept Exception as e:\n    _ = e\n",                                             # X05 form
    "try:\n    x()\nexcept Exception as e:\n    y = e\n",
    "try:\n    x()\nexcept Exception:\n    del z\n",
    "try:\n    x()\nexcept Exception:\n    if True:\n        pass\n",
    "try:\n    x()\nexcept Exception:\n    'ignored'\n    pass\n    ...\n",
])
def test_b44_s1a_liar_every_silent_spelling_is_one_place(code):
    assert len(silent_places(ast.parse(code))) == 1, code


@pytest.mark.parametrize("code", [
    "try:\n    x()\nexcept Exception as e:\n    log.warning('x %s', e)\n",
    "try:\n    x()\nexcept Exception:\n    raise\n",
    "def f():\n    try:\n        x()\n    except Exception:\n        return False\n",
    "try:\n    x()\nexcept Exception as e:\n    rows.append(('k', 'ERR', type(e).__name__))\n",
    "try:\n    x()\nexcept Exception:\n    result, code = 'RED', 'internal'\n",
    "try:\n    x()\nexcept Exception as e:\n    self.err = e\n",
    "exc = None\ntry:\n    x()\nexcept Exception as e:\n    exc = e\nstatus(exc)\n",                     # onvif_ro form
    "try:\n    x()\nexcept OSError:\n    pass\n",                                                     # narrow
    "from contextlib import suppress\nwith suppress(FileNotFoundError):\n    x()\n",
])
def test_b44_s1a_counterweight_observable_outcomes_are_not_silence(code):
    assert silent_places(ast.parse(code)) == [], code


# ------------------------------------------------------------------ the surviving mutants of the audit
def _contour_mutant(rel: str, old: str, new: str) -> list:
    src = (ROOT / rel).read_text(encoding="utf-8")
    assert src.count(old) == 1, (rel, old)
    return silent_places(ast.parse(src.replace(old, new)))


def test_b44_s1a_liar_x05_microphone_close_error_replaced_by_throwaway_is_found():
    old = ('_log.error("[SHELL] recorder cancel failed on shutdown (stream %s): %s",\n'
           '                           "still open" if shell.rec.active else "released", type(e).__name__)')
    assert _contour_mutant("src/oko_shell.py", old, "_ = e") != []


def test_b44_s1a_liar_x06_measure_sample_break_is_found():
    old = '_log.warning("[TV_SNAPSHOT] measure sample failed: %s", type(e).__name__)'
    assert _contour_mutant("src/tv_snapshot.py", old, "break") != []


class _Resp:
    status_code, text = 200, "{}"


class _Session:
    def __init__(self):
        self.keys = []

    def post(self, url, json=None, **kw):
        self.keys.append(json["key"])
        if json["key"] == "Back":
            raise ConnectionError("tv gone")
        return _Resp()


def test_b44_s1a_liar_x04_back_reset_failure_is_logged_and_reported_as_err_row(monkeypatch, caplog):
    import tv_probe
    monkeypatch.setattr(tv_probe, "KEY_GROUPS", [("A", ["Home"]), ("B", ["Home"])])
    monkeypatch.setattr(tv_probe.time, "sleep", lambda s: None)
    with caplog.at_level(logging.WARNING):
        rows = tv_probe.probe_keys_all("tv", 1926, None, _Session(), include_standby=False, delay=0)
    errs = [r for r in rows if r[0] == "key Back (between groups)"]
    assert errs and all(r[1] == "ERR" and r[2] == "ConnectionError" for r in errs)        # X04: the row stays
    assert any("Back between groups failed" in r.getMessage() for r in caplog.records)


def test_b44_s1a_liar_kpp_launch_catch_logs_the_cause_and_stays_red(env, caplog):
    def act(script, cwd):
        raise RuntimeError("launcher exploded")
    k = _k(env, Dropper(act))
    d = _pressed(env, k=k)
    with caplog.at_level(logging.ERROR, logger="oko.kpp"):
        r = k.launch(d)
    assert r["result"] == "RED" and r["code"] == "internal", r
    recs = [x for x in caplog.records if "launch failed" in x.getMessage()]
    assert recs and recs[0].exc_info and "launcher exploded" in str(recs[0].exc_info[1])
