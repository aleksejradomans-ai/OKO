"""B38 batch consent (PLAN_B38 priority 1, Operator 12.12): one Telegram answer `/consent all <manifest16> 1` signs every
open line of ONE block; each line still gets its own live journal entry and its own Ed25519 seal, so CI checks exactly
what it checked before. Liars: a changed / added / removed line, a manifest of an earlier set, two blocks at once, an
unconfirmed key, a guest or a non-Telegram channel, a repeated answer -- nothing (more) is signed."""
from __future__ import annotations

from pathlib import Path

import pytest

import consent as cs
import consent_bot as cb
import consent_handler as ch
import consent_sig as sg
from test_b34_attempt3 import SECRET

V = "e" * 32
K1 = "map_import_changed:src/aa.py::<module>@" + "a" * 32   # B39: ordinary zone (guarded_change = red zone, own package)
K2 = "map_import_changed:src/bb.py::<module>@" + "b" * 32
K3 = "test_body_changed:src/test_cc.py::test_x@" + "c" * 32


def _env(tmp_path, lines=None, block="B38"):
    key = tmp_path / "secrets" / "consent_ed25519"
    key.parent.mkdir(parents=True, exist_ok=True)
    key.write_text(SECRET.hex() + "\n", encoding="ascii", newline="")
    q = tmp_path / "pending"
    q.mkdir(exist_ok=True)
    lines = lines or [f"b38_aa | {K1} | r1 | 2026-12-12 | {V}", f"b38_bb | {K2} | r2 | 2026-12-12 | {V}",
                      f"b38_cc | {K3} | r3 | 2026-12-12 | {V}"]
    (q / f"questions_{block}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="")
    return dict(secret_path=key, db=tmp_path / "c.db", pending_dir=q, questions_dir=q)


def _cmd(env, *args, host=True, channel="telegram"):
    return cb.telegram_command(list(args), is_host=host, channel=channel, **env)


def _confirm(env):
    _cmd(env, "key", ch.fingerprint(sg.public_key(SECRET)), "1")


def _m16(env):
    return cb.open_batch(ch.read_questions(env["questions_dir"]), env["pending_dir"])[2]


def _seals(env, block="B38"):
    p = ch.pending_path(env["pending_dir"], block)
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def test_b38_batch_card_shows_block_count_list_and_code(tmp_path):
    env = _env(tmp_path)
    out = _cmd(env, "all")
    m = _m16(env)
    assert "B38" in out and "3 строк" in out and m in out and f"/consent all {m} 1" in out
    assert "b38_aa" in out and "b38_cc" in out and _seals(env) == []


def test_b38_batch_one_answer_seals_every_line_and_each_seal_verifies(tmp_path):
    env = _env(tmp_path)
    _confirm(env)
    out = _cmd(env, "all", _m16(env), "1")
    assert "подписан целиком" in out and "строк 3" in out
    sigs, errs = sg.parse_sigs(_seals(env))
    assert not errs and set(sigs) == {K1, K2, K3}
    rows = {r["question_code"]: r for r in cs.list_entries(env["db"]) if r["question_code"].startswith("b38_")}
    pub = sg.public_key(SECRET)
    for code, key, reason in (("b38_aa", K1, "r1"), ("b38_bb", K2, "r2"), ("b38_cc", K3, "r3")):
        r = rows[code]
        assert r["source"] == "telegram" and r["origin"] == "live" and r["answer"] == 1 and r["question_id"] == key
        s = sigs[key]
        v = (reason, "2026-12-12", code, r["entry_sha16"])
        assert s[0] == "B38" and s[2] == V and sg.verify(pub, sg.payload(s[0], s[1], key, v, s[2]), s[3])


def test_b38_batch_liar_repeated_answer_signs_nothing_more(tmp_path):
    env = _env(tmp_path)
    _confirm(env)
    m = _m16(env)
    _cmd(env, "all", m, "1")
    assert "нечего" in _cmd(env, "all", m, "1") and len(_seals(env)) == 3


@pytest.mark.parametrize("change", ["reason", "added", "removed", "version"])
def test_b38_batch_liar_set_changed_after_the_card_signs_nothing(tmp_path, change):
    env = _env(tmp_path)
    _confirm(env)
    m = _m16(env)
    base = [f"b38_aa | {K1} | r1 | 2026-12-12 | {V}", f"b38_bb | {K2} | r2 | 2026-12-12 | {V}",
            f"b38_cc | {K3} | r3 | 2026-12-12 | {V}"]
    new = {"reason": [base[0].replace("r1", "r1 evil")] + base[1:],
           "added": base + [f"b38_dd | {K1.replace('aa', 'dd')} | r4 | 2026-12-12 | {V}"],
           "removed": base[:2],
           "version": base[:2] + [base[2].replace(V, "f" * 32)]}[change]
    _env(tmp_path, new)
    out = _cmd(env, "all", m, "1")
    assert "Ничего не подписано" in out and _seals(env) == []


def test_b38_batch_liar_two_blocks_open_at_once_signs_nothing(tmp_path):
    env = _env(tmp_path)
    _env(tmp_path, [f"b37_zz | {K1} | r | 2026-12-12 | {V}"], block="B37")
    _confirm(env)
    assert "разных блоков" in _cmd(env, "all")
    assert "Ничего не подписано" in _cmd(env, "all", "0" * 16, "1")
    assert _seals(env) == [] and _seals(env, "B37") == []


def test_b38_batch_liar_unconfirmed_key_signs_nothing(tmp_path):
    env = _env(tmp_path)
    out = _cmd(env, "all", _m16(env), "1")
    assert "не подтверждён" in out and _seals(env) == []


@pytest.mark.parametrize("host,channel", [(False, "telegram"), (True, "shell")])
def test_b38_batch_liar_guest_or_other_channel_is_refused(tmp_path, host, channel):
    env = _env(tmp_path)
    _confirm(env)
    _cmd(env, "all", _m16(env), "1", host=host, channel=channel)
    assert _seals(env) == []


def test_b38_batch_no_answer_records_refusals_and_no_seals(tmp_path):
    env = _env(tmp_path)
    _confirm(env)
    assert "отклонён целиком" in _cmd(env, "all", _m16(env), "0")
    assert _seals(env) == []
    rows = [r for r in cs.list_entries(env["db"]) if r["question_code"].startswith("b38_")]
    assert len(rows) == 3 and {r["answer"] for r in rows} == {0}


def test_b38_batch_partly_sealed_block_signs_only_the_rest(tmp_path):
    env = _env(tmp_path)
    _confirm(env)
    _cmd(env, "b38_aa", "1")                                      # one line answered the old way
    block, items, m, _p = cb.open_batch(ch.read_questions(env["questions_dir"]), env["pending_dir"])
    assert [x[0] for x in items] == ["b38_bb", "b38_cc"]
    _cmd(env, "all", m, "1")
    assert {ln.split(" | ")[0] for ln in _seals(env)} == {K1, K2, K3} and len(_seals(env)) == 3


def test_b38_batch_failure_midway_says_how_far_it_went(tmp_path, monkeypatch):
    """B39 LOW-9 (audit B38): a failure in the middle leaves NO seal of the set (one write at the end) and says so;
    the same answer can be repeated and then seals all three."""
    env = _env(tmp_path)
    _confirm(env)
    import consent_handler as chh
    real = chh._entry_and_seal

    def flaky(**kw):
        if kw["code"] == "b38_bb":
            raise OSError("disk")
        return real(**kw)
    monkeypatch.setattr(chh, "_entry_and_seal", flaky)
    m = _m16(env)
    out = _cmd(env, "all", m, "1")
    assert "сбой" in out and "печатей этого пакета нет" in out and _seals(env) == []
    monkeypatch.setattr(chh, "_entry_and_seal", real)
    assert "подписан целиком" in _cmd(env, "all", m, "1") and len(_seals(env)) == 3
