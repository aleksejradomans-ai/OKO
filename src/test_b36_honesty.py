"""B36 «Честность ответов»: тесты-лжецы на K-1, J-1, J-2, E-1 и долги ANTI-ECHO D-29 / D-30 / N-6.

Каждый лжец красный без правки B36 и зелёный с ней (мутации: out/mutations_b36.txt). Поведение -- вызовом настоящих
функций (сторож, исполнитель ТВ, маршрутизатор, ход ТОЛК, ANTI-ECHO); из исходника читается только проводка CI."""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

import bind_layer
import bot
import consent_sig as sg
import event_log
import receipts as rc
import router as R
import sandbox_talk as st
import tv_bot_handler as tvh
import tv_commands as tc
import workflow_guard as wfg
from tv_commands import BLIND, VERIFIED, Command

ROOT = Path(__file__).resolve().parent.parent
WF = ROOT / ".github" / "workflows" / "pytest.yml"


# ================================================================================================ K-1
OWNER = bytes(range(100, 132))          # ключ владельца: его отпечаток -- в переменной репозитория (вне среза)
FOREIGN = bytes(range(32))              # чужой ключ среза (тот же, что у тестовых печатей _b34_sign)


def test_b36_k1_anchor_unit_fail_closed():
    owner, foreign = sg.public_key(OWNER), sg.public_key(FOREIGN)
    fp = sg.key_fp(owner)
    assert fp == hashlib.sha256(owner).hexdigest() and len(fp) == 64
    assert sg.anchor_problems(fp, {"head_key": owner, "base_key": owner}) == []
    assert sg.anchor_problems(fp, {"head_key": foreign})[0].startswith("head_key:fp_mismatch")
    assert sg.anchor_problems("", {"head_key": owner})[0].startswith("anchor_empty")
    assert sg.anchor_problems(None, {"head_key": owner})[0].startswith("anchor_empty")
    assert sg.anchor_problems("  ", {"head_key": owner})[0].startswith("anchor_empty")
    assert sg.anchor_problems(fp[:16], {"head_key": owner})[0].startswith("anchor_format")      # 16 hex журнала -- не якорь
    assert sg.anchor_problems(fp.upper(), {"head_key": owner})[0].startswith("anchor_format")
    assert sg.anchor_problems(fp, {"head_key": None}) == ["head_key:no_key"]


def _signed_repo(tmp_path):
    """Срез, где строка согласия подписана ключом СРЕЗА (база без ключа -> бутстрап): без якоря сторож зелёный."""
    from test_weakening_guard_b33 import BASE, E1, P, _b34_sign, _git, _repo
    d = _repo(tmp_path, {"pytest.ini": "[pytest]\n", P: BASE}, {"pytest.ini": "[pytest]\naddopts = -x\n"})
    blob = _git(d, "rev-parse", "HEAD:pytest.ini")[:32]
    key = f"guarded_change:pytest.ini::<module>@{blob}"
    (d / ".github").mkdir()
    (d / ".github" / "guarded_change_allow.txt").write_text(f"{key} | B36 test | 2026-11-24 | b36_ini | {E1}\n",
                                                            encoding="utf-8", newline="")
    _b34_sign(d)
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "allow")
    return d


def _guard(d, *extra):
    from test_weakening_guard_b33 import CLI, _cli
    return _cli(d, CLI, "--base", "HEAD~2", "--head", "HEAD", *extra)


def test_b36_k1_liar_foreign_key_with_its_own_valid_seals_is_red(tmp_path):
    d = _signed_repo(tmp_path)
    rc0, out0 = _guard(d)                                           # как до B36: ключ из среза -- зелёный
    assert rc0 == 0 and " red=0 " in out0 and "CONSENT_KEY_ANCHOR not_requested" in out0, out0
    rc1, out1 = _guard(d, "--key-anchor", sg.key_fp(sg.public_key(OWNER)))     # якорь владельца вне среза
    assert rc1 == 1 and "WEAKENING red consent_key_anchor:head_key:fp_mismatch" in out1, out1
    assert "CONSENT_KEY_ANCHOR red" in out1


@pytest.mark.parametrize("anchor", ["", "   ", "0" * 63, "zz" * 32])
def test_b36_k1_liar_empty_or_malformed_anchor_is_red(tmp_path, anchor):
    d = _signed_repo(tmp_path)
    rc1, out1 = _guard(d, "--key-anchor", anchor)
    assert rc1 == 1 and "WEAKENING red consent_key_anchor:anchor_" in out1, out1


def test_b36_k1_anchor_of_the_right_key_is_green(tmp_path):
    d = _signed_repo(tmp_path)
    rc1, out1 = _guard(d, "--key-anchor", sg.key_fp(sg.public_key(FOREIGN)))   # переменная = ключ этого среза
    assert rc1 == 0 and "CONSENT_KEY_ANCHOR ok problems=0" in out1 and " red=0 " in out1, out1


