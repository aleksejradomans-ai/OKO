"""B42 S8: small findings of audit B41, each closed as a class with its liar.
NOTE-16: sigma_gate.live_enabled -- the Sigma module not importable must mean LIVE (fail closed); mutation F01
         (-> False) survived because no test made the import fail.
NOTE-17: OKO_SIGMA_PARAMS_PATH moved the thresholds of a LIVE gate out from under the guard (config/sigma_params.json
         is guarded, K-4); at live the override is ignored (and logged), in shadow mode it still works (tests).
NOTE-18: the D-1 liar looked only at the header of the control-map fixture; the fixture now carries the digest of its
         testcase lines (cases_sha16) and the count, recomputed here from the body -- a hand edit of any line is red.
NOTE-20: a spent one-shot pass (PASS_RETRY = 1) is refused as retry_needs_new_pass, not as "used or unknown".
NOTE-21: docs/CONTROL_MAP.md names the published base it was generated on, never "(SHA не задан)"."""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

import pytest

import sigma_gate

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ NOTE-16
def _isolated(tmp_path, code: str, with_sigma_live: bool) -> str:
    """Runs code in a fresh interpreter whose only import root is a copy of the gate (+ the kernel it imports, + the
    Sigma module when asked): an absent Sigma module is a REAL ImportError, not a patched import."""
    import shutil
    import subprocess
    d = tmp_path / "iso"
    d.mkdir()
    for m in ("sigma_gate.py", "abstraction_layer.py") + (("sigma_live.py",) if with_sigma_live else ()):
        shutil.copy(ROOT / "src" / m, d / m)
    import os
    env = dict(os.environ)                       # SYSTEMROOT etc. stay (Windows); -I ignores PYTHON* variables
    env.pop("OKO_SIGMA_LIVE", None)
    r = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(d)!r}); " + code],
                       capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert r.returncode == 0, r.stderr[-800:]
    return r.stdout.strip()


def test_b42_note16_liar_sigma_module_not_importable_means_live(tmp_path):
    assert _isolated(tmp_path, "import sigma_gate; print(sigma_gate.live_enabled())", False) == "True"


def test_b42_note16_importable_module_decides_by_the_flag(monkeypatch):
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)
    assert sigma_gate.live_enabled() is False
    monkeypatch.setenv("OKO_SIGMA_LIVE", "1")
    assert sigma_gate.live_enabled() is True


# ------------------------------------------------------------------ NOTE-17
def test_b42_note17_liar_params_override_is_ignored_at_live(monkeypatch, tmp_path, caplog):
    weak = tmp_path / "weak_params.json"
    weak.write_text("{}", encoding="utf-8")
    monkeypatch.setenv(sigma_gate.PARAMS_ENV, str(weak))
    monkeypatch.setenv("OKO_SIGMA_LIVE", "1")
    caplog.set_level("WARNING", logger="oko.sigma_gate")
    assert sigma_gate.params_path_now() == sigma_gate.DEFAULT_PARAMS
    assert any("ignored at live" in r.getMessage() for r in caplog.records)
    sigma_gate.reset()
    g = sigma_gate.get_gate(tmp_path / "sigma_shadow.jsonl")
    assert g.params_path == sigma_gate.DEFAULT_PARAMS
    sigma_gate.reset()


def test_b42_note17_shadow_mode_override_still_works(monkeypatch, tmp_path):
    p = tmp_path / "p.json"
    monkeypatch.setenv(sigma_gate.PARAMS_ENV, str(p))
    monkeypatch.delenv("OKO_SIGMA_LIVE", raising=False)
    assert sigma_gate.params_path_now() == p


# ------------------------------------------------------------------ NOTE-18
_CASE = re.compile(r"^<testcase .*$")


def fixture_check(text: str) -> list:
    """Problems of one fixture text: count / digest of the testcase lines vs the testsuite line. Pure (liars below)."""
    lines = text.splitlines()
    cases = [ln for ln in lines if _CASE.match(ln)]
    m = re.search(r'<testsuite name="pytest" tests="(\d+)" cases_sha16="([0-9a-f]{16})">', text)
    if not m:
        return ["no testsuite line with tests= and cases_sha16="]
    out = []
    if int(m.group(1)) != len(cases):
        out.append(f"tests={m.group(1)} but {len(cases)} testcase lines")
    if hashlib.sha256("\n".join(cases).encode("utf-8")).hexdigest()[:16] != m.group(2):
        out.append("cases_sha16 does not match the testcase lines")
    return out


@pytest.mark.parametrize("plat", ["windows", "linux"])
def test_b42_note18_repo_fixture_body_matches_its_digest_and_count(plat):
    text = (ROOT / "src" / "control_map_junit" / f"{plat}.xml").read_text(encoding="utf-8")
    assert fixture_check(text) == []


def test_b42_note18_extractor_and_checker_use_one_digest_rule():
    import importlib.util
    spec = importlib.util.spec_from_file_location("oko_extract_map_junit_tool_s8", ROOT / "tools" / "extract_map_junit.py")
    x = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(x)
    lines = ['<testcase classname="src.a" name="t1" />', '<testcase classname="src.a" name="t2" />']
    assert x.cases_sha16(lines) == hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]
    text = "\n".join(['<testsuite name="pytest" tests="2" cases_sha16="' + x.cases_sha16(lines) + '">'] + lines)
    assert fixture_check(text) == []


@pytest.mark.parametrize("how", ["edit_a_line", "drop_a_line", "add_a_line", "skip_turned_pass"])
def test_b42_note18_liar_hand_edited_fixture_is_found(how):
    text = (ROOT / "src" / "control_map_junit" / "windows.xml").read_text(encoding="utf-8")
    lines = text.splitlines()
    i = next(k for k, ln in enumerate(lines) if _CASE.match(ln))
    if how == "edit_a_line":
        lines[i] = lines[i].replace('name="', 'name="x', 1)
    elif how == "drop_a_line":
        del lines[i]
    elif how == "add_a_line":
        lines.insert(i, '<testcase classname="src.test_zz" name="test_invented" />')
    else:
        j = next((k for k, ln in enumerate(lines) if "<skipped" in ln), None)
        if j is None:
            lines[i] = lines[i] + " "
        else:
            lines[j] = re.sub(r"><skipped.*</testcase>$", " />", lines[j])
    assert fixture_check("\n".join(lines)) != []


# ------------------------------------------------------------------ NOTE-20
def test_b42_note20_spent_pass_is_refused_under_its_own_name(tmp_path):
    """The pass book is used only inside the gate (B34 tripwire): the check runs in a fresh interpreter on a copy."""
    code = ("import sigma_gate as g; mint, consume, close = g._pass_book(); p = mint('h', (('volume', 10),), 1000.0); "
            "a = consume(p, ('volume', 10), 1000.5); b = consume(p, ('volume', 10), 1000.6); "
            "c = consume(p, ('volume', 10), 1000.7); q = mint('h', (('volume', 10),), 1000.0); close(q); "
            "d = consume(q, ('volume', 10), 1000.1); print(a, b, c, d)")
    assert _isolated(tmp_path, code, True) == "None retry_needs_new_pass pass_used_or_unknown pass_used_or_unknown"


# ------------------------------------------------------------------ NOTE-21
def test_b42_note21_control_map_names_the_published_base():
    head = (ROOT / "docs" / "CONTROL_MAP.md").read_text(encoding="utf-8").splitlines()[4]
    assert "SHA не задан" not in head and re.search(r"\b[0-9a-f]{40}\b", head)
