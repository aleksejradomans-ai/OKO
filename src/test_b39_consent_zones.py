"""B39 C-B1 / LOW-9 (audit B38). No blind package signature: the ordinary card shows for every line the kind, the path,
the reason and the version prefix; red-zone lines (guarded_change, .github/, guard / workflow / consent modules) never
ride in `/consent all` -- they have their own package `/consent red` whose card shows every line in full. Liars: a red
line signed by the ordinary answer, a card without kind / reason / version, a red card that hides the key, a code of
one zone used for the other, seals written line by line."""
from __future__ import annotations

import pytest

import consent_bot as cb
import consent_handler as ch
import consent_sig as sg
from test_b34_attempt3 import SECRET

V = "d" * 32
RED_WF = "guarded_change:.github/workflows/pytest.yml::<module>@" + "1" * 32
RED_GUARD = "map_import_changed:src/workflow_guard.py::<module>@" + "2" * 32
ORD_KPP = "map_import_changed:src/kpp.py::<module>@" + "3" * 32
ORD_TEST = "test_body_changed:src/test_x.py::test_y@" + "4" * 32
LONG = "B39 a reason that is clearly longer than eighty characters so the ordinary card has to cut it with an ellipsis"


def _env(tmp_path, lines=None):
    key = tmp_path / "secrets" / "consent_ed25519"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(SECRET.hex() + "\n", encoding="ascii", newline="")
    q = tmp_path / "pending"
    q.mkdir(exist_ok=True)
    lines = lines or [f"b39_wf | {RED_WF} | guard step without --key-anchor | 2026-12-12 | {V}",
                      f"b39_guard | {RED_GUARD} | PINS change | 2026-12-12 | {V}",
                      f"b39_kpp | {ORD_KPP} | {LONG} | 2026-12-12 | {V}",
                      f"b39_test | {ORD_TEST} | ordinary test change | 2026-12-12 | {V}"]
    (q / "questions_B39.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    env = dict(secret_path=key, db=tmp_path / "c.db", pending_dir=q, questions_dir=q)
    cb.telegram_command(["key", ch.fingerprint(sg.public_key(SECRET)), "1"], is_host=True, channel="telegram", **env)
    return env


def _cmd(env, *a):
    return cb.telegram_command(list(a), is_host=True, channel="telegram", **env)


def _code(env, zone):
    return cb.open_batch(ch.read_questions(env["questions_dir"]), env["pending_dir"], zone)[2]


def _sealed(env):
    p = ch.pending_path(env["pending_dir"], "B39")
    return {ln.split(" | ")[0] for ln in p.read_text(encoding="utf-8").splitlines()} if p.exists() else set()


@pytest.mark.parametrize("key,red", [(RED_WF, True), (RED_GUARD, True), (ORD_KPP, False), (ORD_TEST, False),
                                     ("guarded_change:src/kpp.py::<module>@" + "5" * 32, True),
                                     ("removed_test:.github/known_skips.txt::x@" + "6" * 32, True),
                                     ("map_import_changed:src/consent_handler.py::<module>@" + "7" * 32, True)])
def test_b39_cb1_red_zone_classification(key, red):
    assert cb.is_red(key) is red


def test_b39_cb1_ordinary_card_shows_kind_path_reason_and_version(tmp_path):
    env = _env(tmp_path)
    out = _cmd(env, "all")
    assert "map_import_changed src/kpp.py" in out and "test_body_changed src/test_x.py" in out
    assert "ordinary test change" in out and LONG[:79] + "…" in out and LONG not in out
    assert out.count("v" + V[:8]) == 2 and _code(env, "all") in out
    assert "Красная зона (2)" in out and "/consent red" in out
    assert RED_WF not in out and ".github/workflows/pytest.yml" not in out


def test_b39_cb1_liar_ordinary_answer_never_seals_a_red_line(tmp_path):
    env = _env(tmp_path)
    assert "подписан целиком" in _cmd(env, "all", _code(env, "all"), "1")
    assert _sealed(env) == {ORD_KPP, ORD_TEST}
    assert "нечего" in _cmd(env, "all", _code(env, "red") or "0" * 16, "1")


def test_b39_cb1_red_card_shows_every_line_in_full(tmp_path):
    env = _env(tmp_path)
    out = _cmd(env, "red")
    for key in (RED_WF, RED_GUARD):
        assert f"ключ: {key}" in out
    assert "guard step without --key-anchor" in out and "PINS change" in out and out.count(V) == 2
    assert "2026-12-12" in out and _code(env, "red") in out and ORD_KPP not in out


def test_b39_cb1_red_package_seals_only_red_lines(tmp_path):
    env = _env(tmp_path)
    assert "красная зона" in _cmd(env, "red", _code(env, "red"), "1")
    assert _sealed(env) == {RED_WF, RED_GUARD}


@pytest.mark.parametrize("own,other", [("all", "red"), ("red", "all")])
def test_b39_cb1_liar_code_of_one_zone_does_not_open_the_other(tmp_path, own, other):
    env = _env(tmp_path)
    out = _cmd(env, other, _code(env, own), "1")
    assert "Ничего не подписано" in out and _sealed(env) == set()


def test_b39_cb1_red_set_changed_after_the_card_signs_nothing(tmp_path):
    env = _env(tmp_path)
    m = _code(env, "red")
    _env(tmp_path, [f"b39_wf | {RED_WF} | guard step WITH an extra exception | 2026-12-12 | {V}",
                    f"b39_guard | {RED_GUARD} | PINS change | 2026-12-12 | {V}"])
    assert "Ничего не подписано" in _cmd(env, "red", m, "1") and _sealed(env) == set()


def test_b39_low9_seals_of_a_package_are_written_in_one_write(tmp_path, monkeypatch):
    env = _env(tmp_path)
    calls = []
    real = ch._append_seals
    monkeypatch.setattr(ch, "_append_seals", lambda d, b, seals: (calls.append(len(seals)), real(d, b, seals)))
    _cmd(env, "all", _code(env, "all"), "1")
    assert calls == [2] and _sealed(env) == {ORD_KPP, ORD_TEST}


def test_b39_low9_no_answer_leaves_lines_open(tmp_path):
    env = _env(tmp_path)
    m = _code(env, "red")
    assert "строки остаются открытыми" in _cmd(env, "red", m, "0") and _sealed(env) == set()
    assert _code(env, "red") == m
