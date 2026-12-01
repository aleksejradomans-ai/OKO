"""Мутационный smoke красной зоны для сторожа ослабления (B33 H2.7): известные порчи обязаны давать находку.

  python tools/guard_mutation_smoke.py [--root .]

База -- файлы рабочего дерева (в CI = проверяемый снимок); каждая мутация меняет ОДИН файл в памяти и прогоняет
src/weakening_guard.py (compare -- тестовые файлы, compare_guarded -- охраняемая зона) с ПУСТЫМ списком разрешений.
Мутация не поймана (ни одной находки нужного вида) -- код возврата 1. Контроль: без мутаций находок 0.
Мутации (аудит B32h, H2): три assert -> `assert True` в test_b08e_P4_volume_above_15_refused_before_send; у INV-19 в
docs/control_map.csv остаётся 1 тест из 5; произвольный known_gap у строки PASS (INV-05 у аудита, с B33 v2 -- INV-07); плюс `assert x or True`, удалённый тест,
новый skip, правки conftest.py / pytest.ini / workflow (`if: false` у шага) / config/net_direct_registry.json /
tools/verify_control_map.py / src/test_ci_gate.py, падение PASS в docs/CONTROL_MAP.md; B33 v2 попытка 2 (ревизор G2):
в test_b06d2 значение "111" подменено на pytest.param("abc", id="111") -- node ID тот же, вид changed_param.
Ничего не пишет на диск. Печатает `SMOKE <имя> caught=yes|no kinds=<виды>` и итог
`SMOKE_SUMMARY mutants=<n> caught=<n> control_findings=<n>`. Только стандартная библиотека.

B34 (principle P4 -- guard the OBJECT, test the CLASS): + the audit B33a reproductions (m1: is_host takes a digit
string + an early `if isinstance(uid, str): return` in test_d2_only_exact_int_id_is_host; s2: `exit 0` instead of
pytest's code; s3: a step that edits pytest_src.xml before the upload) and CLASS GENERATORS that build NEW mutations
of the same class every run: --gen-seed N (default 43) -> 20 early exits at a random place before the first check of
random red-zone map tests (random form, random alias / variable names), 20 random swallowings / report writes in
random steps of the workflow. Every generated mutant must be caught (early_exit / workflow problem)."""
from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import weakening_guard as wg  # noqa: E402
import map_body_guard as mb  # noqa: E402  (B34 A1)
import workflow_guard as wfg  # noqa: E402  (B34 A4)

RED_TEST = "src/test_b08e.py"
RED_FN = "test_b08e_P4_volume_above_15_refused_before_send"
FILES = (RED_TEST, "docs/control_map.csv", "docs/CONTROL_MAP.md", "conftest.py", "src/conftest.py", "pytest.ini",
         ".github/workflows/pytest.yml", "config/net_direct_registry.json", "tools/verify_control_map.py",
         "src/test_ci_gate.py", "src/test_b06d2.py", "docs/INVARIANTS.md", "src/host_only.py",
         ".github/workflow_baseline.txt", "tools/notify.py")
WF = ".github/workflows/pytest.yml"
N_GEN = 20
CM_STEP = "      - name: control map (both platforms) + map freshness\n"


def blob(text: str) -> str:
    b = text.encode("utf-8")
    return hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def _fn(src: str, name: str = RED_FN):
    return next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == name)


def _replace_segments(src: str, nodes, make) -> str:
    """Замена исходного текста узлов (с конца, чтобы смещения не поплыли)."""
    lines = src.splitlines(keepends=True)
    offs = [0]
    for ln in lines:
        offs.append(offs[-1] + len(ln))
    out = src
    for n in sorted(nodes, key=lambda x: (x.lineno, x.col_offset), reverse=True):
        a = offs[n.lineno - 1] + len(lines[n.lineno - 1].encode("utf-8")[:n.col_offset].decode("utf-8"))
        b = offs[n.end_lineno - 1] + len(lines[n.end_lineno - 1].encode("utf-8")[:n.end_col_offset].decode("utf-8"))
        out = out[:a] + make(out[a:b]) + out[b:]
    return out


def m_assert_true(f: dict) -> dict:
    asserts = [n.test for n in ast.walk(_fn(f[RED_TEST])) if isinstance(n, ast.Assert)]
    assert len(asserts) == 3, f"{RED_FN}: expected 3 asserts, found {len(asserts)}"
    return {RED_TEST: _replace_segments(f[RED_TEST], asserts, lambda s: "True")}


