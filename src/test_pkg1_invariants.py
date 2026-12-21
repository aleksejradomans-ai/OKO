"""Пакет 1 (инварианты и состояние): по одному регрессионному тесту на каждый из 6 подтверждённых прогоном дефектов.

Каждый тест воспроизводит исходный сбой (на коде до правки красный) и проверяет новый инвариант.
LLM, сеть и ТВ не используются: часы предохранителя ручные, Ollama и судья подменены.
"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# --- 1. [P0] circuit_breaker.py:70 -- свежесть выборки по реальному счёту новых событий, не по длине deque ---------
def test_pkg1_d1_breaker_reopens_after_recovery_with_full_window(monkeypatch):
    import src.circuit_breaker as cbm
    from src.circuit_breaker import BreakerState, CircuitBreaker
    from src.monitor import ComplianceEvent as E, ComplianceMonitor

    clock = _Clock()
    monkeypatch.setattr(cbm, "_now", clock)
    m = ComplianceMonitor(window_size=100)                       # как governor.py:403
    b = CircuitBreaker(m, error_threshold=0.5, min_sample=10, cooldown_s=60.0)   # как governor.py:439
    for _ in range(100):
        m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == BreakerState.OPEN
    clock.t += 61
    assert asyncio.run(b.guard()) == BreakerState.HALF_OPEN
    b.record_probe_result(True)
    b.record_probe_result(True)
    assert asyncio.run(b.guard()) == BreakerState.CLOSED          # восстановились при полном окне
    assert m.get_sample_size() == 100
    for _ in range(9):                                            # grace-период: меньше min_sample свежих -- не открываем
        m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == BreakerState.CLOSED
    m.record_event(E.VIOLATION)                                   # 10-е свежее нарушение -- снова OPEN
    assert asyncio.run(b.guard()) == BreakerState.OPEN


# --- 2. [P1] governor.py:811 -- исход пробы HALF_OPEN по вердикту этого запроса; PASS_AFTER_CORRECTION -- успех ------
@pytest.fixture
def gov_env(tmp_path, monkeypatch):
    import httpx
    import src.circuit_breaker as cb
    from src.monitor import ComplianceEvent
    from src.registry import Registry

    clock = _Clock()
    monkeypatch.setattr(cb, "_now", clock)
    Registry._instance = None
    Registry(filepath=str(tmp_path / "registry_state.json"))
    client = MagicMock(spec=httpx.AsyncClient)
    client.post = AsyncMock()
    import governor
    gov = governor.AgentGovernor(http_client=client)
    st = {"verdict": "PASS"}

    async def fake_process(prompt, depth=0, *a, **k):
        return "ответ"

    async def fake_enforce(raw, prompt):
        if st["verdict"] is not None:                             # вердикт судьи ЭТОГО запроса
            gov.registry.update_state("last_compliance_status", st["verdict"])
        return raw

    gov._process = fake_process
    gov._enforce_compliance = fake_enforce
    for _ in range(10):
        gov.monitor.record_event(ComplianceEvent.VIOLATION)
    yield SimpleNamespace(gov=gov, clock=clock, st=st, run=lambda: asyncio.run(gov.execute_request("вопрос")))
    Registry._instance = None


def test_pkg1_d2_probe_pass_after_correction_closes_breaker(gov_env):
    e = gov_env
    assert e.run() == "[ERR: SYSTEM_DEGRADED]"                    # OPEN
    e.clock.t += 61
    e.st["verdict"] = "PASS_AFTER_CORRECTION"
    assert e.run() == "ответ"
    assert e.gov.breaker_state == "HALF_OPEN"                     # 1/2 успешных проб, не откат в OPEN
    assert e.run() == "ответ"
    assert e.gov.breaker_state == "CLOSED"


def test_pkg1_d2_probe_ignores_stale_global_pass(gov_env):
    e = gov_env
    e.gov.registry.update_state("last_compliance_status", "PASS")  # старая метка другого запроса
    assert e.run() == "[ERR: SYSTEM_DEGRADED]"
    e.clock.t += 61
    e.st["verdict"] = None                                        # эта проба вердикта не получила
    assert e.run() == "ответ"
    assert e.gov.breaker_state == "OPEN"                          # не успех по чужой метке


# --- 3. [P1] circuit_breaker.py:65-66 -- min_sample по тому же множеству, что доля ошибок (без UNCHECKED) ----------
def test_pkg1_d3_min_sample_counts_only_checked_events(monkeypatch):
    import src.circuit_breaker as cbm
    from src.circuit_breaker import BreakerState, CircuitBreaker
    from src.monitor import ComplianceEvent as E, ComplianceMonitor

    monkeypatch.setattr(cbm, "_now", _Clock())
    m = ComplianceMonitor(window_size=100)
    b = CircuitBreaker(m, error_threshold=0.5, min_sample=10, cooldown_s=60.0)
    for _ in range(9):
        m.record_event(E.UNCHECKED)
    m.record_event(E.VIOLATION)
    assert m.get_sample_size() == 10 and m.get_error_rate() == 1.0
    assert asyncio.run(b.guard()) == BreakerState.CLOSED          # 1 проверенное событие -- не выборка
    for _ in range(9):
        m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == BreakerState.OPEN            # 10 проверенных, 100 % -- открываем


# --- 4. [P0/безопасность] consent.py:79 -- время в UTC до сравнения; поздний отзыв «0» перекрывает раннее «1» -------
def _consent(**kw):
    x = {"ts": "2026-12-16T12:00:00+00:00", "source": "chat", "question_id": "pkg1-consent-tz", "answer": 1,
         "question_text": "PKG1: start", "question_code": "block_go", "task": "B43"}
    x.update(kw)
    return x


def test_pkg1_d4_later_revocation_wins_across_offsets(tmp_path):
    import datetime as dt
    import consent as cs

    db = tmp_path / "c.db"
    now = dt.datetime(2026, 12, 16, 13, 0, 0)
    cs.add(_consent(), db, now=now)                                                 # 12:00 UTC -- «1»
    cs.add(_consent(ts="2026-12-16T07:30:00-05:00", answer=0, question_id="pkg1-consent-tz-0"), db, now=now)   # 12:30 UTC -- «0»
    r = cs.require("B43", "block_go", db)
    assert r["decision"] == "ASK" and r["reason"] == "operator_answered_0"
    assert cs.verify(db)["ok"]
    assert cs._norm_ts("2026-12-16T07:30:00-05:00") == "2026-12-16T12:30:00+00:00"   # B44-2: UTC with the offset
    assert cs._norm_ts("2026-12-16T12:30:00") == "2026-12-16T12:30:00+00:00"        # без пояса -- UTC (код)


# --- 5. [P1] registry.py:253/288 -- несохранённое значение не откатывается записью другого ключа ------------------
def test_pkg1_d5_unsaved_key_not_reverted_by_other_write(registry, monkeypatch):
    import registry as registry_mod
    from registry import Registry

    assert registry.update_state("judge_state", "OK") is True                      # файл на диске: OK
    real = registry_mod.os.replace
    fail = {"on": True}

    def replace(a, b):
        if fail["on"]:
            raise OSError("disk says no")
        return real(a, b)
    monkeypatch.setattr(registry_mod.os, "replace", replace)
    assert registry.update_state("judge_state", "JUDGE_DEGRADED") is False         # не легло на диск
    assert registry.unsaved_writes() == 1
    registry.increment_state("total_requests")                                     # и эта запись не легла
    assert registry.get_state("judge_state") == "JUDGE_DEGRADED"                   # не откатилось с устаревшего диска
    assert registry.unsaved_writes() == 2
    fail["on"] = False
    assert registry.update_state("current_task", "X") is True                      # запись другого ключа легла
    assert registry.get_state("judge_state") == "JUDGE_DEGRADED"
    assert registry.get_state("total_requests") == 1
    assert registry.unsaved_writes() == 0                                          # честно: всё на диске
    Registry._instance = None
    again = Registry(filepath=registry.filepath)
    assert again.get_state("judge_state") == "JUDGE_DEGRADED" and again.get_state("total_requests") == 1


# --- 6. [P1] tv_bot_handler.py:1279/1285 -- в боевом режиме исход доходит до Σ без OKO_SIGMA_SHADOW; сбой -- в лог ---
@pytest.fixture
def live_no_shadow(monkeypatch):
    import tv_bot_handler as h
    monkeypatch.setattr(h, "sigma_gate", SimpleNamespace(live_enabled=lambda: True))
    monkeypatch.setattr(h, "shadow_enabled", lambda: False)                         # как .env.example: OKO_SIGMA_SHADOW=0
    monkeypatch.setattr(h, "_execute_core", lambda command, factory, run: "Громкость 5.")
    monkeypatch.setattr(h, "_layer_verify", lambda run: None)
    seen = []
    monkeypatch.setattr(h, "_sigma_after", lambda run: seen.append(run))
    return h, seen


def _tv_cmd():
    return SimpleNamespace(kind="verified", name="pkg1_cmd", meta={}, needs_confirm=False, run=lambda tv: "ok")


def test_pkg1_d6_live_outcome_reaches_sigma_without_shadow_flag(live_no_shadow):
    h, seen = live_no_shadow
    verdict = SimpleNamespace(execute=True, alarm=False, outcome="EXECUTE", proposal=None, why=None, live=True)
    assert h._execute_after_gate(_tv_cmd(), lambda: SimpleNamespace(host=None), verdict) == "Громкость 5."
    assert len(seen) == 1 and seen[0].verdict is verdict


def test_pkg1_d6_shadow_run_failure_is_logged(live_no_shadow, monkeypatch, caplog):
    h, seen = live_no_shadow

    def boom(command):
        raise RuntimeError("injected")
    monkeypatch.setattr(h, "_ShadowRun", boom)
    with caplog.at_level(logging.WARNING, logger=h.logger.name):
        out = h._execute_after_gate(_tv_cmd(), lambda: SimpleNamespace(host=None), None)
    assert out == "Громкость 5."
    assert seen == []
    assert any("RuntimeError" in r.getMessage() for r in caplog.records)
