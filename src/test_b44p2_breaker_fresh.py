"""B44 часть 2, B44-1 (аудит B44 ч.1, MEDIUM): после восстановления предохранитель решает только по событиям
ПОСЛЕ восстановления (хвост min(fresh, окно) проверенных событий), а не по всему окну с нарушениями до восстановления.

Инвариант класса: нарушения, записанные до перехода в CLOSED через пробы, не голосуют за повторное размыкание.
Противовес (без ослабления): свежие нарушения по-прежнему размыкают при доле >= порога и выборке >= min_sample.
Часы ручные, LLM и сеть не используются.
"""
from __future__ import annotations

import asyncio

import pytest


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _recovered(monkeypatch, dirty=100, window=100):
    """Окно забито нарушениями -> OPEN -> cooldown -> 2 успешные пробы -> CLOSED (параметры как governor.py:439)."""
    import src.circuit_breaker as cbm
    from src.circuit_breaker import BreakerState, CircuitBreaker
    from src.monitor import ComplianceEvent as E, ComplianceMonitor

    clock = _Clock()
    monkeypatch.setattr(cbm, "_now", clock)
    m = ComplianceMonitor(window_size=window)
    b = CircuitBreaker(m, error_threshold=0.5, min_sample=10, cooldown_s=60.0)
    for _ in range(dirty):
        m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == BreakerState.OPEN
    clock.t += 61
    assert asyncio.run(b.guard()) == BreakerState.HALF_OPEN
    b.record_probe_result(True)
    b.record_probe_result(True)
    assert asyncio.run(b.guard()) == BreakerState.CLOSED
    return m, b, E, BreakerState


def _feed(m, b, events):
    """Подаёт события по одному, guard() после каждого; возвращает число размыканий."""
    opens = 0
    for e in events:
        m.record_event(e)
        if asyncio.run(b.guard()).value == "OPEN":
            opens += 1
    return opens


def test_b44_1_mixed_window_fresh_pass_never_reopens(monkeypatch):
    # Лжец аудитора: 100 VIOLATION, восстановление, затем только PASS -> CLOSED навсегда.
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.PASS] * 10) == 0
    assert asyncio.run(b.guard()) == S.CLOSED
    assert m.get_error_rate() >= 0.5                     # окно объективно «грязное» (90 из 100)
    assert _feed(m, b, [E.PASS] * 200) == 0               # окно полностью сменилось -- ни одного размыкания
    assert asyncio.run(b.guard()) == S.CLOSED


@pytest.mark.parametrize("fresh_pass", [10, 11, 25, 49, 89])
def test_b44_1_no_reopen_at_any_fresh_count_below_window(monkeypatch, fresh_pass):
    # Форма класса: любая длина свежего хвоста, пока старые нарушения ещё в окне.
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.PASS] * fresh_pass) == 0


def test_b44_1_unchecked_in_fresh_tail_skipped(monkeypatch):
    # UNCHECKED не входит ни в свежую выборку, ни в долю: 10 PASS вперемешку с 10 UNCHECKED -> CLOSED.
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.PASS, E.UNCHECKED] * 10) == 0
    assert asyncio.run(b.guard()) == S.CLOSED


def test_b44_1_fresh_violations_still_open(monkeypatch):
    # Противовес: свежая доля нарушений >= порога -> OPEN (решение не ослаблено).
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.PASS, E.VIOLATION] * 4 + [E.PASS]) == 0      # 9 свежих: grace
    m.record_event(E.VIOLATION)                                         # 10 свежих, 5 нарушений = 0.5
    assert asyncio.run(b.guard()) == S.OPEN


def test_b44_1_fresh_below_threshold_stays_closed(monkeypatch):
    # 10 свежих, 4 нарушения (0.4 < 0.5) -> CLOSED, хотя окно в целом 94 % нарушений.
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.VIOLATION] * 4 + [E.PASS] * 6) == 0
    assert m.get_error_rate() > 0.9


def test_b44_1_late_degradation_after_fresh_pass_opens(monkeypatch):
    # Хвост растёт с fresh: 10 PASS, затем нарушения; при 10 PASS + 10 VIOLATION (0.5) -> OPEN.
    m, b, E, S = _recovered(monkeypatch)
    assert _feed(m, b, [E.PASS] * 10 + [E.VIOLATION] * 9) == 0
    m.record_event(E.VIOLATION)
    assert asyncio.run(b.guard()) == S.OPEN


def test_b44_1_small_window_tail_capped_by_window(monkeypatch):
    # Окно меньше свежей выборки: хвост = всё окно, старые нарушения вытеснены -> поведение как без grace.
    m, b, E, S = _recovered(monkeypatch, dirty=20, window=20)
    assert _feed(m, b, [E.PASS] * 30) == 0
    assert _feed(m, b, [E.VIOLATION] * 9) == 0            # 11 PASS + 9 VIOLATION в окне 20 -> 0.45
    m.record_event(E.VIOLATION)                           # 10/20 = 0.5
    assert asyncio.run(b.guard()) == S.OPEN


def test_b44_1_monitor_recent_checked_stats():
    from src.monitor import ComplianceEvent as E, ComplianceMonitor

    m = ComplianceMonitor(window_size=10)
    for e in [E.VIOLATION] * 6 + [E.PASS, E.UNCHECKED, E.VIOLATION, E.PASS]:
        m.record_event(e)
    assert m.get_recent_checked_stats(0) == (0, 0.0)
    assert m.get_recent_checked_stats(2) == (2, 0.5)      # PASS, VIOLATION (UNCHECKED пропущен)
    assert m.get_recent_checked_stats(3) == (3, 1 / 3)
    assert m.get_recent_checked_stats(50) == (9, 7 / 9)   # ограничено окном


def test_b44_1_fresh_tail_needs_min_sample_checked_in_window(monkeypatch):
    # Согласованность с d3: свежих проверенных >= min_sample по счёту, но в окне их меньше (вытеснены UNCHECKED)
    # -> выборки нет, не размыкаем даже при 100 % нарушений в хвосте.
    m, b, E, S = _recovered(monkeypatch, dirty=12, window=12)
    assert _feed(m, b, [E.VIOLATION, E.UNCHECKED] * 10) == 0
    assert m.get_recent_checked_stats(10) == (6, 1.0)
