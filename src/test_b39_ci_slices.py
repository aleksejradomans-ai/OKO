"""B39 CI slices (audit B37/B38 look-ahead; Operator Q2=[1] 12.12).
CI-1L slice 2: pytest-linux runs at 45 (workflow + PINS), TIMEOUT_NEXT is empty again -- 30 and every other value red.
Windows split slice 1: the workflow keeps the serial `pytest src`; pytest-xdist is installed in both jobs and pinned in
requirements.lock; exactly ONE next text of the critical step pytest-windows / pytest src is pre-accepted -- the same
command with `-n 2`. Liars: -n 4 / -n auto / a linux -n 2 / xdist unpinned stay red or are caught here."""
from __future__ import annotations

from pathlib import Path

import pytest

import workflow_guard as wg
from test_b36_ci1_timeout_next import WF, _probs, _with_timeout

ROOT = Path(__file__).resolve().parents[1]
SERIAL = "          python -m pytest src -q -p no:cacheprovider -rxs --durations=30 --junitxml=pytest_src.xml > pytest_src.txt 2>&1\n"


def _windows_pytest(text: str, new: str) -> str:
    head, sep, tail = text.partition("  pytest-linux:")
    assert head.count(SERIAL) == 1
    return head.replace(SERIAL, new) + sep + tail


def _linux_pytest(text: str, new: str) -> str:
    head, sep, tail = text.partition("  pytest-linux:")
    assert tail.count(SERIAL) == 1
    return head + sep + tail.replace(SERIAL, new)


def test_b39_ci1l_slice2_linux_at_45_in_workflow_and_pins():
    text = WF.read_text(encoding="utf-8")
    assert "    runs-on: ubuntu-latest\n    timeout-minutes: 45\n" in text
    assert wg.PINS[".github/workflows/pytest.yml"]["jobs"]["pytest-linux"]["timeout"] == "45"
    assert wg.TIMEOUT_NEXT == {}
    assert _probs(text) == []


@pytest.mark.parametrize("value", ["30", "40", "44", "46", "60"])
def test_b39_ci1l_liar_other_linux_values_red_again(value):
    assert any("pytest-linux: job timeout changed" in p for p in _probs(_with_timeout("pytest-linux", value)))


def test_b39_win_split_slice1_workflow_still_serial_and_xdist_pinned():
    text = WF.read_text(encoding="utf-8")
    assert text.count(SERIAL) == 2 and " -n " not in text and "pytest-xdist" not in text
    assert wg.check_semantics(text) == []
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
    assert "pytest-xdist==3.9.0" in lock and "execnet==2.1.2" in lock


def test_b39_win_split_slice1_next_install_line_pre_accepted_once():
    text = WF.read_text(encoding="utf-8")
    assert wg.PIP_LINE_NEXT == (wg.PIP_LINE + " pytest-xdist",)
    nxt = text.replace("PyQt6 pymupdf\n", "PyQt6 pymupdf pytest-xdist\n")
    assert nxt != text and wg.check_semantics(nxt) == []


@pytest.mark.parametrize("extra", [" pytest-xdist pytest-randomly", " pytest-xdist==99", " pytest-rerunfailures"])
def test_b39_win_split_liar_other_install_lines_stay_red(extra):
    bad = WF.read_text(encoding="utf-8").replace("PyQt6 pymupdf\n", "PyQt6 pymupdf" + extra + "\n")
    assert any("package install line differs" in p for p in wg.check_semantics(bad))


def test_b39_win_split_slice1_minus_n_2_is_pre_accepted():
    new = SERIAL.replace("python -m pytest src -q", "python -m pytest src -n 2 -q")
    assert _probs(_windows_pytest(WF.read_text(encoding="utf-8"), new)) == []
    assert set(wg.RUN_SHA_NEXT) == {("pytest-windows", "pytest src")} and len(wg.RUN_SHA_NEXT[("pytest-windows", "pytest src")]) == 1


@pytest.mark.parametrize("flag", ["-n 4", "-n auto", "-n 2 -x", "-n 2 --deselect src/test_bot.py"])
def test_b39_win_split_liar_other_windows_texts_stay_red(flag):
    new = SERIAL.replace("python -m pytest src -q", f"python -m pytest src {flag} -q")
    assert any("run text of a critical step changed" in p for p in _probs(_windows_pytest(WF.read_text(encoding="utf-8"), new)))


def test_b39_win_split_liar_linux_minus_n_2_stays_red():
    new = SERIAL.replace("python -m pytest src -q", "python -m pytest src -n 2 -q")
    assert any("pytest-linux/pytest src: run text of a critical step changed" in p
               for p in _probs(_linux_pytest(WF.read_text(encoding="utf-8"), new)))
