"""B36 CI-1 slice 1: workflow_guard pre-accepts ONLY pytest-windows timeout 45 (TIMEOUT_NEXT); the workflow itself
stays at 30 in B36 (the guard of the published base judges it). Liars: any other value / job stays red."""
from __future__ import annotations

from pathlib import Path

import pytest

import workflow_guard as wg

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows" / "pytest.yml"


def _with_timeout(job: str, value: str) -> str:
    text = WF.read_text(encoding="utf-8")
    lines = text.split("\n")
    inside = False
    for i, ln in enumerate(lines):
        if ln.startswith(f"  {job}:"):
            inside = True
        elif inside and ln.startswith("  ") and not ln.startswith("    ") and ln.strip():
            inside = False
        if inside and ln.strip().startswith("timeout-minutes:"):
            lines[i] = ln[: ln.index("timeout-minutes:")] + f"timeout-minutes: {value}"
            return "\n".join(lines)
    raise AssertionError(f"no timeout-minutes in job {job}")


def _probs(text: str) -> list:
    return wg.check_structure(text, wg.PINS[".github/workflows/pytest.yml"])


def test_b36_ci1_published_workflow_is_clean():
    assert _probs(WF.read_text(encoding="utf-8")) == []


def test_b36_ci1_windows_45_is_pre_accepted():
    assert _probs(_with_timeout("pytest-windows", "45")) == []


@pytest.mark.parametrize("value", ["44", "46", "60", "90"])
def test_b36_ci1_other_windows_timeouts_stay_red(value):
    assert any("pytest-windows: job timeout changed" in p for p in _probs(_with_timeout("pytest-windows", value)))


def test_b36_ci1_linux_45_stays_red():
    assert any("pytest-linux: job timeout changed" in p for p in _probs(_with_timeout("pytest-linux", "45")))


def test_b36_ci1_next_is_exactly_one_value_for_one_job():
    assert wg.TIMEOUT_NEXT == {"pytest-windows": frozenset({"45"})}
