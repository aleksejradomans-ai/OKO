"""B40 ratchet (Operator rule 12.12 19:12): in the action contour (TV, Sigma, KPP, shell) a silent
`except Exception: pass` is forbidden -- explicit log + refusal. B42 replaces the 25 places of the contour; until then
this test only lets the number go DOWN. Counted by AST in src/ and tools/ (tests and conftest excluded): a handler
whose whole body is `pass` and whose type is bare, `Exception` or `BaseException`. A `# noqa` comment does NOT remove a
place from the count (RECON §2: noqa must not become a loophole). Lowering a count = edit BASE in the same block."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONTOUR = ("src/kpp.py", "src/kpp_bot.py", "src/oko_shell.py", "src/shell_channel.py", "src/sigma_live.py",
           "src/tv_bot_handler.py", "src/tv_commands.py", "src/tv_nav.py", "src/tv_probe.py", "src/tv_snapshot.py")
# EXEC on 4fc448a (B39): 43 places, 25 of them in the action contour. B42 (П-9 shell_channel.dispatch, П-10
# _ShadowRun.call x3 -> logged): 39 / 21. B43 «Тишина» (Q2 = 1): action contour = 0, entries kept at 0: 18 / 0. The full form count (any silent body, tuples, suppress) is test_b42_silent_forms.
BASE = {"src/amb_music.py": 5, "src/av_compat.py": 1, "src/bot.py": 2, "src/hud_state.py": 1, "src/kpp.py": 0,
        "src/kpp_bot.py": 0, "src/oko_shell.py": 0, "src/router.py": 2, "src/sandbox_talk.py": 1,
        "src/shell_channel.py": 0, "src/sigma_live.py": 0, "src/tv_bot_handler.py": 0, "src/tv_commands.py": 0,
        "src/tv_nav.py": 0, "src/tv_probe.py": 0, "src/tv_snapshot.py": 0, "tools/calibrate_sigma.py": 1,
        "tools/cam_target.py": 2, "tools/check_sigma_2e.py": 1, "tools/sigma_patterns.py": 1,
        "tools/sigma_shadow_stats.py": 1}
BASE_TOTAL, BASE_CONTOUR = 18, 0


def silent_handlers(tree: ast.AST) -> int:
    n = 0
    for h in ast.walk(tree):
        if isinstance(h, ast.ExceptHandler) and len(h.body) == 1 and isinstance(h.body[0], ast.Pass):
            t = h.type
            if t is None or (isinstance(t, ast.Name) and t.id in ("Exception", "BaseException")):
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
            c = silent_handlers(ast.parse(p.read_text(encoding="utf-8-sig")))
            if c:
                out[p.relative_to(root).as_posix()] = c
    return out


def test_b40_ratchet_base_is_consistent():
    assert sum(BASE.values()) == BASE_TOTAL
    assert sum(v for k, v in BASE.items() if k in CONTOUR) == BASE_CONTOUR
    assert set(CONTOUR) <= set(BASE)


def test_b40_ratchet_silent_except_never_grows():
    now = count_tree(ROOT)
    grown = {k: (BASE.get(k, 0), v) for k, v in now.items() if v > BASE.get(k, 0)}
    assert grown == {}, f"silent except grew (base, now): {grown}"


def test_b40_ratchet_lowered_count_must_lower_the_base():
    """A place removed without editing BASE leaves a stale allowance someone could spend again -> red."""
    now = count_tree(ROOT)
    stale = {k: (v, now.get(k, 0)) for k, v in BASE.items() if now.get(k, 0) < v}
    assert stale == {}, f"lower BASE for (base, now): {stale}"


@pytest.mark.parametrize("code,n", [
    ("try:\n    x()\nexcept Exception:\n    pass\n", 1),
    ("try:\n    x()\nexcept:\n    pass\n", 1),
    ("try:\n    x()\nexcept BaseException:  # noqa: BLE001 -- reason\n    pass\n", 1),
    ("try:\n    x()\nexcept OSError:\n    pass\n", 0),
    ("try:\n    x()\nexcept Exception:\n    log()\n", 0),
    ("try:\n    x()\nexcept Exception:\n    pass\n    y()\n", 0),
])
def test_b40_ratchet_counts_the_right_handlers(code, n):
    assert silent_handlers(ast.parse(code)) == n


def test_b40_ratchet_liar_new_silent_except_in_the_contour_is_red(tmp_path):
    for sub in ("src", "tools"):
        (tmp_path / sub).mkdir()
    (tmp_path / "src" / "kpp.py").write_text("try:\n    a()\nexcept Exception:\n    pass\n" * 2, encoding="utf-8")
    (tmp_path / "src" / "test_x.py").write_text("try:\n    a()\nexcept Exception:\n    pass\n", encoding="utf-8")
    now = count_tree(tmp_path)
    assert now == {"src/kpp.py": 2}
    assert {k: v for k, v in now.items() if v > BASE.get(k, 0)} == {"src/kpp.py": 2}
