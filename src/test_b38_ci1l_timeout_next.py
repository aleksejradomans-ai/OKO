"""B38 CI-1L slice 1 (audit B37 look-ahead: pytest-linux 24:51 of its 30-minute limit) pre-accepted exactly one next
value: pytest-linux 45. B39 slice 2 put 45 into the workflow (test_b39_ci_slices.py); the tests below stay true: 45 is
clean, every other linux value and every other job stays red. The two slice-1-only tests (workflow still 30, TIMEOUT_NEXT
== linux 45) were removed in B39 -- their statements are no longer true by design."""
from __future__ import annotations

from pathlib import Path

import pytest

import workflow_guard as wg
from test_b36_ci1_timeout_next import WF, _probs, _with_timeout


def test_b38_ci1l_linux_45_is_pre_accepted():
    assert _probs(_with_timeout("pytest-linux", "45")) == []


@pytest.mark.parametrize("value", ["29", "31", "44", "46", "60", "90"])
def test_b38_ci1l_other_linux_timeouts_stay_red(value):
    assert any("pytest-linux: job timeout changed" in p for p in _probs(_with_timeout("pytest-linux", value)))


@pytest.mark.parametrize("job,value", [("pytest-windows", "30"), ("pytest-windows", "60"), ("control-map", "45")])
def test_b38_ci1l_other_jobs_stay_red(job, value):
    assert any(f"{job}: job timeout changed" in p for p in _probs(_with_timeout(job, value)))