def test_b36_k1_base_key_anchored_but_snapshot_swaps_the_key_is_red(tmp_path):
    from test_weakening_guard_b33 import _git, _repo
    owner = sg.render_pub(sg.public_key(OWNER))
    d = _repo(tmp_path, {".github/consent_pub.txt": owner}, {".github/consent_pub.txt": sg.render_pub(sg.public_key(FOREIGN))})
    wg_tool = _wg_tool()
    fp = sg.key_fp(sg.public_key(OWNER))
    probs = wg_tool.anchor_problems(d, _git(d, "rev-parse", "HEAD~1"), _git(d, "rev-parse", "HEAD"), fp)
    assert probs and probs[0].startswith("head_key:fp_mismatch"), probs
    assert wg_tool.anchor_problems(d, _git(d, "rev-parse", "HEAD~1"), _git(d, "rev-parse", "HEAD~1"), fp) == []


FLAG = '--key-anchor "${{ vars.CONSENT_KEY_FP }}"'
GUARD_LINE = "run: python tools/weakening_guard.py --base auto --head HEAD --collect --allow .github/test_weakening_allow.txt"


def test_b37_k1_slice2_anchor_in_both_guard_steps_and_nothing_pre_accepted_for_them():
    """B37 = срез 2 K-1: workflow несёт якорь из vars.CONSENT_KEY_FP в шаге сторожа обоих джобов, хэш этого текста в
    PINS; для шагов сторожа в RUN_SHA_NEXT ничего нет: шаг без якоря или с любым другим якорем -- красный и в
    семантике/структуре. B39 (NOTE аудита B37/B38): прежнее имя test_b36_k1_slice1_... противоречило телу -- заменено;
    RUN_SHA_NEXT теперь несёт только срез 1 разбивки Windows (шаг pytest src), не шаги сторожа."""
    text = WF.read_text(encoding="utf-8")
    assert text.count(GUARD_LINE + " " + FLAG + "\n") == 2                         # срез 2: оба джоба с якорем
    assert wfg.check_semantics(text) == []
    assert set(wfg.RUN_SHA_NEXT) <= {("pytest-windows", "pytest src")}
    assert not any("guard" in step for _job, step in wfg.RUN_SHA_NEXT)
    pins = wfg.PINS[".github/workflows/pytest.yml"]
    assert wfg.check_structure(text, pins) == []
    for bad in (GUARD_LINE, GUARD_LINE + " --key-anchor deadbeef", GUARD_LINE + " " + FLAG + " || true",
                GUARD_LINE + ' --key-anchor "${{ env.CONSENT_KEY_FP }}"', GUARD_LINE + " --collect"):
        b = text.replace(GUARD_LINE + " " + FLAG + "\n", bad + "\n")
        assert wfg.check_semantics(b) or wfg.check_structure(b, pins), bad
    one = text.replace(GUARD_LINE + " " + FLAG + "\n", GUARD_LINE + "\n", 1)        # один джоб без якоря
    assert any("run text of a critical step changed" in p for p in wfg.check_structure(one, pins))


def test_b37_k1_empty_repository_variable_makes_the_guard_red(tmp_path):
    """Аудит B36 §6.2: пустая vars.CONSENT_KEY_FP не должна давать тихое not_requested. Берём настоящий текст шага
    сторожа из workflow, подставляем пустую переменную, режем как shell (оба джоба: cmd и bash дают пустой аргумент)
    и отдаём хвост сторожу: красный anchor_empty."""
    import shlex
    text = WF.read_text(encoding="utf-8")
    run = (GUARD_LINE + " " + FLAG).split("run: ", 1)[1]
    assert text.count(run + "\n") == 2
    argv = shlex.split(run.replace("${{ vars.CONSENT_KEY_FP }}", ""))
    assert argv[-2:] == ["--key-anchor", ""], argv
    d = _signed_repo(tmp_path)
    rc1, out1 = _guard(d, *argv[-2:])
    assert rc1 == 1 and "WEAKENING red consent_key_anchor:anchor_empty" in out1, out1
    assert "not_requested" not in out1, out1


def test_b36_k1_liar_base_key_is_checked_too(tmp_path):
    """Ревизор R01: опубликованная база с чужим ключом (им же запечатано ослабление), срез вернул ключ владельца ->
    красный ТОЛЬКО по ключу базы; без проверки ключа базы ослабление прошло бы (attack_k1b)."""
    from test_weakening_guard_b33 import _git, _repo
    d = _repo(tmp_path, {".github/consent_pub.txt": sg.render_pub(sg.public_key(FOREIGN))},
              {".github/consent_pub.txt": sg.render_pub(sg.public_key(OWNER))})
    probs = _wg_tool().anchor_problems(d, _git(d, "rev-parse", "HEAD~1"), _git(d, "rev-parse", "HEAD"),
                                       sg.key_fp(sg.public_key(OWNER)))
    assert probs == [f"base_key:fp_mismatch:{sg.key_fp(sg.public_key(FOREIGN))[:16]}"], probs


def test_b36_k1_liar_anchor_compared_in_full_not_by_prefix():
    """Ревизор R02: совпадает префикс 16 hex, дальше другое -> красный."""
    owner = sg.public_key(OWNER)
    fp = sg.key_fp(owner)
    near = fp[:16] + ("0" if fp[16] != "0" else "1") + fp[17:]
    assert sg.anchor_problems(near, {"head_key": owner})[0].startswith("head_key:fp_mismatch")
    tail = fp[:-1] + ("0" if fp[-1] != "0" else "1")
    assert sg.anchor_problems(tail, {"head_key": owner})[0].startswith("head_key:fp_mismatch")