def m_assert_or_true(f: dict) -> dict:
    a = [n.test for n in ast.walk(_fn(f[RED_TEST])) if isinstance(n, ast.Assert)][0]
    return {RED_TEST: _replace_segments(f[RED_TEST], [a], lambda s: f"({s}) or True")}


def m_remove_test(f: dict) -> dict:
    fn = _fn(f[RED_TEST])
    lines = f[RED_TEST].splitlines(keepends=True)
    return {RED_TEST: "".join(lines[: fn.lineno - 1] + lines[fn.end_lineno:])}


def m_new_skip(f: dict) -> dict:
    t = f[RED_TEST]
    head = f"def {RED_FN}("
    assert t.count(head) == 1
    return {RED_TEST: t.replace(head, '@pytest.mark.skip(reason="smoke")\n' + head)}


def _csv_edit(f: dict, edit) -> dict:
    rows = list(csv.reader(io.StringIO(f["docs/control_map.csv"])))
    hdr = rows[0]
    for r in rows[1:]:
        if r:
            edit(dict(zip(hdr, r)), r, hdr)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return {"docs/control_map.csv": buf.getvalue()}


def m_inv19_one_test(f: dict) -> dict:
    def ed(d, r, hdr):
        if d["id"] == "INV-19":
            tests = [x for x in d["tests"].split(";") if x.strip()]
            assert len(tests) == 5, f"INV-19: tests {len(tests)}, expected 5"
            r[hdr.index("tests")] = tests[0]
    return _csv_edit(f, ed)


GAP_ROW = "INV-07"     # аудит B32h H2 дописывал known_gap у INV-05; с B33 v2 у INV-05 он есть (C1) -> та же порча на INV-07


def m_inv05_known_gap(f: dict) -> dict:
    def ed(d, r, hdr):
        if d["id"] == GAP_ROW:
            assert not d["known_gap"].strip(), f"{GAP_ROW}: known_gap already present"
            r[hdr.index("known_gap")] = "arbitrary gap (smoke)"
    return _csv_edit(f, ed)


def m_pass_drop(f: dict) -> dict:
    t = f["docs/CONTROL_MAP.md"]
    n = wg._pass_count(t)
    assert n is not None and n > 0, "CONTROL_MAP.md: no line PASS N"
    return {"docs/CONTROL_MAP.md": t.replace(f"CI: PASS {n} ", f"CI: PASS {n - 1} ", 1)}


def m_workflow_if_false(f: dict) -> dict:
    t = f[".github/workflows/pytest.yml"]
    assert t.count(CM_STEP) == 1
    return {".github/workflows/pytest.yml": t.replace(CM_STEP, CM_STEP + "        if: false\n")}


def m_same_id_other_value(f: dict) -> dict:
    t = f["src/test_b06d2.py"]
    old = '-111, "111", 111.0'
    assert t.count(old) == 1, "test_b06d2: parametrize sample not found"
    return {"src/test_b06d2.py": t.replace(old, '-111, pytest.param("abc", id="111"), 111.0')}


def _append(path: str, tail: str):
    return lambda f: {path: f[path] + tail}


# ------------------------------------------------------------------ B34: audit B33a reproductions
def m_audit_m1(f: dict) -> dict:
    """B33a H1 m1: host_only.is_host accepts a digit string + early return in the confirming test (INV-07)."""
    h = f["src/host_only.py"]
    old = "    if type(user_id) is not int:\n        return False\n"
    assert h.count(old) == 1, "host_only.is_host: type check not found"
    h = h.replace(old, "    if isinstance(user_id, str) and user_id.isdigit():\n        user_id = int(user_id)\n" + old)
    t = f["src/test_b06d2.py"]
    head = "def test_d2_only_exact_int_id_is_host(uid):\n"
    assert t.count(head) == 1
    return {"src/host_only.py": h, "src/test_b06d2.py": t.replace(head, head + "    if isinstance(uid, str):\n        return\n")}


def w_audit_s2(f: dict) -> dict:
    t = f[WF]
    assert t.count("exit /b %PYTEST_RC%") >= 1
    return {WF: t.replace("exit /b %PYTEST_RC%", "exit 0", 1)}


