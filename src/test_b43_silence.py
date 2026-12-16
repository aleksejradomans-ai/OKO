"""B43 «Тишина» (Q2 = 1, 15.12): no silent broad except in the action contour, in ANY spelling.

Class (rule 25): a broad exception (bare, Exception, BaseException, as a name, attribute or inside a tuple) whose
handler does nothing is silence. B42 counted a one-statement body; the B42 audit (SX-1a) showed three more spellings
it did not see: a string as the body, a body made only of no-op statements (`pass` + `pass`, `...` + `pass`), and
`suppress` imported under another name (`from contextlib import suppress as s`, `import contextlib as c`).
This counter sees all of them. The action contour (10 files) is held at 0 -- hard, not a ratchet; a file is added to
the contour, never removed. The rest of src/ + tools/ is a ratchet (may only go down; lowering = editing BASE)."""
from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONTOUR = ("src/kpp.py", "src/kpp_bot.py", "src/oko_shell.py", "src/shell_channel.py", "src/sigma_live.py",
           "src/tv_bot_handler.py", "src/tv_commands.py", "src/tv_nav.py", "src/tv_probe.py", "src/tv_snapshot.py")
BROAD = ("Exception", "BaseException")
# EXEC on b43 (7d867a0 + S1), 15.12: every form incl. SX-1a, outside the contour: 30 (no SX-1a
# spelling found outside the 25 places already counted).
BASE = {"src/amb_music.py": 5, "src/av_compat.py": 1, "src/bind_layer.py": 1, "src/bot.py": 2, "src/daily_report.py": 1,
        "src/device_watch.py": 1, "src/doc_intake.py": 2, "src/hud_state.py": 1, "src/oko/pipeline.py": 1,
        "src/ollama_probe.py": 2, "src/rebuild_index_bge_m3.py": 1, "src/receipts.py": 1, "src/router.py": 3,
        "src/sandbox_talk.py": 1, "src/weakening_guard.py": 1, "tools/calibrate_sigma.py": 1, "tools/cam_target.py": 2,
        "tools/check_sigma_2e.py": 1, "tools/sigma_patterns.py": 1, "tools/sigma_shadow_stats.py": 1}
BASE_TOTAL = 30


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


def _noop(b) -> bool:
    if isinstance(b, (ast.Pass, ast.Continue)):
        return True
    if isinstance(b, ast.Expr) and isinstance(b.value, ast.Constant):        # `...`, "ignored", 0
        return True
    return isinstance(b, ast.Return) and (b.value is None or (isinstance(b.value, ast.Constant) and b.value.value is None))


def _suppress_names(tree: ast.AST) -> tuple[set, set]:
    """(names bound to contextlib.suppress, names bound to the contextlib module)."""
    fn, mod = {"suppress"}, {"contextlib"}
    for x in ast.walk(tree):
        if isinstance(x, ast.ImportFrom) and x.module == "contextlib":
            for a in x.names:
                if a.name == "suppress":
                    fn.add(a.asname or a.name)
        elif isinstance(x, ast.Import):
            for a in x.names:
                if a.name == "contextlib":
                    mod.add(a.asname or a.name)
    return fn, mod


def silent_places(tree: ast.AST) -> list:
    """[(line, form)] of every silent place in the tree."""
    fn, mod = _suppress_names(tree)
    out = []
    for x in ast.walk(tree):
        if isinstance(x, ast.ExceptHandler) and _broad(x.type) and x.body and all(_noop(b) for b in x.body):
            out.append((x.lineno, "except"))
        if isinstance(x, (ast.With, ast.AsyncWith)):
            for it in x.items:
                c = it.context_expr
                if not isinstance(c, ast.Call) or not any(_broad(a) for a in c.args):
                    continue
                f = c.func
                if (isinstance(f, ast.Name) and f.id in fn) or (isinstance(f, ast.Attribute) and f.attr == "suppress"
                                                                 and isinstance(f.value, ast.Name) and f.value.id in mod):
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


# ------------------------------------------------------------------ the contour is 0, the rest only goes down
def test_b43_action_contour_has_no_silence_in_any_form():
    now = count_tree(ROOT)
    found = {k: v for k, v in now.items() if k in CONTOUR}
    assert found == {}, f"silence in the action contour (file: [(line, form)]): {found}"


def test_b43_contour_files_exist():
    missing = [c for c in CONTOUR if not (ROOT / c).is_file()]
    assert missing == [], f"contour file gone (rename -> update CONTOUR, never drop): {missing}"


def test_b43_base_is_consistent():
    assert sum(BASE.values()) == BASE_TOTAL
    assert not set(BASE) & set(CONTOUR)


def test_b43_outside_contour_never_grows():
    now = {k: len(v) for k, v in count_tree(ROOT).items() if k not in CONTOUR}
    grown = {k: (BASE.get(k, 0), v) for k, v in now.items() if v > BASE.get(k, 0)}
    assert grown == {}, f"silent handling grew (base, now): {grown}"


def test_b43_outside_contour_lowered_count_must_lower_the_base():
    now = {k: len(v) for k, v in count_tree(ROOT).items() if k not in CONTOUR}
    stale = {k: (v, now.get(k, 0)) for k, v in BASE.items() if now.get(k, 0) < v}
    assert stale == {}, f"lower BASE for (base, now): {stale}"