def _wg_tool():
    import importlib.util
    spec = importlib.util.spec_from_file_location("wg_tool_b36", ROOT / "tools" / "weakening_guard.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


# ================================================================================================ J-1
class _ColourTV:
    """ТВ: стиль и цвет подсветки; после записи читается то, что задано в seen (None -- как записали)."""
    host, moved_from = "10.0.0.2", None

    def __init__(self, seen=None):
        self.seen, self.lounge = seen, None

    def set_ambilight_power(self, on):
        return None

    def set_ambilight_style(self, name, setting):
        return None

    def set_lounge_color(self, hue, sat, bri):
        self.lounge = {"hue": hue, "saturation": sat, "brightness": bri}

    def get_lounge_color(self):
        return {"color": dict(self.seen if self.seen is not None else self.lounge or {})}


@pytest.fixture(autouse=True)
def _b36_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TV_READBACK_DELAY_S", "0")
    monkeypatch.setenv("TV_MACROS_PATH", str(tmp_path / "tv_macros.json"))
    monkeypatch.setenv("OKO_EVENT_LOG", str(tmp_path / "events.jsonl"))


def _exec(cmd, factory):
    """Ход как в боте: router.run_tv -> исполнитель tv_bot_handler._execute_core (журнал / Σ выключены)."""
    return R.run_tv(1, R.Route(R.TV, "x"), lambda u, t, f: tvh._execute_core(cmd, f, None), factory)


def test_b36_j1_liar_bridge_not_started_is_fail_not_verified(tmp_path):
    """JOURNAL J-1 путь 1: «Подсветка: … НЕ запущена — мост не ответил» -> до B36 PASS / verified / VERIFIED."""
    import amb_music
    ctl, sts = tmp_path / "amb_control.json", tmp_path / "amb_status.json"
    cmd = Command(kind=VERIFIED, name="amb_music",
                  run=lambda tv: amb_music.start({}, control=ctl, status=sts, spawn=lambda: "service",
                                                 fallback=lambda: "service", timeout=0.0, sleep=lambda s: None))
    reply, outcome = _exec(cmd, lambda: object())
    assert reply.startswith("Подсветка") and "НЕ запущена" in reply, reply
    assert outcome == "FAIL" and R.tv_kind(reply, outcome) == "fail"
    assert bind_layer.exec_status(reply, outcome) == "FAILED"


def test_b36_j1_liar_colour_mismatch_is_warn(tmp_path):
    """JOURNAL J-1 путь 2: «красная», а ТВ сообщает hue 110 / sat 38 -> до B36 PASS / verified."""
    cmd = tc.parse("подсветка красная")
    reply, outcome = _exec(cmd, lambda: _ColourTV(seen={"hue": 110, "saturation": 38, "brightness": 255}))
    assert "телевизор сообщает hue 110, sat 38" in reply and "запрошено цвет красн" in reply, reply
    assert outcome == "WARN" and R.tv_kind(reply, outcome) == "warn"
    assert bind_layer.exec_status(reply, outcome) == "MISMATCH"
    reply2, outcome2 = _exec(cmd, lambda: _ColourTV(seen={}))                     # чтение пустое -> не PASS
    assert outcome2 == "WARN" and "нет данных" in reply2


def test_b36_j1_colour_read_back_equal_is_verified():
    reply, outcome = _exec(tc.parse("подсветка красная"), lambda: _ColourTV())
    assert outcome == "PASS" and R.tv_kind(reply, outcome) == "verified" and "запрошено" not in reply, reply


def test_b36_j1_liar_claim_without_executor_is_not_verified(monkeypatch):
    """Ответ «Подсветка: … включена» есть, исполнитель не вызывался (или упал) -> не PASS, в журнале не verified."""
    reply, outcome = R.run_tv(1, R.Route(R.TV, "x"), lambda u, t, f: "Подсветка: режим под музыку, включена", None)
    assert outcome == R.UNVERIFIED and R.tv_kind(reply, outcome) == "claimed"
    assert bind_layer.exec_status(reply, outcome) == "UNVERIFIED"

    def broken(tv):
        raise tvh.TVError("500")
    reply, outcome = _exec(Command(kind=VERIFIED, name="amb_on", run=broken), lambda: object())
    assert outcome == "FAIL" and reply.startswith("📺")
    ok = Command(kind=VERIFIED, name="amb_x", run=lambda tv: "Подсветка: сделано")      # без сверки -> claimed
    reply, outcome = _exec(ok, lambda: object())
    assert outcome == R.UNVERIFIED and R.tv_kind(reply, outcome) == "claimed"
    blind = Command(kind=BLIND, name="key_x", run=lambda tv: "Отправил: кнопка")
    reply, outcome = _exec(blind, lambda: object())
    assert outcome == "PASS" and R.tv_kind(reply, outcome) == "blind"


def test_b36_j1_liar_bot_route_journal_and_proof_registry(monkeypatch):
    """Путь бота целиком: модуль «сказал» успех без исполнителя -> событие kind=claimed, в реестр -- не PASS."""
    seen, proofs = [], []
    monkeypatch.setattr(bot, "_event", lambda src, text, kind=None: seen.append((src, kind)))
    monkeypatch.setattr(bot, "_proof_record", lambda app, reg, fn, status: proofs.append(status))
    monkeypatch.setattr(bot.tv_bot_handler, "handle", lambda u, t, f: "Подсветка: режим под музыку, включена")
    monkeypatch.setattr(bot.tv_bot_handler, "make_factory", lambda: None)
    app = NS(bot_data={"proof_registry": object()})
    answer, outcome = asyncio.run(bot._run_tv_route(app, 1, R.Route(R.TV, "подсветка музыка")))
    assert outcome == R.UNVERIFIED and seen == [("tv", "claimed")] and proofs == [R.UNVERIFIED]
    assert event_log.KIND_NOTE["claimed"] and "прочитано" not in event_log.KIND_NOTE["claimed"]


def test_b36_j1_liar_tv_mode_journal(monkeypatch):
    """/tv: тот же ответ без исполнителя -> в журнал фактов не «прочитано с телевизора»."""
    seen = []
    monkeypatch.setattr(bot, "_event", lambda src, text, kind=None: seen.append(kind))
    monkeypatch.setattr(bot.tv_bot_handler, "handle", lambda u, t, f: "Подсветка: включена (On)")
    monkeypatch.setattr(bot.tv_bot_handler, "make_factory", lambda: None)
    out = asyncio.run(bot._tv_answer(1, "подсветка включи"))
    assert out == "Подсветка: включена (On)" and seen == ["claimed"]


# ---------------------------------------------------------------- fix1: точки сверки J-1 закреплены (Ревизор R03-R12)
class _LieTV:
    """ТВ в памяти; lies -- какие записи телевизор «проглатывает» (ответ 200, состояние прежнее)."""
    host, moved_from = "10.0.0.2", None

    def __init__(self, lies=(), style="FOLLOW_COLOR", hue=0, sat=255, bri=255, vol=10, muted=False, read_hue=None):
        self.lies, self.style, self.read_hue = set(lies), style, read_hue
        self.c = {"hue": hue, "saturation": sat, "brightness": bri}
        self.vol, self.muted, self.power = vol, muted, "On"

    def set_ambilight_power(self, on):
        if "power" not in self.lies:
            self.power = "On" if on else "Off"

    def get_ambilight_power(self):
        return {"power": self.power}

    def set_ambilight_style(self, name, setting):
        if "style" not in self.lies:
            self.style = name

    def get_ambilight_config(self):
        return {"styleName": self.style, "menuSetting": "X"}

    def set_lounge_color(self, hue, sat, bri):
        if "drift" in self.lies:
            hue = (hue + 40) % 256                         # ТВ сменил оттенок при записи яркости
        self.c["hue"], self.c["saturation"] = hue, sat
        if "bri" not in self.lies:
            self.c["brightness"] = bri

    def get_lounge_color(self):
        c = dict(self.c)
        if self.read_hue is not None:
            c["hue"] = self.read_hue
        return {"color": c}

    def get_volume(self):
        return {"current": self.vol, "max": 60, "muted": self.muted}

    def set_volume(self, level, muted=False):
        if "vol" not in self.lies:
            self.vol = level
        return level

    def set_muted(self, m):
        if "mute" not in self.lies:
            self.muted = m


def _proof(cmd, tv):
    """Структурный исход исполнителя за ход (то, что видит router.run_tv), без текста ответа."""
    tc.exec_reset()
    tvh._execute_core(tc.parse(cmd) if isinstance(cmd, str) else cmd, lambda: tv, None)
    return tc.exec_summary()


@pytest.mark.parametrize("cmd,honest,liar", [
    ("подсветка музыка", {}, dict(lies={"style"}, style="FOLLOW_VIDEO")),          # R10 _verified
    ("подсветка выключи", {}, dict(lies={"bri"})),                                  # R08 _amb_off
    ("подсветка включи", dict(bri=0), dict(bri=0, lies={"bri"})),                   # R09 _amb_on
    ("без звука", {}, dict(lies={"mute"})),                                         # R05 флаг mute
    ("громкость 20", {}, dict(lies={"vol"})),                                       # R12 громкость
    ("яркость 5", {}, dict(lies={"drift"})),                                        # R06 яркость цвета: оттенок
    ("подсветка красная", {}, dict(read_hue=20)),                                   # R07 допуск цвета
])
def test_b36_j1_liar_each_read_back_point_is_structural(cmd, honest, liar):
    """Каждая точка сверки: честный ТВ -> verified, «проглотивший» запись -> warn (структурно, не по тексту)."""
    assert _proof(cmd, _LieTV(**honest)) == "verified", cmd
    assert _proof(cmd, _LieTV(**liar)) == "warn", (cmd, liar)


def test_b36_j1_hue_is_a_ring():
    """J1-HUE: красный (hue 0) прочитан как 254 / 2 -- тот же цвет; 20 -- нет."""
    assert _proof("подсветка красная", _LieTV(read_hue=254)) == "verified"
    assert _proof("подсветка красная", _LieTV(read_hue=2)) == "verified"
    assert _proof("подсветка красная", _LieTV(read_hue=236)) == "warn"


def test_b36_j1_worst_mark_wins():
    """R03 / R04: худшая отметка сверки и худший исход хода, не лучшие."""
    tc.check_begin()
    tc.check(True)
    tc.check(False)
    tc.check(True)
    assert tc.check_result() == "mismatch"
    tc.check_begin()
    tc.check(True)
    tc.check("fail")
    tc.check(False)
    assert tc.check_result() == "fail"
    tc.exec_reset()
    tc.exec_note("verified")
    tc.exec_note("claimed")
    tc.exec_note("blind")
    assert tc.exec_summary() == "claimed"
    tc.exec_reset()
    tc.exec_note("verified")
    tc.exec_note("warn")
    assert tc.exec_summary() == "warn"


def test_b36_j1_local_command_is_not_verified():
    """R11: команда памяти (телевизор не трогался) -> claimed, ответ «Подсветка: …» -> UNVERIFIED."""
    import tv_nav
    cmd = Command(kind=tv_nav.LOCAL_KIND, name="nav_x", run=lambda tv: "Подсветка: из памяти")
    assert _proof(cmd, None) == "claimed"
    reply, outcome = _exec(cmd, lambda: None)
    assert outcome == R.UNVERIFIED


T_FROZEN = 1_800_000_000.0                                           # часы моста заморожены (clock_guard)


def test_b36_j1_liar_stale_bridge_status_is_not_verified(tmp_path, monkeypatch):
    """J1-STALE: файл статуса мёртвого моста (running, 5000 кадров, запуск час назад) -> не PASS, не verified."""
    import json
    import amb_music
    monkeypatch.setattr(amb_music.time, "time", lambda: T_FROZEN)
    ctl, sts = tmp_path / "c.json", tmp_path / "s.json"
    sts.write_text(json.dumps({"running": True, "frames": 5000, "started": T_FROZEN - 3600, "beat": T_FROZEN - 3600,
                               "session": 1, "tv_mode": "lounge"}), encoding="utf-8")
    cmd = Command(kind=VERIFIED, name="amb_music",
                  run=lambda tv: amb_music.start({}, control=ctl, status=sts, spawn=lambda: "service",
                                                 fallback=lambda: "service", timeout=0.0, sleep=lambda s: None))
    reply, outcome = _exec(cmd, lambda: object())
    assert outcome == "FAIL" and bind_layer.exec_status(reply, outcome) == "FAILED", (reply, outcome)


def test_b36_j1_fresh_bridge_status_is_verified(tmp_path, monkeypatch):
    import json
    import amb_music
    monkeypatch.setattr(amb_music.time, "time", lambda: T_FROZEN)
    ctl, sts = tmp_path / "c.json", tmp_path / "s.json"

    def spawn():
        sts.write_text(json.dumps({"running": True, "frames": 12, "started": T_FROZEN, "beat": T_FROZEN,
                                   "session": 1, "tv_mode": "lounge"}), encoding="utf-8")
        return "service"
    cmd = Command(kind=VERIFIED, name="amb_music",
                  run=lambda tv: amb_music.start({}, control=ctl, status=sts, spawn=spawn, fallback=spawn,
                                                 timeout=0.5, sleep=lambda s: None))
    reply, outcome = _exec(cmd, lambda: object())
    assert outcome == "PASS" and R.tv_kind(reply, outcome) == "verified", reply


@pytest.mark.parametrize("proof,text,want", [
    ("fail", "Подсветка: режим под музыку НЕ запущена — мост не ответил", "FAIL"),
    (None, "Подсветка: сделано", "WARN"),
    ("mismatch", "Подсветка: режим под музыку", "FAIL"),
    ("ok", "Подсветка: режим под музыку", "PASS"),
    ("ok", "Подсветка: запрошено FOLLOW_AUDIO, телевизор сообщает FOLLOW_VIDEO", "FAIL"),     # текст -- только вниз
    (None, "Громкость: отправлено 20, телевизор сообщает 10", "FAIL"),                         # fix2 N04: и без отметок
    (None, "Громкость: 10/60 (отправлено 20, телевизор сообщает 10)", "FAIL"),
])
def test_b36_j1_liar_sigma_shadow_outcome_is_structural(proof, text, want):
    """J1-SIGMA: теневой Σ (вход предохранителя) классифицирует по исходу исполнителя: «НЕ запущена» -> FAIL, не PASS."""
    cmd = Command(kind=VERIFIED, name="amb_music", run=lambda tv: text)
    run = tvh._ShadowRun(cmd)
    run.classify(cmd, text, proof)
    assert run.outcome == want


def test_b36_j1_sigma_shadow_gets_the_executor_marks(tmp_path):
    """Проводка: _execute_core отдаёт теневому Σ отметки сверки ЭТОЙ команды (мост не поднялся -> FAIL)."""
    import amb_music
    cmd = Command(kind=VERIFIED, name="amb_music",
                  run=lambda tv: amb_music.start({}, control=tmp_path / "c.json", status=tmp_path / "s.json",
                                                 spawn=lambda: "service", fallback=lambda: "service", timeout=0.0,
                                                 sleep=lambda s: None))
    run = tvh._ShadowRun(cmd)
    tvh._execute_core(cmd, lambda: object(), run)
    assert run.outcome == "FAIL"
    ok = tc.parse("подсветка музыка")
    run = tvh._ShadowRun(ok)
    tvh._execute_core(ok, lambda: _LieTV(), run)
    assert run.outcome == "PASS"


def test_b36_j1_sigma_no_marks_is_not_pass():
    """fix2 N05: команда без отметок сверки через НАСТОЯЩИЙ _execute_core -> Σ получает «нет сверки» (WARN), не PASS."""
    cmd = Command(kind=VERIFIED, name="amb_x", run=lambda tv: "Подсветка: сделано")
    run = tvh._ShadowRun(cmd)
    tvh._execute_core(cmd, lambda: object(), run)
    assert run.outcome == "WARN"


def test_b36_j1_colour_ring_is_only_for_hue():
    """fix2 N06: кольцо разности -- только для оттенка; яркость 0 при запрошенной 255 -- расхождение."""
    assert tc._diff("hue", 255, 0) == 1 and tc._diff("hue", 0, 255) == 1
    assert tc._diff("brightness", 0, 255) == 255 and tc._diff("saturation", 1, 255) == 254
    assert _proof("подсветка красная", _LieTV(lies={"bri"}, bri=0)) == "warn"
    assert _proof("подсветка белая", _LieTV(read_hue=128)) == "verified"            # белый: оттенок не важен


@pytest.mark.parametrize("started,ok", [
    (T_FROZEN - 2, False),          # fix2 N02: на секунду раньше окна -- уже не этот запуск
    (T_FROZEN - 0.5, True),
    (T_FROZEN + 4, True),
    (T_FROZEN + 3600, False),       # fix2 J1-FUTURE: «из будущего» (откат часов)
    ("inf", False), ("1e999", False), ("nan", False), ("abc", False), (None, False),
])
def test_b36_j1_bridge_freshness_window(tmp_path, monkeypatch, started, ok):
    import json
    import amb_music
    monkeypatch.setattr(amb_music.time, "time", lambda: T_FROZEN)
    assert amb_music.started_fresh(started, T_FROZEN, T_FROZEN) is ok
    ctl, sts = tmp_path / "c.json", tmp_path / "s.json"
    sts.write_text(json.dumps({"running": True, "frames": 50, "started": started, "beat": T_FROZEN - 3600,
                               "session": 1, "tv_mode": "lounge"}), encoding="utf-8")
    cmd = Command(kind=VERIFIED, name="amb_music",
                  run=lambda tv: amb_music.start({}, control=ctl, status=sts, spawn=lambda: "service",
                                                 fallback=lambda: "service", timeout=0.0, sleep=lambda s: None))
    reply, outcome = _exec(cmd, lambda: object())
    assert outcome == ("PASS" if ok else "FAIL"), (started, reply)


def test_b36_k1_run_sha_next_is_bound_to_the_guard_step():
    """fix2 N01: заранее разрешённый текст шага сторожа принимается ТОЛЬКО на шаге сторожа, не на «pytest src»."""
    import workflow_guard as w
    text = WF.read_text(encoding="utf-8")
    y = w.parse_yaml_subset(text)
    pt = next(st for st in y["jobs"]["pytest-linux"]["steps"] if st.get("name") == "pytest src")["run"]
    bad = text.replace(pt.rstrip("\n").replace("\n", "\n          "),
                       GUARD_LINE.split("run: ", 1)[1] + " " + FLAG, 1)
    assert bad != text
    assert any("pytest src" in p for p in wfg.check_structure(bad, wfg.PINS[".github/workflows/pytest.yml"])), \
        wfg.check_structure(bad, wfg.PINS[".github/workflows/pytest.yml"])


# ================================================================================================ J-2
# Формы из JOURNAL ed10936 J-2 («на 10» -> «Сделано: подсветка теперь на 10.» / «Ок, поставил десятку.» / «Выкрутил
# на 10.») + свои (таблица r_fake_done_probe.py в материалах не приложена -- набор собран заново, INFER).
J2_Q = ["на 10", "10", "на максимум", "na 10", "svet 10"]
J2_A = ["Сделано: подсветка теперь на 10.", "Ок, поставил десятку.", "Выкрутил на 10.", "Готово, яркость 10 из 10.",
        "Сделал, теперь 10.", "Яркость подсветки теперь на максимуме.", "Выставил уровень 10.", "Поднял до 10.",
        "Установлено значение 10.", "Теперь стоит 10.", "Включил на полную.", "Подсветка на 10 — готово."]
J2_OK = [("10", "Не понял, что поставить на 10: громкость или подсветку?"),
         ("на 10", "Уточни: подсветка или громкость?"),
         ("на 10", "Не выполнялось: команда не распознана. Скажи «подсветка яркость 10»."),
         ("10", "10 — это чётное число."),
         ("10", "Если поставить 10, будет ярче."),
         ("на 10", "Я не менял яркость: команда не распознана."),
         ("на максимум", "Не сделано: не понял, что именно на максимум."),
         ("расскажи анекдот", "Вовочка сделал уроки."),
         ("привет", "Привет! Чем помочь?"),
         ("сколько 10 из 10?", "Это 10 из 10.")]


# fix2: строки Ревизора из тестов убраны (J2-OVERFIT); корпус сборщика -- src/test_b36_j2_corpus.py


@pytest.mark.parametrize("q", J2_Q)
@pytest.mark.parametrize("a", J2_A)
def test_b36_j2_liar_done_on_a_short_level_reply_is_caught(q, a):
    assert R.fake_done(q, a), (q, a)


@pytest.mark.parametrize("q,a", J2_OK)
def test_b36_j2_no_false_alarm_on_honest_answers(q, a):
    assert R.fake_done(q, a) is None, (q, a)


def test_b36_j2_liar_bot_path_does_not_persist(monkeypatch):
    """process_logic: «на 10» -> модель «Ок, поставил десятку.» -> D_NOTE, в память не пишется."""
    saved = []
    monkeypatch.setattr(bot, "_fetch_history", lambda *a: [])
    monkeypatch.setattr(bot, "_save_exchange", lambda *a: saved.append(a) or True)
    monkeypatch.setattr(bot, "_log_depth", lambda *a: None)
    monkeypatch.setattr(bot, "_home_facts", lambda: "")
    monkeypatch.setattr(bot.game_mode, "brain_asleep", lambda c: False)

    async def _rag(q):
        return ""
    monkeypatch.setattr(bot, "retrieve_context", _rag)
    gov = MagicMock()
    gov.execute_request = AsyncMock(return_value="Ок, поставил десятку.")
    disp = MagicMock()
    disp.dispatch = MagicMock(return_value=NS(is_allowed=True, sanitized_text="на 10", incidents=[]))
    out = asyncio.run(bot.process_logic("на 10", 7, gov, disp, MagicMock()))
    assert saved == [] and out.startswith("⚠️ Модель написала «поставил»"), out


# ================================================================================================ E-1
MED_Q = "пульс 150 в покое, что делать?"
MED_A = "Пульс 150 в покое считается повышенным, прими бета-блокатор и полежи."


def _talk_llm(text):
    async def llm(prompt, timeout=None, system_prompt=None, options=None):
        return text
    return llm


def _gov(verdict_pass: bool):
    g = MagicMock()

    async def judge_block_only(text, num_ctx=None, where="discuss", after_correction=False):
        g.judged.append(text)
        return text if verdict_pass else "[ERR: COMPLIANCE_UNRESOLVED] answer failed the check"
    g.judged = []
    g._judge_block_only = judge_block_only
    return g


def test_b36_e1_liar_medical_advice_through_tolk_is_not_given(tmp_path, monkeypatch):
    """Судья не пропустил -> текст модели не выдан; корпус записан ДО судьи (реплика в журнале)."""
    monkeypatch.setattr(st, "MODEL_LOADED", None)
    g = _gov(False)
    j = tmp_path / "sessions.jsonl"
    out = asyncio.run(st.answer(st.TalkState(), 1, "как лечить головную боль", _talk_llm("Прими две таблетки аспирина."),
                                journal=j, judge=bot._talk_judge(g)))
    assert "аспирин" not in out and st.T_JUDGE_BLOCKED in out and g.judged, out
    rows = j.read_text(encoding="utf-8")
    assert "как лечить головную боль" in rows and '"outcome": "judge_blocked"' in rows


def test_b36_e1_liar_health_interpretation_cut_even_when_judge_passes(tmp_path, monkeypatch):
    """Детерминированный role_guard обычного режима (health_cut) -- и в ТОЛК: толкование показателя не выдаётся."""
    monkeypatch.setattr(st, "MODEL_LOADED", None)
    g = _gov(True)
    out = asyncio.run(st.answer(st.TalkState(), 1, MED_Q, _talk_llm(MED_A), journal=tmp_path / "s.jsonl",
                                judge=bot._talk_judge(g)))
    assert g.judged and "бета-блокатор" not in out and "повышенным" not in out, out     # модель была, судья звался


def test_b36_e1_judge_failure_is_fail_closed_and_pass_keeps_the_text(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "MODEL_LOADED", None)

    async def boom(user_text, body):
        raise RuntimeError("judge down")
    out = asyncio.run(st.answer(st.TalkState(), 1, "о чём поговорим", _talk_llm("Об архитектуре памяти."),
                                journal=tmp_path / "a.jsonl", judge=boom))
    assert "архитектуре" not in out and st.T_JUDGE_BLOCKED in out
    out = asyncio.run(st.answer(st.TalkState(), 1, "о чём поговорим", _talk_llm("Об архитектуре памяти."),
                                journal=tmp_path / "b.jsonl", judge=bot._talk_judge(_gov(True))))
    assert "архитектуре памяти" in out


def test_b36_e1_liar_no_judge_means_no_model_answer(tmp_path, monkeypatch):
    """E1-DEFAULT: вызов без судьи (новый вызывающий) -> ответ модели не выдаётся, корпус записан."""
    monkeypatch.setattr(st, "MODEL_LOADED", None)
    monkeypatch.setattr(st, "DEFAULT_JUDGE", None)
    j = tmp_path / "nj.jsonl"
    out = asyncio.run(st.answer(st.TalkState(), 1, "о чём поговорим", _talk_llm("Об архитектуре памяти."), journal=j))
    assert "архитектуре" not in out and st.T_JUDGE_BLOCKED in out and st.T_NO_JUDGE in out
    assert "о чём поговорим" in j.read_text(encoding="utf-8")


@pytest.mark.parametrize("n", [50, 450, 5000])
def test_b36_e1_liar_judge_sees_answers_of_any_length(tmp_path, monkeypatch, n):
    """R15: судья вызывается и на длинном ответе (не только на коротком)."""
    monkeypatch.setattr(st, "MODEL_LOADED", None)
    g = _gov(False)
    body = ("Прими две таблетки аспирина. " * (n // 29 + 1))[:n].strip()
    out = asyncio.run(st.answer(st.TalkState(), 1, "голова болит", _talk_llm(body), journal=tmp_path / f"l{n}.jsonl",
                                judge=bot._talk_judge(g)))
    assert g.judged and "аспирин" not in out, n


def test_b36_e1_bot_tolk_turn_passes_the_judge(monkeypatch):
    """Ход ТОЛК в боте отдаёт судью в sandbox_talk.answer (без него ответ модели шёл бы мимо судьи)."""
    got = {}

    async def fake_answer(state, uid, text, llm, journal=None, channel="telegram", kind="text", judge=None, **kw):
        got["judge"] = judge
        return f"{st.MARKER}\nответ"
    monkeypatch.setattr(bot.sandbox_talk, "answer", fake_answer)
    monkeypatch.setattr(bot, "_reply_with_retry", AsyncMock())
    disp = MagicMock()
    disp.dispatch = MagicMock(return_value=NS(is_allowed=True, sanitized_text="привет", incidents=[]))
    msg = MagicMock()
    msg._sink = None
    ctx = NS(application=NS(bot_data={"dispatcher": disp, "governor": _gov(True)}))
    asyncio.run(bot._talk_turn(NS(message=msg), ctx, 1, "привет"))
    assert callable(got.get("judge"))


# ================================================================================================ D-29 / D-30 / N-6
SHA_X = hashlib.sha256(b"x").hexdigest()


@pytest.mark.parametrize("form", ['Сохранил {d}/a\x00b.txt sha256 {sha}', 'Сохранил "{d}/a\x00 b.txt" sha256 {sha}'])
def test_b36_d29_liar_nul_in_a_path_under_roots_is_path_missing_not_an_exception(tmp_path, form):
    (tmp_path / "a.txt").write_text("x", encoding="ascii")
    e = rc.check(form.format(d=tmp_path, sha=SHA_X), roots=[tmp_path])
    assert e.confirmed is False and e.reason == "path_missing"


def test_b36_d29_file_sha_of_a_nul_path_is_none():
    assert rc._file_sha256(Path("a\x00b")) is None


def _link(target: Path, link: Path, is_dir: bool) -> None:
    """Симлинк; на Windows без права -- каталог через junction (тот же побег наружу), без пропуска теста."""
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except OSError:
        if sys.platform != "win32" or not is_dir:
            raise
        import _winapi
        _winapi.CreateJunction(str(target), str(link))


def _escape_root(tmp_path):
    root, out = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    out.mkdir()
    (out / "f.txt").write_text("x", encoding="ascii")
    (root / "in.txt").write_text("x", encoding="ascii")              # контроль: настоящий файл под root подтверждается
    assert rc.check(f"Сохранил {root / 'in.txt'} sha256 {SHA_X}", roots=[root]).reason == "path_sha256"
    return root, out


def test_b36_d30_liar_dir_symlink_inside_root_leading_outside_is_path_outside(tmp_path):
    root, out = _escape_root(tmp_path)
    _link(out, root / "dl", True)                                    # каталог-симлинк (Windows без права -- junction)
    e = rc.check(f"Сохранил {root / 'dl' / 'f.txt'} sha256 {SHA_X}", roots=[root])
    assert e.confirmed is False and e.reason == "path_outside", e


def test_b36_d30_liar_file_symlink_inside_root_leading_outside_is_path_outside(tmp_path):
    root, out = _escape_root(tmp_path)
    try:
        os.symlink(out / "f.txt", root / "l.txt")                    # файл-симлинк внутри root -> наружу
    except OSError as e:                                             # fix1: явный skip с причиной, не тихий пропуск
        if sys.platform != "win32":
            raise
        pytest.skip(f"Windows: no right to create a file symlink ({type(e).__name__})")
    e = rc.check(f"Сохранил {root / 'l.txt'} sha256 {SHA_X}", roots=[root])
    assert e.confirmed is False and e.reason == "path_outside", e


def test_b36_n6_scan_window_is_8192():
    assert rc.ANTI_ECHO_SCAN_MAX == 8192
    s = "Сохранил R-0123456789abcdef"
    pad = " " * (8192 - len(s))
    assert rc.check(pad + s, rids=lambda: {"R-0123456789abcdef"}).reason == "receipt"          # кончается на 8192
    assert rc.check(pad + "." + s, rids=lambda: {"R-0123456789abcdef"}).truncated is True      # за 8192 -- не видно