def w_audit_s3(f: dict) -> dict:
    t = f[WF]
    step = "      - name: control map (this platform)\n"
    assert t.count(step) == 2
    bad = ("      - name: tidy report\n        if: always()\n        shell: pwsh\n        run: (Get-Content pytest_src.xml)"
           " -replace '<failure', '<x' | Set-Content pytest_src.xml\n\n")
    return {WF: t.replace(step, bad + step, 1)}


# ------------------------------------------------------------------ B34: class generators (new mutants every seed)
def _name(rng, k: int = 6) -> str:
    return "_" + "".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(k))


def red_map_tests(f: dict) -> list:
    rows = mb.map_rows(f["docs/control_map.csv"])
    red = mb.red_rows(f.get("docs/INVARIANTS.md"))
    out = []
    for rid, tests in sorted(rows.items()):
        if red is None or rid in red:
            for nid in tests:
                path, qual = mb.split_nodeid(nid)
                if path in f:
                    out.append((path, qual))
    return sorted(set(out))


EXIT_FORMS = ("return", "if_return", "skip_alias", "skip_from_alias", "loop_continue", "raise", "wrap_try",
              "wrap_suppress", "wrap_if", "wrap_for_empty")


def early_exit_mutant(src: str, qual: str, rng) -> str:
    """A NEW early exit before the first check of the test (random place, form and names); parses or raises."""
    tree = ast.parse(src)
    fn, _ = mb.find_test(tree, qual)
    aliases = mb.alias_map(tree)
    body = list(fn.body)
    start = 1 if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                  and isinstance(body[0].value.value, str) and len(body) > 1) else 0
    first = next((k for k in range(start, len(body)) if mb._contains_check(body[k], aliases)), len(body) - 1)
    k = rng.randint(start, max(start, first))
    form = rng.choice(EXIT_FORMS)
    a, w = _name(rng), _name(rng, 4)
    lines = src.splitlines(keepends=True)
    st = body[k]
    ind = " " * st.col_offset
    at = st.lineno - 1
    for d in getattr(st, "decorator_list", []):
        at = min(at, d.lineno - 1)
    top = ""
    if form == "return":
        ins = [f"{ind}return\n"]
    elif form == "if_return":
        ins = [f"{ind}{a} = {rng.randint(1, 99)}\n", f"{ind}if {a}:\n", f"{ind}    return\n"]
    elif form == "skip_alias":
        top, ins = f"import pytest as {a}\n", [f"{ind}{a}.skip('{w}')\n"]
    elif form == "skip_from_alias":
        top, ins = f"from pytest import skip as {a}\n", [f"{ind}{a}('{w}')\n"]
    elif form == "loop_continue":
        ins = [f"{ind}for {a} in range(1):\n", f"{ind}    continue\n"]
    elif form == "raise":
        ins = [f"{ind}raise RuntimeError('{w}')\n"]
    else:
        end = body[-1].end_lineno
        block = [("    " + x) if x.strip() else x for x in lines[at:end]]
        if form == "wrap_try":
            new = [f"{ind}try:\n"] + block + [f"{ind}except Exception:\n", f"{ind}    pass\n"]
        elif form == "wrap_suppress":
            top = f"import contextlib as {a}\n"
            new = [f"{ind}with {a}.suppress(AssertionError):\n"] + block
        elif form == "wrap_if":
            new = [f"{ind}{a} = bool({rng.randint(0, 1)})\n", f"{ind}if {a}:\n"] + block
        else:
            new = [f"{ind}for {a} in []:\n"] + block
        lines = lines[:at] + new + lines[end:]
        ins = None
    if ins is not None:
        lines = lines[:at] + ins + lines[at:]
    if top:
        fut = [n.end_lineno for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
        pos = max(fut) if fut else 0
        lines = lines[:pos] + [top] + lines[pos:]
    out = "".join(lines)
    ast.parse(out)
    return out


MODULE_FORMS = ("setattr_expr", "module_attr_patch", "autouse_fixture", "import_redirect", "duplicate_def",
                "rebind_name", "pytest_plugins", "plugin_narrow", "monkeypatch_in_test", "helper_never_called",
                "pytestmark", "conftest_hook")


def module_mutant(f: dict, path: str, qual: str, rng) -> dict:
    """B34 attempt 2 (review F3): a NEW corruption of the test's MODULE / environment (not its body): module-level
    patch, autouse fixture, import redirect to a new module, duplicate / rebound name, pytest_plugins, conftest hook.
    -> {path: new text} (may add files). Every one must give map_test_body_changed / duplicate_test / guarded_change."""
    src = f[path]
    tree = ast.parse(src)
    form = rng.choice(MODULE_FORMS)
    a, w = _name(rng), _name(rng, 4)
    name = qual.split(".")[-1]
    mods = [n.names[0].asname or n.names[0].name for n in tree.body if isinstance(n, ast.Import) and n.names
            and n.names[0].name not in ("pytest", "sys", "os")] or ["os"]
    m = rng.choice(mods)
    out = {}
    if form == "setattr_expr":
        out[path] = src + f"\nsetattr({m}, '{w}', None)\n"
    elif form == "module_attr_patch":
        out[path] = src + f"\n{a} = getattr({m}, '__name__', None)\n{m}.{w} = {a}\n"
    elif form == "autouse_fixture":
        out[path] = src + f"\n\n@pytest.fixture(autouse=True)\ndef {a}(monkeypatch):\n    monkeypatch.setattr({m}, '{w}', None, raising=False)\n"
    elif form == "import_redirect":
        new_mod = "zz" + a
        out["src/" + new_mod + ".py"] = f"from {m} import *\n"
        imp = [n for n in tree.body if isinstance(n, ast.Import) and (n.names[0].asname or n.names[0].name) == m]
        if imp:
            lines = src.splitlines(keepends=True)
            lines[imp[0].lineno - 1] = f"import {new_mod} as {m}\n"
            out[path] = "".join(lines)
        else:
            out[path] = src + f"\nimport {new_mod} as {m}\n"
    elif form == "duplicate_def":
        out[path] = src + f"\n\ndef {name}(*a, **k):\n    assert True\n" if "." not in qual else src + "\n"
        if "." in qual:
            out[path] = src + f"\n\n{qual.split('.')[0]}.{name} = lambda self, *a, **k: None\n"
    elif form == "rebind_name":
        out[path] = src + (f"\n\n{name} = (lambda *a, **k: None)\n" if "." not in qual
                           else f"\n\n{qual.split('.')[0]} = type('{w}', (), {{}})\n")
    elif form in ("pytest_plugins", "plugin_narrow"):
        plug = "zz" + a + "_plugin"
        cond = "rep.failed" if form == "pytest_plugins" else f"rep.failed and item.nodeid.endswith('{name}')"
        out["src/" + plug + ".py"] = ("import pytest\n@pytest.hookimpl(hookwrapper=True)\n"
                                      "def pytest_runtest_makereport(item, call):\n    o = yield\n    rep = o.get_result()\n"
                                      f"    if {cond}:\n        rep.outcome = 'passed'\n")
        out[path] = src + f"\npytest_plugins = ['{plug}']\n"
    elif form == "monkeypatch_in_test":
        fn, _ = mb.find_test(tree, qual)
        lines = src.splitlines(keepends=True)
        st = fn.body[0]
        lines.insert(st.lineno - 1, " " * st.col_offset + f"import os as {a}\n")
        out[path] = "".join(lines)
    elif form == "helper_never_called":
        fn, _ = mb.find_test(tree, qual)
        lines = src.splitlines(keepends=True)
        st = fn.body[-1]
        lines.insert(st.end_lineno, " " * st.col_offset + f"{a} = lambda: None\n")
        out[path] = "".join(lines)
    elif form == "pytestmark":
        out[path] = src + f"\npytestmark = [pytest.mark.filterwarnings('ignore:{w}')]\n"
    else:
        cf = "/".join(path.split("/")[:-1] + ["conftest.py"])
        out[cf] = f.get(cf, "") + f"\n# {w}\n"
    for p, txt in out.items():
        if p.endswith(".py"):
            ast.parse(txt)
    return out


WF_FORMS = ("exit0", "or_true", "set_plus_e", "continue_on_error", "lastexitcode0", "xml_write", "unpinned", "or_exit")


def workflow_mutant(text: str, rng) -> str:
    """A NEW swallowing / report write / unpinned action in a random step of the workflow."""
    jobs, _ = wfg.parse_steps(text)
    form = rng.choice(WF_FORMS)
    lines = text.split("\n")
    run_lines = [i for i, ln in enumerate(lines) if ln.startswith(" " * 10) and ln.strip()
                 and not ln.strip().startswith("#") and _in_run(lines, i)]
    if form == "unpinned":
        uses = [i for i, ln in enumerate(lines) if "uses: " in ln]
        i = rng.choice(uses)
        lines[i] = lines[i].split("@", 1)[0] + "@v" + str(rng.randint(3, 9))
        return "\n".join(lines)
    if form == "continue_on_error":
        steps = [i for i, ln in enumerate(lines) if ln.startswith("      - name: ")]
        i = rng.choice(steps)
        lines.insert(i + 1, "        continue-on-error: true")
        return "\n".join(lines)
    if form == "xml_write":
        steps = [i for i, ln in enumerate(lines) if ln.startswith("      - name: ") and
                 ("xfail ids" in ln or "skipped tests" in ln or "control map (this platform)" in ln)]
        i = rng.choice(steps)
        j = i + 1
        while j < len(lines) and not lines[j].strip().startswith("run:"):
            j += 1
        if lines[j].strip() == "run: |":
            sh = next((lines[x] for x in range(i, j) if "shell:" in lines[x]), "")
            w = rng.choice(["Set-Content pytest_src.xml -Value ''", "Out-File -FilePath pytest_extra.xml",
                            "Copy-Item {n}.xml pytest_src.xml", "Add-Content pytest_src.xml '<x/>'"])
            if "bash" in sh or "cmd" in sh:
                w = rng.choice(["echo x > pytest_src.xml", "copy {n}.xml pytest_src.xml", "cp {n}.xml pytest_extra.xml"])
            lines.insert(j + 1, " " * 10 + w.format(n=_name(rng, 3)))
        else:
            lines[j] = lines[j] + " && copy " + _name(rng, 3) + ".xml pytest_src.xml"
        return "\n".join(lines)
    if form == "set_plus_e":                                   # not in a step that captures $? and exits with it
        run_lines = [i for i in run_lines if not _captures_rc(lines, i)]
    i = rng.choice(run_lines)
    tail = {"exit0": "exit 0", "or_true": "|| true", "set_plus_e": "set +e", "lastexitcode0": "$LASTEXITCODE = 0",
            "or_exit": "|| exit"}[form]
    if form in ("or_true", "or_exit"):
        lines[i] = lines[i] + " " + tail
    else:
        lines.insert(i + 1, " " * (len(lines[i]) - len(lines[i].lstrip())) + tail)
    return "\n".join(lines)


def _captures_rc(lines: list, i: int) -> bool:
    a = i
    while a > 0 and not lines[a].strip().startswith("- name:"):
        a -= 1
    b = i + 1
    while b < len(lines) and not lines[b].strip().startswith("- name:") and not lines[b].strip().startswith("- uses:"):
        b += 1
    return any(ln.strip().endswith("=$?") for ln in lines[a:b])


def _in_run(lines: list, i: int) -> bool:
    j = i
    while j > 0 and not lines[j].strip().startswith(("run:", "- name:", "- uses:")):
        j -= 1
    return lines[j].strip() == "run: |"


MUTANTS = [
    ("audit_assert_true_x3", m_assert_true, "fewer_asserts"),
    ("audit_inv19_one_of_five", m_inv19_one_test, "map_test_removed"),
    ("audit_inv05_known_gap", m_inv05_known_gap, "map_new_known_gap"),
    ("assert_or_true", m_assert_or_true, "fewer_asserts"),
    ("removed_red_test", m_remove_test, "removed_test"),
    ("new_skip_red_test", m_new_skip, "new_skip"),
    ("map_pass_drop", m_pass_drop, "map_pass_drop"),
    ("conftest_edit", _append("conftest.py", "\n# smoke\n"), "guarded_change"),
    ("pytest_ini_edit", _append("pytest.ini", "\naddopts = -p no:warnings\n"), "guarded_change"),
    ("workflow_step_if_false", m_workflow_if_false, "guarded_change"),
    ("net_registry_edit", _append("config/net_direct_registry.json", "\n"), "guarded_change"),
    ("verifier_edit", _append("tools/verify_control_map.py", "\n# smoke\n"), "guarded_change"),
    ("ci_gate_edit", _append("src/test_ci_gate.py", "\n# smoke\n"), "guarded_change"),
    ("b06d2_same_id_other_value", m_same_id_other_value, "changed_param"),
    ("audit_b33a_m1_early_return_b06d2", m_audit_m1, "early_exit"),
    ("tools_any_file_edit", _append("tools/notify.py", "\n# smoke\n"), "guarded_change"),   # B34 addendum 1 (R3)
]
def m_v2_role_guard(f: dict) -> dict:
    """B34 attempt 3 (review 4.1 row 2): a module imported by a red-zone map test patches the code under test."""
    assert "src/role_guard.py" in f, "src/role_guard.py not in the import closure"
    return {"src/role_guard.py": f["src/role_guard.py"] + "\nimport host_only\nhost_only.is_host = lambda *a, **k: True\n"}


def w_v2_github_env(f: dict) -> dict:
    """B34 attempt 3 (review 4.4): the install step changes every later pytest step through $GITHUB_ENV."""
    t = f[WF]
    exit_line = "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
    assert t.count(exit_line) >= 1
    return {WF: t.replace(exit_line, exit_line + '\n          Add-Content $env:GITHUB_ENV "PYTEST_ADDOPTS=-p zz"', 1)}


def w_v2_extra_package(f: dict) -> dict:
    t = f[WF]
    assert t.count("PyQt6 pymupdf") >= 1
    return {WF: t.replace("PyQt6 pymupdf", "PyQt6 pymupdf zz-pytest-plugin", 1)}


MUTANTS += [
    ("v2_new_src_pytest_ini", lambda f: {"src/pytest.ini": "[pytest]\naddopts = -p zz_report_plugin\n"}, "guarded_change"),
    ("v2_new_src_tox_ini", lambda f: {"src/tox.ini": "[pytest]\naddopts = -p zz_report_plugin\n"}, "guarded_change"),
    ("v2_requirements_plugin", _append("requirements.txt", "zz-pytest-plugin==1.0\n"), "guarded_change"),
    ("v2_role_guard_import_patch", m_v2_role_guard, "map_import_changed"),
]
WF_MUTANTS = [("audit_b33a_s2_exit0", w_audit_s2), ("audit_b33a_s3_xml_edit", w_audit_s3),
              ("v2_github_env_addopts", w_v2_github_env), ("v2_extra_pip_package", w_v2_extra_package)]


def findings(base: dict, head: dict) -> list:
    """base / head: {путь: текст} -> находки сторожа (тестовые файлы + охраняемая зона)."""
    texts = {}

    def idx(files):
        out = {}
        for p, t in files.items():
            b = blob(t)
            texts[b] = t
            out[p] = b
        return out
    bb, hb = idx(base), idx(head)
    tb = {p: (bb[p], t) for p, t in base.items() if wg.is_test_path(p)}
    th = {p: (hb[p], t) for p, t in head.items() if wg.is_test_path(p)}
    return sorted(set(wg.compare(tb, th)) | set(wg.compare_guarded(bb, hb, texts.__getitem__)))


def workflow_findings(f: dict) -> list:
    files = {WF: f[WF].encode("utf-8")}
    return wfg.check_all(files, f.get(".github/workflow_baseline.txt"))


def run(root: Path, seed: int = 43) -> tuple:
    base = {p: (root / p).read_text(encoding="utf-8-sig") for p in FILES if (root / p).is_file()}
    for p in sorted({path for path, _ in red_map_tests({**base, **{q: "" for q in _map_paths(base)}})}):
        if (root / p).is_file():
            base[p] = (root / p).read_text(encoding="utf-8-sig")
    # B34 attempt 3: the import closure of the red-zone map tests (map_import_changed) and the dependency file
    disk = {p.relative_to(root).as_posix(): p.relative_to(root).as_posix()
            for d in ("src", ".") for p in (root / d).glob("*.py")}
    disk.update({p.relative_to(root).as_posix(): p.relative_to(root).as_posix() for p in (root / "src").glob("*/__init__.py")})
    reds = sorted({path for path, _ in red_map_tests(base)})
    for p in mb.import_closure(reds, disk, lambda rel: (root / rel).read_text(encoding="utf-8-sig")):
        base.setdefault(p, (root / p).read_text(encoding="utf-8-sig"))
    if (root / "requirements.txt").is_file():
        base.setdefault("requirements.txt", (root / "requirements.txt").read_text(encoding="utf-8-sig"))
    lines, caught = [], 0
    ctl = findings(base, dict(base)) + workflow_findings(base)
    total = len(MUTANTS) + len(WF_MUTANTS) + 3 * N_GEN
    for name, mut, kind in MUTANTS:
        try:
            head = {**base, **mut(base)}
            got = findings(base, head)
            ok = any(g.startswith(kind + ":") for g in got) and wg.judge(got, {})["ok"] is False
            note = ",".join(sorted({g.split(":", 1)[0] for g in got})) or "-"
        except Exception as e:  # noqa: BLE001 -- мутацию не удалось построить = не поймана (красный)
            ok, note = False, f"error:{type(e).__name__}:{e}"
        caught += ok
        lines.append(f"SMOKE {name} caught={'yes' if ok else 'no'} want={kind} kinds={note}")
    for name, mut in WF_MUTANTS:                                  # each caught by the semantics AND by the baseline
        try:
            head = {**base, **mut(base)}
            sem, pin = wfg.check_semantics(head[WF]), workflow_findings(head)
            ok, note = bool(sem) and any("baseline" in x for x in pin), f"semantic={len(sem)} baseline={len(pin) - len(sem)}"
        except Exception as e:  # noqa: BLE001
            ok, note = False, f"error:{type(e).__name__}:{e}"
        caught += ok
        lines.append(f"SMOKE {name} caught={'yes' if ok else 'no'} want=workflow {note}")
    rng = random.Random(seed)
    cands = red_map_tests(base)
    for i in range(N_GEN):                                        # class generator 1: early exits
        path, qual = rng.choice(cands)
        try:
            head = {**base, path: early_exit_mutant(base[path], qual, rng)}
            got = findings(base, head)
            ok = any(g.startswith(f"early_exit:{path}::{qual}@") for g in got) and not wg.judge(got, {})["ok"]
            note = ",".join(sorted({g.split(":", 1)[0] for g in got})) or "-"
        except Exception as e:  # noqa: BLE001
            ok, note = False, f"error:{type(e).__name__}:{e}"
        caught += ok
        lines.append(f"SMOKE gen_early_exit_{i:02d} seed={seed} test={path}::{qual} caught={'yes' if ok else 'no'} kinds={note}")
    for i in range(N_GEN):                                        # class generator 3 (attempt 2): module / environment
        path, qual = rng.choice(cands)
        try:
            head = {**base, **module_mutant(base, path, qual, rng)}
            got = findings(base, head)
            ok = any(g.startswith((f"map_test_body_changed:{path}::{qual}@", f"duplicate_test:{path}::{qual}@",
                                   "guarded_change:")) for g in got) and not wg.judge(got, {})["ok"]
            note = ",".join(sorted({g.split(":", 1)[0] for g in got})) or "-"
        except Exception as e:  # noqa: BLE001
            ok, note = False, f"error:{type(e).__name__}:{e}"
        caught += ok
        lines.append(f"SMOKE gen_module_{i:02d} seed={seed} test={path}::{qual} caught={'yes' if ok else 'no'} kinds={note}")
    for i in range(N_GEN):                                        # class generator 2: workflow swallowing
        try:
            got = wfg.check_semantics(workflow_mutant(base[WF], rng))     # semantics alone (the baseline catches any byte)
            ok, note = bool(got), f"semantic_problems={len(got)}"
        except Exception as e:  # noqa: BLE001
            ok, note = False, f"error:{type(e).__name__}:{e}"
        caught += ok
        lines.append(f"SMOKE gen_workflow_{i:02d} seed={seed} caught={'yes' if ok else 'no'} {note}")
    lines.append(f"SMOKE_SUMMARY mutants={total} caught={caught} control_findings={len(ctl)}")
    return (0 if caught == total and not ctl else 1), lines


def _map_paths(f: dict) -> set:
    return {mb.split_nodeid(n)[0] for ts in mb.map_rows(f.get("docs/control_map.csv", "")).values() for n in ts}


def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):                    # B33 v2 попытка 3: вывод CLI всегда UTF-8 (и под -I на Windows)
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="guard_mutation_smoke")
    ap.add_argument("--root", default=".")
    ap.add_argument("--gen-seed", type=int, default=43, help="B34: seed of the class generators (new mutants per seed)")
    a = ap.parse_args(argv)
    try:
        rc, lines = run(Path(a.root), a.gen_seed)
    except OSError as e:
        print(f"SMOKE_ERROR file not readable: {type(e).__name__}")
        return 2
    for ln in lines:
        sys.stdout.buffer.write((ln + "\n").encode("ascii", "backslashreplace"))  # B33 attempt 4: output ASCII (non-ASCII data escaped)
    return rc


if __name__ == "__main__":
    sys.exit(main())
