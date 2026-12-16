"""B42 SX-1 / LOW-14 (audit B40) + П-9 / П-10 (RECON B40): the B40 ratchet counted only `except ...: pass`; the same
silence written as `...`, `return` / `return None`, `continue`, a tuple of exception types or `contextlib.suppress`
was invisible to it.

Class (rule 25): a broad exception that ends in nothing is silence in any spelling. This ratchet counts EVERY form:
a handler whose whole body is pass / ... / return / return None / continue and whose type is bare, Exception,
BaseException (also as module.Exception) or a tuple containing one of them; and every `with suppress(...)` /
`with contextlib.suppress(...)` naming one of them. Counted by AST in src/ and tools/ (tests, conftest excluded);
`# noqa` does not remove a place. The count may only go down; lowering it = editing BASE in the same block.
Operator 15.12 (Q5 = half): in B42 the ratchet + the two places on the confirmation path (П-9 shell_channel.dispatch,
П-10 _ShadowRun.call); the other places of the action contour are block B43."""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# EXEC on b42 (93791e8 + S0..S3 + П-9/П-10), 15.12: 55 places in all forms.
# B43 «Тишина» (Q2 = 1): the 25 action-contour places -> logged / answered, entries kept at 0: 30.
BASE = {"src/amb_music.py": 5, "src/av_compat.py": 1, "src/bind_layer.py": 1, "src/bot.py": 2, "src/daily_report.py": 1,
        "src/device_watch.py": 1, "src/doc_intake.py": 2, "src/hud_state.py": 1, "src/kpp.py": 0, "src/kpp_bot.py": 0,
        "src/oko/pipeline.py": 1, "src/oko_shell.py": 0, "src/ollama_probe.py": 2, "src/rebuild_index_bge_m3.py": 1,
        "src/receipts.py": 1, "src/router.py": 3, "src/sandbox_talk.py": 1, "src/shell_channel.py": 0,
        "src/sigma_live.py": 0, "src/tv_bot_handler.py": 0, "src/tv_commands.py": 0, "src/tv_nav.py": 0,
        "src/tv_probe.py": 0, "src/tv_snapshot.py": 0, "src/weakening_guard.py": 1, "tools/calibrate_sigma.py": 1,
        "tools/cam_target.py": 2, "tools/check_sigma_2e.py": 1, "tools/sigma_patterns.py": 1,
        "tools/sigma_shadow_stats.py": 1}
BASE_TOTAL = 30
BROAD = ("Exception", "BaseException")


def _broad(t) -> bool:
    if t is None:
        return True
    if isinstance(t, ast.Name) and t.id in BROAD:
        return True
    if isinstance(t, ast.Attribute) and t.attr in BROAD:
        return True
    if isinstance(t, ast.Tuple):
        return any(_broad(e) for e in t.elts)
    return False


def _silent_body(body) -> bool:
    if len(body) != 1:
        return False
    b = body[0]
    if isinstance(b, (ast.Pass, ast.Continue)):
        return True
    if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant) and b.value.value is Ellipsis:
        return True
    return isinstance(b, ast.Return) and (b.value is None or (isinstance(b.value, ast.Constant) and b.value.value is None))


def silent_places(tree: ast.AST) -> int:
    n = 0
    for x in ast.walk(tree):
        if isinstance(x, ast.ExceptHandler) and _silent_body(x.body) and _broad(x.type):
            n += 1
        if isinstance(x, (ast.With, ast.AsyncWith)):
            for it in x.items:
                c = it.context_expr
                name = getattr(c.func, "attr", None) or getattr(c.func, "id", None) if isinstance(c, ast.Call) else None
                if name == "suppress" and any(_broad(a) for a in c.args):
                    n += 1
    return n


def _is_test(p: Path) -> bool:
    return p.name.startswith("test_") or p.name.endswith("_test.py") or p.name == "conftest.py"


def count_tree(root: Path) -> dict:
    out = {}
    for sub in ("src", "tools"):
        for p in sorted((root / sub).rglob("*.py")):
            if _is_test(p):
                continue
            c = silent_places(ast.parse(p.read_text(encoding="utf-8-sig")))
            if c:
                out[p.relative_to(root).as_posix()] = c
    return out


