"""B38 CI-1L slice 1 (audit B37 look-ahead: pytest-linux 24:51 of its 30-minute limit). The workflow is unchanged
(linux 30, pinned); exactly one next value is pre-accepted: pytest-linux 45. Liars: any other linux value, any other job,
or a workflow already changed in this slice."""
from __future__ import annotations

from pathlib import Path

import pytest

import workflow_guard as wg
from test_b36_ci1_timeout_next import WF, _probs, _with_timeout


def test_b38_ci1l_published_workflow_unchanged_linux_still_30():
    text = WF.read_text(encoding="utf-8")
    assert _probs(text) == []
    assert wg.PINS[".github/workflows/pytest.yml"]["jobs"]["pytest-linux"]["timeout"] == "30"
    assert "    runs-on: ubuntu-latest\n    timeout-minutes: 30\n" in text


def test_b38_ci1l_linux_45_is_pre_accepted():
    assert _probs(_with_timeout("pytest-linux", "45")) == []


@pytest.mark.parametrize("value", ["29", "31", "44", "46", "60", "90"])
def test_b38_ci1l_other_linux_timeouts_stay_red(value):
    assert any("pytest-linux: job timeout changed" in p for p in _probs(_with_timeout("pytest-linux", value)))


@pytest.mark.parametrize("job,value", [("pytest-windows", "30"), ("pytest-windows", "60"), ("control-map", "45")])
def test_b38_ci1l_other_jobs_stay_red(job, value):
    assert any(f"{job}: job timeout changed" in p for p in _probs(_with_timeout(job, value)))


def test_b38_ci1l_exactly_one_value_for_one_job():
    assert wg.TIMEOUT_NEXT == {"pytest-linux": ("45",)}
