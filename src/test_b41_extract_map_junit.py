"""B41 D-1 (Operator R6=1): tools/extract_map_junit.py builds the control-map fixture from real JUnit reports only --
absent / failing / unexplained-skip map tests refuse (nothing written), parameters follow the rule of
verify_control_map.test_status, the header names platform, run and sha and carries no hostname / timestamp."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
import importlib.util  # noqa: E402 -- B42: the tool by path, tools/ never first on sys.path (shadowed src modules)
_spec = importlib.util.spec_from_file_location("oko_extract_map_junit_tool", ROOT / "tools" / "extract_map_junit.py")
X = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(X)

SHA = "3bd8a205e470dd469e6a4ebac4bb3337ad1911d3"
HEAD = "id,implementation,tests,evidence,scope,known_gap\n"


def _map(tmp_path, tests, gap=""):
    p = tmp_path / "map.csv"
    p.write_text(HEAD + f'INV-01,src/m.py::f,{";".join(tests)},behavior,"s","{gap}"\n', encoding="utf-8")
    return p


def _junit(tmp_path, body, name="r.xml"):
    p = tmp_path / name
    p.write_text('<?xml version="1.0"?><testsuites><testsuite name="pytest" hostname="PC-1" timestamp="2026">'
                 + body + "</testsuite></testsuites>", encoding="utf-8")
    return p


def test_b41_d1_pass_and_parameters_written_in_map_order(tmp_path):
    m = _map(tmp_path, ["src/test_a.py::test_x", "src/test_a.py::test_p"])
    j = _junit(tmp_path, '<testcase classname="src.test_a" name="test_p[1]" time="0.1" hostname="h"/>'
                         '<testcase classname="src.test_a" name="test_x" time="0.2"/>'
                         '<testcase classname="src.test_a" name="test_p[2]" time="0.1"/>'
                         '<testcase classname="src.test_a" name="test_other"/>')
    text, probs = X.build(m, "windows", [j], "49157867845", SHA)
    assert probs == []
    lines = text.splitlines()
    assert "control map fixture, windows:" in lines[1] and "run 49157867845" in lines[1] and SHA in lines[1]
    assert "hostname" not in text and "timestamp" not in text and "time=" not in text and "test_other" not in text
    assert lines[3:6] == ['<testcase classname="src.test_a" name="test_x" />',
                          '<testcase classname="src.test_a" name="test_p[1]" />',
                          '<testcase classname="src.test_a" name="test_p[2]" />']


@pytest.mark.parametrize("body,why", [
    ("", "absent from the report"),
    ('<testcase classname="src.test_a" name="test_x"><failure message="x"/></testcase>', ": FAIL"),
    ('<testcase classname="src.test_a" name="test_x"><error message="x"/></testcase>', ": ERROR"),
    ('<testcase classname="src.test_a" name="test_x"><skipped message="win only"/></testcase>', "SKIP not named"),
    ('<testcase classname="src.test_a" name="test_x[1]"/><testcase classname="src.test_a" name="test_x[2]">'
     '<failure message="x"/></testcase>', ": FAIL"),
])
def test_b41_d1_liar_bad_report_refuses_and_writes_nothing(tmp_path, body, why):
    m = _map(tmp_path, ["src/test_a.py::test_x"])
    out = tmp_path / "out.xml"
    rc = X.main(["--map", str(m), "--platform", "linux", "--junit", str(_junit(tmp_path, body)),
                 "--run-id", "1", "--run-sha", SHA, "--out", str(out)])
    assert rc == 3 and not out.exists()
    _t, probs = X.build(m, "linux", [_junit(tmp_path, body)], "1", SHA)
    assert any(why in p for p in probs), probs


def test_b41_d1_skip_named_in_known_gap_is_kept_with_its_reason(tmp_path):
    m = _map(tmp_path, ["src/test_a.py::test_x"], gap="test_x is Windows only")
    j = _junit(tmp_path, '<testcase classname="src.test_a" name="test_x"><skipped type="pytest.skip" '
                         'message="ACL Windows"/></testcase>')
    text, probs = X.build(m, "linux", [j], "1", SHA)
    assert probs == []
    assert '<testcase classname="src.test_a" name="test_x"><skipped message="ACL Windows" type="pytest.skip" />' \
           '</testcase>' in text


@pytest.mark.parametrize("plat,rid,sha", [("mac", "1", SHA), ("linux", "x1", SHA), ("linux", "1", SHA[:12]),
                                          ("linux", "1", SHA.upper())])
def test_b41_d1_liar_bad_arguments_refuse(tmp_path, plat, rid, sha):
    m = _map(tmp_path, ["src/test_a.py::test_x"])
    j = _junit(tmp_path, '<testcase classname="src.test_a" name="test_x"/>')
    _t, probs = X.build(m, plat, [j], rid, sha)
    assert probs


def test_b41_d1_repo_fixture_comes_from_the_extractor_of_one_run():
    for p in ("windows", "linux"):
        head = (ROOT / "src" / "control_map_junit" / f"{p}.xml").read_text(encoding="utf-8").splitlines()[1]
        assert f"control map fixture, {p}:" in head and "tools/extract_map_junit.py" in head
        assert "run 51410132668" in head and "854e6a16557d4e70ad6fa7f3133fc3642583d1e2" in head   # B45d: CI of B45c