# ------------------------------------------------------------------ q1: every spelling (B42 forms + SX-1a)
@pytest.mark.parametrize("code,n", [
    ("try:\n    x()\nexcept Exception:\n    pass\n", 1),
    ("try:\n    x()\nexcept Exception:\n    ...\n", 1),
    ("def f():\n    try:\n        x()\n    except Exception:\n        return None\n", 1),
    ("for i in y:\n    try:\n        x()\n    except BaseException:\n        continue\n", 1),
    ("try:\n    x()\nexcept (ValueError, Exception):\n    pass\n", 1),
    ("try:\n    x()\nexcept builtins.Exception:\n    pass\n", 1),
    ("try:\n    x()\nexcept:\n    pass\n", 1),
    ("import contextlib\nwith contextlib.suppress(Exception):\n    x()\n", 1),
    ("from contextlib import suppress\nwith suppress(OSError, BaseException):\n    x()\n", 1),
    # SX-1a (audit B42): the three spellings B42 did not see
    ("try:\n    x()\nexcept Exception:\n    \"ignored\"\n", 1),
    ("try:\n    x()\nexcept Exception:\n    pass\n    pass\n", 1),
    ("try:\n    x()\nexcept Exception:\n    ...\n    pass\n", 1),
    ("from contextlib import suppress as s\nwith s(Exception):\n    x()\n", 1),
    ("import contextlib as c\nwith c.suppress(Exception):\n    x()\n", 1),
    # not silence
    ("try:\n    x()\nexcept OSError:\n    pass\n", 0),
    ("from contextlib import suppress as s\nwith s(FileNotFoundError):\n    x()\n", 0),
    ("def f():\n    try:\n        x()\n    except Exception:\n        return False\n", 0),
    ("try:\n    x()\nexcept Exception as e:\n    log(e)\n", 0),
    ("try:\n    x()\nexcept Exception:\n    log()\n    pass\n", 0),
])
def test_b43_counter_sees_every_spelling(code, n):
    assert len(silent_places(ast.parse(code))) == n


def test_b43_liar_sx1a_form_in_a_contour_file_is_red(tmp_path):
    for sub in ("src", "tools"):
        (tmp_path / sub).mkdir()
    (tmp_path / "src" / "tv_nav.py").write_text(
        "import contextlib as c\nfrom contextlib import suppress as s\n"
        "with c.suppress(Exception):\n    a()\nwith s(BaseException):\n    a()\n"
        "try:\n    b()\nexcept Exception:\n    'ignored'\ntry:\n    b()\nexcept Exception:\n    pass\n    pass\n",
        encoding="utf-8")
    (tmp_path / "src" / "test_x.py").write_text("try:\n    a()\nexcept Exception:\n    pass\n", encoding="utf-8")
    now = count_tree(tmp_path)
    assert list(now) == ["src/tv_nav.py"] and len(now["src/tv_nav.py"]) == 4
    assert {k for k in now if k in CONTOUR} == {"src/tv_nav.py"}


# ------------------------------------------------------------------ q3: a place now says what happened
def test_b43_q3_sigma_live_telemetry_failure_is_logged(monkeypatch, caplog):
    import sys
    import sigma_live

    class Boom:
        def record(self, *a, **k):
            raise RuntimeError("down")
    monkeypatch.setenv(sigma_live.LIVE_ENV, "1")
    monkeypatch.setitem(sys.modules, "layer_events", Boom())
    with caplog.at_level(logging.WARNING, logger="oko.sigma_live"):
        text = sigma_live.refusal("tv.x")
    assert text and "tv.x" in text
    assert any("SIGMA_HALT not recorded" in r.getMessage() for r in caplog.records)


def test_b43_q3_tv_status_says_activity_unavailable(monkeypatch):
    import tv_commands

    class TV:
        def get_current_activity(self):
            raise OSError("no route")
    monkeypatch.setattr(tv_commands, "_vol", lambda tv: 10)
    monkeypatch.setattr(tv_commands, "_amb_power", lambda tv: "on")
    monkeypatch.setattr(tv_commands, "_amb_style", lambda tv: "x")
    assert "активность недоступна" in tv_commands._status(TV())


def test_b43_q3_kpp_bot_refusal_reaches_the_owner_when_edit_fails(caplog):
    import kpp_bot

    sent = []

    class M:
        async def edit_text(self, t):
            raise RuntimeError("message gone")

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.append((chat_id, text))
            return object()
    with caplog.at_level(logging.ERROR, logger="oko.kpp"):
        ok = asyncio.run(kpp_bot._refuse_card(Bot(), M(), 42))
    assert ok is True and sent and sent[0][0] == 42 and sent[0][1].startswith("отказ: internal")
    assert any("card refusal edit failed" in r.getMessage() for r in caplog.records)


def test_b43_q3_kpp_bot_refusal_by_edit_sends_nothing_else():
    import kpp_bot

    sent, edited = [], []

    class M:
        async def edit_text(self, t):
            edited.append(t)

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.append(text)
    assert asyncio.run(kpp_bot._refuse_card(Bot(), M(), 42)) is True
    assert edited == ["отказ: internal"] and sent == []


def test_b43_q3_kpp_bot_refusal_reports_false_when_owner_cannot_be_told():
    import kpp_bot

    class M:
        async def edit_text(self, t):
            raise RuntimeError("gone")

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            raise RuntimeError("network")
    assert asyncio.run(kpp_bot._refuse_card(Bot(), M(), 42)) is False