def test_b42_silent_forms_base_is_consistent():
    assert sum(BASE.values()) == BASE_TOTAL


def test_b42_silent_forms_never_grow():
    now = count_tree(ROOT)
    grown = {k: (BASE.get(k, 0), v) for k, v in now.items() if v > BASE.get(k, 0)}
    assert grown == {}, f"silent handling grew (base, now): {grown}"


def test_b42_silent_forms_lowered_count_must_lower_the_base():
    now = count_tree(ROOT)
    stale = {k: (v, now.get(k, 0)) for k, v in BASE.items() if now.get(k, 0) < v}
    assert stale == {}, f"lower BASE for (base, now): {stale}"


@pytest.mark.parametrize("code,n", [
    ("try:\n    x()\nexcept Exception:\n    pass\n", 1),
    ("try:\n    x()\nexcept Exception:\n    ...\n", 1),                                   # LOW-14 forms
    ("def f():\n    try:\n        x()\n    except Exception:\n        return None\n", 1),
    ("def f():\n    try:\n        x()\n    except Exception:\n        return\n", 1),
    ("for i in y:\n    try:\n        x()\n    except BaseException:\n        continue\n", 1),
    ("try:\n    x()\nexcept (ValueError, Exception):\n    pass\n", 1),
    ("try:\n    x()\nexcept builtins.Exception:\n    pass\n", 1),
    ("import contextlib\nwith contextlib.suppress(Exception):\n    x()\n", 1),
    ("from contextlib import suppress\nwith suppress(OSError, BaseException):\n    x()\n", 1),
    ("try:\n    x()\nexcept:\n    pass\n", 1),
    ("try:\n    x()\nexcept OSError:\n    pass\n", 0),                                    # narrow: not counted
    ("from contextlib import suppress\nwith suppress(FileNotFoundError):\n    x()\n", 0),
    ("def f():\n    try:\n        x()\n    except Exception:\n        return False\n", 0),   # an answer, not silence
    ("try:\n    x()\nexcept Exception as e:\n    log(e)\n", 0),
])
def test_b42_silent_forms_counts_every_spelling(code, n):
    assert silent_places(ast.parse(code)) == n


def test_b42_silent_forms_liar_new_form_in_any_file_is_red(tmp_path):
    for sub in ("src", "tools"):
        (tmp_path / sub).mkdir()
    (tmp_path / "src" / "kpp.py").write_text("import contextlib\nwith contextlib.suppress(Exception):\n    a()\n"
                                             "try:\n    b()\nexcept Exception:\n    ...\n", encoding="utf-8")
    (tmp_path / "src" / "test_x.py").write_text("try:\n    a()\nexcept Exception:\n    pass\n", encoding="utf-8")
    now = count_tree(tmp_path)
    assert now == {"src/kpp.py": 2}
    assert {k: v for k, v in now.items() if v > BASE.get(k, 0)} == {"src/kpp.py": 2}


# ------------------------------------------------------------------ П-9: a failed binding is a refusal
def test_b42_p9_liar_confirmation_channel_not_bound_refuses_the_request(monkeypatch):
    import shell_channel
    import tv_bot_handler

    class Broken:
        def set(self, v):
            raise RuntimeError("context var broken")
    monkeypatch.setattr(tv_bot_handler, "CHANNEL", Broken())
    called = []

    async def text_handler(upd, ctx):
        called.append(upd)
    out = asyncio.run(shell_channel.dispatch(object(), 1, "сделай громче", {"text": text_handler}))
    assert called == [] and out and out[-1].startswith("Отказ: канал подтверждения окна не привязан")


def test_b42_p10_shadow_row_failure_is_logged_and_the_command_result_returned(caplog):
    import tv_bot_handler
    run = tv_bot_handler._ShadowRun.__new__(tv_bot_handler._ShadowRun)
    for k, v in (("sent", False), ("s_exp", None), ("feat", None), ("s_obs", None), ("s_raw", None), ("mismatch", False)):
        object.__setattr__(run, k, v)

    def boom(*a, **k):
        raise RuntimeError("journal down")
    object.__setattr__(run, "row", boom)
    caplog.set_level("WARNING", logger="oko.tv_bot")
    assert run.call("set_volume", lambda v: 7, (7,), {}) == 7
    assert any("[SHADOW]" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)
