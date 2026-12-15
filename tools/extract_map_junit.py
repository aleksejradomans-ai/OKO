"""extract_map_junit.py -- B41 D-1 (Operator R6=1, R8=1): the control-map fixture src/control_map_junit/<platform>.xml
from the REAL JUnit reports of one CI run, without hand-made values.

  python tools/extract_map_junit.py --map docs/control_map.csv --platform windows \
      --junit <pytest_src.xml> [--junit <pytest_extra.xml>] --run-id <CI run id> --run-sha <40-hex sha> \
      --out src/control_map_junit/windows.xml

Input: the JUnit files of the artifact pytest-reports-<platform> of ONE CI run (the files the job control-map reads).
Output: one testcase per test of the map (column tests of every row, test node ids as in the map), in the order of the
map, written as `<testcase classname="..." name="..." />` for a pass and with the report's own child element for any
other outcome (skipped / failure / error); no time, hostname or timestamp attributes; second line =
`<!-- control map fixture, <platform>: ... run <id> (sha <sha>) ... -->` (src/test_verify_control_map.py checks it).
Refusal (exit 3, nothing written):
  - a test of the map is not in the reports ("absent is not PASS");
  - a test of the map is not PASS and is not a SKIP named in known_gap of its row (verify_control_map's own rule);
  - --run-sha is not 40 hex digits, --platform is not windows / linux, a report cannot be parsed.
Standard library only; reads tools/verify_control_map.py for nodeid_key / junit_cases (one rule for both)."""
from __future__ import annotations

import argparse
import csv
import io
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).resolve().parent


def _load_verifier():
    """B42: tools/verify_control_map.py loaded by its path, WITHOUT putting tools/ first on sys.path (that shadowed
    src/weakening_guard.py by tools/weakening_guard.py for every later import of the process -- seen as an
    order-dependent red of src/test_verify_control_map.py after this module was imported)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("oko_verify_control_map_tool", HERE / "verify_control_map.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


V = _load_verifier()

PLATFORMS = ("windows", "linux")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_CHILD = ("skipped", "failure", "error")


def map_tests(map_csv: Path) -> list:
    """[(row id, test node id, known_gap text)] in the order of the map."""
    rows = csv.DictReader(io.StringIO(Path(map_csv).read_text(encoding="utf-8-sig")))
    out, seen = [], set()
    for r in rows:
        for t in [x.strip() for x in (r.get("tests") or "").split(";") if x.strip()]:
            if t not in seen:
                seen.add(t)
                out.append((r["id"], t, r.get("known_gap") or ""))
    return out


def report_cases(paths: list) -> dict:
    """{(classname, name): (status, child element or None)}; a repeated case keeps the worst outcome."""
    rank = {"PASS": 0, "SKIP": 1, "XFAIL": 2, "XPASS": 3, "FAIL": 4, "ERROR": 5}
    res: dict = {}
    for p in paths:
        for tc in ET.parse(str(p)).getroot().iter("testcase"):
            st, child = "PASS", None
            for ch in tc:
                if ch.tag in _CHILD:
                    child = ch
                    st = {"skipped": "SKIP", "failure": "FAIL", "error": "ERROR"}[ch.tag]
            key = (tc.get("classname", ""), tc.get("name", ""))
            if key not in res or rank[st] > rank[res[key][0]]:
                res[key] = (st, child)
    return res


def matching(cases: dict, nodeid: str) -> list:
    """The report cases of one map test by the rule of verify_control_map.test_status (a node id without [..] = every
    parameter of the test), in report order."""
    cls, name = V.nodeid_key(nodeid)
    if "[" in name:
        want = V._unesc(name)
        return [k for k in cases if k[0] == cls and V._unesc(k[1]) == want]
    return [k for k in cases if k[0] == cls and (k[1] == name or k[1].startswith(name + "["))]


def _child_xml(ch) -> str:
    attrs = "".join(f" {k}={quoteattr(v)}" for k, v in sorted(ch.attrib.items()) if k in ("type", "message"))
    return f"<{ch.tag}{attrs} />"


def cases_sha16(lines: list) -> str:
    """B42 NOTE-18 (audit B41): digest of the testcase lines of a fixture in file order (sha256 of the lines joined by
    a line feed, first 16 hex). Written on the testsuite line; the test recomputes it from the body, so a hand edit of
    any testcase line (or a count that no longer fits) is red, not only a changed header."""
    import hashlib
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:16]


def build(map_csv: Path, platform: str, junit: list, run_id: str, run_sha: str) -> tuple:
    """-> (xml text, [problems]); problems non-empty = refuse."""
    probs = []
    if platform not in PLATFORMS:
        probs.append(f"platform {platform!r} not in {PLATFORMS}")
    if not _SHA_RE.match(run_sha or ""):
        probs.append("run sha is not 40 hex digits")
    if not re.match(r"^\d+$", str(run_id or "")):
        probs.append("run id is not a number")
    try:
        cases = report_cases(junit)
    except (OSError, ET.ParseError) as e:
        return "", probs + [f"report unreadable: {type(e).__name__}"]
    lines, done = [], set()
    for rid, t, gap in map_tests(map_csv):
        keys = matching(cases, t)
        if not keys:
            probs.append(f"{rid} {t}: absent from the report")
            continue
        for key in keys:
            st, child = cases[key]
            if st == "SKIP" and not V._gap_names(gap, t):
                probs.append(f"{rid} {t} ({key[1]}): SKIP not named in known_gap")
            elif st not in ("PASS", "SKIP"):
                probs.append(f"{rid} {t} ({key[1]}): {st}")
            if key in done:
                continue
            done.add(key)
            cls, name = key
            if child is None:
                lines.append(f"<testcase classname={quoteattr(cls)} name={quoteattr(name)} />")
            else:
                lines.append(f"<testcase classname={quoteattr(cls)} name={quoteattr(name)}>{_child_xml(child)}</testcase>")
    head = (f"<!-- control map fixture, {platform}: testcases of docs/control_map.csv extracted by tools/extract_map_junit.py "
            f"from the JUnit report pytest-reports-{platform} of CI run {run_id} (sha {run_sha}) -->")
    text = "\n".join(['<?xml version="1.0" encoding="utf-8"?>', head,
                      f'<testsuites name="pytest tests"><testsuite name="pytest" tests="{len(lines)}" '
                      f'cases_sha16="{cases_sha16(lines)}">']
                     + lines + ["</testsuite></testsuites>", ""])
    return text, probs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--map", required=True)
    ap.add_argument("--platform", required=True)
    ap.add_argument("--junit", action="append", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--run-sha", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    text, probs = build(Path(a.map), a.platform, [Path(x) for x in a.junit], a.run_id, a.run_sha)
    if probs:
        for p in probs:
            print(f"EXTRACT problem {p}")
        print(f"EXTRACT REFUSED problems={len(probs)} (nothing written)")
        return 3
    Path(a.out).write_text(text, encoding="utf-8", newline="\n")
    print(f"EXTRACT ok platform={a.platform} cases={text.count('<testcase ')} run={a.run_id} sha={a.run_sha[:12]} -> {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
