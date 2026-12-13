"""B36 CI-1 slice 1 -> B37 slice 2: the workflow runs pytest-windows at 45 (pinned in PINS); TIMEOUT_NEXT is empty, so
the old 30 and every other value are red again. Liars: any other value / job stays red."""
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
    """B38 CI-1L slice 1: pytest-linux 45 is the ONE pre-accepted next value (test_b38_ci1l_timeout_next.py); every
    other linux value stays red -- 46 is checked here in place of 45."""
    assert any("pytest-linux: job timeout changed" in p for p in _probs(_with_timeout("pytest-linux", "46")))


def test_b36_ci1_next_is_exactly_one_value_for_one_job():
    """B37 slice 2 spent the windows value; B38 CI-1L slice 1 pre-accepted linux 45; B39 slice 2 spent it -- nothing is
    pre-accepted any more."""
    assert wg.TIMEOUT_NEXT == {}


def test_b37_ci1_slice2_workflow_is_at_45_and_30_is_red_again():
    text = WF.read_text(encoding="utf-8")
    assert wg.PINS[".github/workflows/pytest.yml"]["jobs"]["pytest-windows"]["timeout"] == "45"
    assert "    runs-on: windows-latest\n    timeout-minutes: 45\n" in text
    assert any("pytest-windows: job timeout changed: '30'" in p for p in _probs(_with_timeout("pytest-windows", "30")))
