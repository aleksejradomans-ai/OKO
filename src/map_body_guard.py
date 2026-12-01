"""map_body_guard.py -- B34 A1 (audit B33a H1): the test bodies of docs/control_map.csv are a guarded zone.

Principle P4: the guard watches the OBJECT (the confirming test itself), not a list of known spoilings.

Findings (keys in the guarded-zone form of src/weakening_guard.py, `@` = 32 hex of the digest):
  map_test_body_changed:<path>::<test>@<digest32>
      a test named in the `tests` column of the map (head or base map) exists in the base, and the digest of the test
      changed. B34 attempt 2 (review F3): the digest covers the test's LAST definition (what pytest runs) and EVERY
      module-level statement of its file except the other test functions (imports, helpers, constants, autouse
      fixtures, module-level calls such as setattr(...), pytest_plugins, pytestmark, class bodies minus their other
      tests) plus the conftest.py chain up to the root. Deterministic (source order, no set order; review M4). A map
      test rebound to a non-function = changed (@ 32 zeros).
  duplicate_test:<path>::<test>@<file32>
      the test name is bound more than once at its level (pytest runs the last binding).
  early_exit:<path>::<test>@<digest32>
      a map test of a RED-zone row (docs/INVARIANTS.md; zones not readable -> every row counts as red, fail-closed)
      got a new early exit before its first check: more `return` / `if` / `try` / `with` / `continue` / `break` /
      `raise` / `match` / loop enclosures, or `skip` / `xfail` / `importorskip` / `exit` calls (any alias, resolved
      through the imports of the module) in the part of the body that runs before the first check (assert with a
      non-constant condition, pytest.raises / warns / fail, an assert-helper call). Red even when a body line exists:
      allowed only by its own `early_exit:` line.
A test missing in the base (new) gives no finding here; a removed one -> removed_test / map_test_removed.
Other modules imported by the test file are not followed: a new import line changes the digest (review F3 form
`import host_only_view as host_only`); a change INSIDE an existing implementation module is the implementation smoke's.
Only the standard library."""
from __future__ import annotations

import ast
import copy
import csv
import hashlib
import io
import re
from collections import Counter
from typing import Callable, Optional

MAP_CSV = "docs/control_map.csv"
INVARIANTS = "docs/INVARIANTS.md"
_ZONE_RE = re.compile(r"^\|\s*(INV-\d{2})\s*\|\s*(\S+)\s*\|")
_RED_WORDS = ("\u043a\u0440\u0430\u0441\u043d\u0430\u044f", "red")  # non-ascii-data: zone word of docs/INVARIANTS.md
EXIT_CALLS = ("skip", "xfail", "importorskip", "exit", "_exit", "abort")
CHECK_CALLS = ("raises", "warns", "fail", "deprecated_call")


def map_rows(text: str) -> dict:
    """docs/control_map.csv -> {row id: [node IDs of the tests column]}; does not parse -> {}."""
    try:
        rows = list(csv.DictReader(io.StringIO(text or "")))
    except csv.Error:
        return {}
    out = {}
    for r in rows:
        rid = (r.get("id") or "").strip()
        if rid:
            out[rid] = [t.strip() for t in (r.get("tests") or "").split(";") if t.strip()]
    return out


def red_rows(invariants_text: Optional[str]) -> Optional[set]:
    """Row ids of the red zone; None = zones unknown (caller treats every row as red)."""
    if not invariants_text:
        return None
    red, seen = set(), 0
    for ln in invariants_text.splitlines():
        m = _ZONE_RE.match(ln.strip())
        if m:
            seen += 1
            if m.group(2).strip().lower() in _RED_WORDS:
                red.add(m.group(1))
    return red if seen else None


def split_nodeid(nodeid: str) -> tuple:
    """src/test_a.py::TestX::test_y[p] -> ('src/test_a.py', 'TestX.test_y')."""
    path, _, rest = nodeid.partition("::")
    rest = rest.split("[", 1)[0]
    return path, rest.replace("::", ".")


# ---------------------------------------------------------------- normalization
def _strip_doc(body: list) -> list:
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    return body or [ast.Pass()]


def _norm(node) -> str:
    n = copy.deepcopy(node)
    for x in ast.walk(n):
        if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            x.body = _strip_doc(x.body)
    return ast.dump(n, annotate_fields=True, include_attributes=False)


def _is_test_def(n) -> bool:
    return isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")


def _defines(n, name: str) -> bool:
    """n (a module or class statement) binds `name`: def / class / assignment target."""
    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return n.name == name
    if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        tg = n.targets if isinstance(n, ast.Assign) else [n.target]
        return any(isinstance(x, ast.Name) and x.id == name for t_ in tg for x in ast.walk(t_))
    return False


def find_test(tree, qual: str):
    """'test_x' or 'TestC.test_x' -> (function node, class node | None) -- the LAST binding (what pytest runs);
    a non-def last binding (e.g. `test_x = something`) -> (None, None)."""
    parts = qual.split(".")
    if len(parts) == 1:
        last = None
        for n in tree.body:
            if _defines(n, parts[0]):
                last = n
        return (last, None) if isinstance(last, (ast.FunctionDef, ast.AsyncFunctionDef)) else (None, None)
    cls = None
    for n in tree.body:
        if _defines(n, parts[0]):
            cls = n
    if not isinstance(cls, ast.ClassDef):
        return None, None
    last = None
    for m in cls.body:
        if _defines(m, parts[1]):
            last = m
    return (last, cls) if isinstance(last, (ast.FunctionDef, ast.AsyncFunctionDef)) else (None, None)


def duplicates(source: str, qual: str) -> int:
    """How many statements bind the test name at its level (module or class); > 1 = a duplicate (finding)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return 0
    parts = qual.split(".")
    if len(parts) == 1:
        return sum(1 for n in tree.body if _defines(n, parts[0]))
    for n in tree.body:
        if isinstance(n, ast.ClassDef) and n.name == parts[0]:
            return sum(1 for m in n.body if _defines(m, parts[1]))
    return 0


def body_digest(source: str, qual: str, context: tuple = ()) -> Optional[str]:
    """sha256 hex of: the test (its LAST def) + EVERY module-level statement except the other test functions (imports,
    helpers, constants, autouse fixtures, module-level calls such as setattr(...), pytest_plugins, pytestmark, class
    bodies minus their other tests) in source order + the context texts (the conftest.py chain). Deterministic: no set
    order anywhere (B34 attempt 2, review M4). Test missing / syntax error -> None."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    fn, cls = find_test(tree, qual)
    if fn is None:
        return None
    parts = ["TEST=" + _norm(fn)]
    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    for n in body:
        if _is_test_def(n):
            continue
        if isinstance(n, ast.ClassDef):
            c = copy.deepcopy(n)
            c.body = [m for m in c.body if not _is_test_def(m)] or [ast.Pass()]
            parts.append("CLASS=" + _norm(c))
            continue
        parts.append("MOD=" + _norm(n))
    for name, text in context:
        try:
            parts.append("CTX " + name + "=" + _norm(ast.parse(text)))
        except SyntaxError:
            parts.append("CTX " + name + "=RAW " + hashlib.sha256(text.encode("utf-8")).hexdigest())
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def conftest_chain(path: str) -> list:
    """src/test_a.py -> ['src/conftest.py', 'conftest.py'] (every folder up to the root)."""
    segs = path.split("/")[:-1]
    out = []
    while True:
        out.append("/".join(segs + ["conftest.py"]))
        if not segs:
            return out
        segs = segs[:-1]


# ---------------------------------------------------------------- early exit before the first check
def alias_map(tree) -> dict:
    """local name -> dotted origin of the module imports (`import pytest as p` -> p: pytest; `from pytest import
    skip as s` -> s: pytest.skip)."""
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module:
            for a in n.names:
                out[a.asname or a.name] = n.module + "." + a.name
    return out


def _chain(n, aliases: dict) -> list:
    parts = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if isinstance(n, ast.Name):
        parts += list(reversed(aliases.get(n.id, n.id).split(".")))
    elif isinstance(n, ast.Call):                         # getattr(pytest, "skip")(...) and friends
        f = n.func
        if isinstance(f, ast.Name) and f.id == "getattr" and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant):
            parts.append(str(n.args[1].value))
            parts += list(reversed(_chain(n.args[0], aliases)))
    return list(reversed(parts))


def _always_true(n) -> bool:
    if isinstance(n, ast.Constant):
        return bool(n.value)
    if isinstance(n, (ast.Tuple, ast.List, ast.Set)):
        return len(n.elts) > 0
    if isinstance(n, ast.Dict):
        return len(n.keys) > 0
    if isinstance(n, ast.BoolOp):
        if isinstance(n.op, ast.Or):
            return any(_always_true(v) for v in n.values)
        return all(_always_true(v) for v in n.values)
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        return isinstance(n.operand, ast.Constant) and not bool(n.operand.value)
    return False


def _is_check_call(c: ast.Call, aliases: dict) -> bool:
    ch = _chain(c.func, aliases)
    if not ch:
        return False
    last = ch[-1]
    if last in CHECK_CALLS and len(ch) >= 2 and ch[-2] == "pytest":
        return True
    return last.startswith(("assert", "_assert")) or (len(ch) >= 2 and last.startswith("assert_"))


def _walk_no_defs(node):
    """ast.walk without descending into nested functions / lambdas / classes (they do not run in order)."""
    todo = [node]
    while todo:
        x = todo.pop()
        yield x
        for c in ast.iter_child_nodes(x):
            if not isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                todo.append(c)


def _contains_check(node, aliases: dict) -> bool:
    for x in _walk_no_defs(node):
        if isinstance(x, ast.Assert) and not _always_true(x.test):
            return True
        if isinstance(x, ast.Call) and _is_check_call(x, aliases):
            return True
    return False


_EXIT_NODES = (ast.Return, ast.If, ast.IfExp, ast.Try, ast.With, ast.AsyncWith, ast.Continue, ast.Break, ast.Raise,
               ast.For, ast.AsyncFor, ast.While, ast.Match) + ((ast.TryStar,) if hasattr(ast, "TryStar") else ())


def _collect(node, acc: Counter, aliases: dict) -> None:
    for x in _walk_no_defs(node):
        if isinstance(x, _EXIT_NODES):
            acc[type(x).__name__] += 1
        elif isinstance(x, ast.Call):
            ch = _chain(x.func, aliases)
            if ch and ch[-1] in EXIT_CALLS:
                acc["call_" + ch[-1]] += 1


def _prefix(stmts: list, acc: Counter, aliases: dict) -> bool:
    """Exits in the statements that run before the first check; True = a check was reached."""
    for s in stmts:
        if not _contains_check(s, aliases):
            _collect(s, acc, aliases)
            continue
        if isinstance(s, (ast.With, ast.AsyncWith)):
            if any(isinstance(i.context_expr, ast.Call) and _is_check_call(i.context_expr, aliases) for i in s.items):
                return True                                # `with pytest.raises(...)` is the check itself
            acc[type(s).__name__] += 1
            for i in s.items:
                _collect(i.context_expr, acc, aliases)
            return _prefix(s.body, acc, aliases) or True
        if isinstance(s, (ast.If, ast.While)):
            acc[type(s).__name__] += 1
            _collect(s.test, acc, aliases)
            return _prefix(s.body, acc, aliases) or _prefix(s.orelse, acc, aliases) or True
        if isinstance(s, (ast.For, ast.AsyncFor)):
            acc[type(s).__name__] += 1
            _collect(s.iter, acc, aliases)
            return _prefix(s.body, acc, aliases) or True
        if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
            acc[type(s).__name__] += 1
            if _prefix(s.body, acc, aliases):
                return True
            for h in s.handlers:
                if _prefix(h.body, acc, aliases):
                    return True
            return _prefix(s.orelse, acc, aliases) or _prefix(s.finalbody, acc, aliases) or True
        if isinstance(s, ast.Match):
            acc["Match"] += 1
            for c in s.cases:
                if _prefix(c.body, acc, aliases):
                    return True
            return True
        # a simple statement holding the check: exits inside its expression before the check (e.g. IfExp)
        for x in _walk_no_defs(s):
            if isinstance(x, ast.IfExp):
                acc["IfExp"] += 1
        return True
    return False


def exit_profile(source: str, qual: str) -> Optional[Counter]:
    """Counter of early-exit constructs before the first check of the test; None = test missing / syntax error."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    fn, _ = find_test(tree, qual)
    if fn is None:
        return None
    acc: Counter = Counter()
    _prefix(_strip_doc(list(fn.body)), acc, alias_map(tree))
    return acc


# ---------------------------------------------------------------- the zone check
def compare_map_bodies(base: dict, head: dict, read: Callable[[str], str]) -> list:
    """base / head: {path: blob} of ALL files of the revision; read(blob) -> text. -> sorted finding keys."""
    found = []
    ids = []
    for side in (head, base):
        if side.get(MAP_CSV):
            for tests in map_rows(read(side[MAP_CSV])).values():
                ids += tests
    head_rows = map_rows(read(head[MAP_CSV])) if head.get(MAP_CSV) else {}
    base_rows = map_rows(read(base[MAP_CSV])) if base.get(MAP_CSV) else {}
    zones = [red_rows(read(side[INVARIANTS]) if side.get(INVARIANTS) else None) for side in (head, base)]
    all_red = any(z is None for z in zones)                # zones not readable on either side -> every row is red
    red_set = set().union(*[z for z in zones if z])
    red_ids = set()
    for rows in (head_rows, base_rows):
        for rid, tests in rows.items():
            if all_red or rid in red_set:
                red_ids |= set(tests)
    cache = {}

    def text(blob):
        if blob not in cache:
            cache[blob] = read(blob)
        return cache[blob]
    for nid in sorted(set(ids)):
        path, qual = split_nodeid(nid)
        if not path or not qual or path not in base or path not in head:
            continue
        if base[path] == head[path] and all(base.get(c) == head.get(c) for c in conftest_chain(path)):
            continue
        b_src, h_src = text(base[path]), text(head[path])
        b_ctx = tuple((c, text(base[c])) for c in conftest_chain(path) if c in base)
        h_ctx = tuple((c, text(head[c])) for c in conftest_chain(path) if c in head)
        if duplicates(h_src, qual) > 1:
            found.append(f"duplicate_test:{path}::{qual}@{hashlib.sha256(h_src.encode('utf-8')).hexdigest()[:32]}")
        db, dh = body_digest(b_src, qual, b_ctx), body_digest(h_src, qual, h_ctx)
        if db is None and dh is None:
            continue
        if db is not None and dh is None:          # the test is no longer a def (rebound to something else)
            found.append(f"map_test_body_changed:{path}::{qual}@{'0' * 32}")
            continue
        if db is None:
            continue
        tag = dh[:32]
        if db != dh:
            found.append(f"map_test_body_changed:{path}::{qual}@{tag}")
        if nid in red_ids:
            pb, ph = exit_profile(b_src, qual), exit_profile(h_src, qual)
            if pb is not None and ph is not None and any(ph[k] > pb.get(k, 0) for k in ph):
                found.append(f"early_exit:{path}::{qual}@{tag}")
    return sorted(set(found))


# ---------------------------------------------------------------- B34 attempt 3 (fix 1): the import closure of a test
# Review 4.1: a red-zone map test kept its digest while a module it imports (src/role_guard.py) patched the code under
# test. The object is the test WITH everything of the repo it imports: every module of the transitive import closure
# (resolved inside the repo: src/ is on pythonpath, the root via conftest.py) is part of the test.
#   map_import_changed:<module path>::<module>@<blob32 | deleted>
# one finding per changed file version (not per test), only for the closure of RED-zone map tests (zones unknown ->
# every row is red). Static limit (said, not hidden): a module name built at run time (importlib with a non-constant
# string, __import__(var)) cannot be resolved; the file holding such a call is in the closure, so its own change is
# still a finding, but the module it loads is not followed.
SEARCH_ROOTS = ("src/", "")


def _import_names(tree) -> list:
    """Dotted names a module may import (top level and nested), in source order; relative imports from the package."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out += [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            if n.module and not n.level:
                out.append(n.module)
                out += [n.module + "." + a.name for a in n.names if a.name != "*"]
        elif isinstance(n, ast.Call):
            f = n.func
            fname = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            if fname in ("import_module", "__import__") and n.args and isinstance(n.args[0], ast.Constant) \
                    and isinstance(n.args[0].value, str):
                out.append(n.args[0].value)
    return out


def _resolve(name: str, files) -> list:
    rel = name.replace(".", "/")
    out = []
    for root in SEARCH_ROOTS:
        for cand in (root + rel + ".py", root + rel + "/__init__.py"):
            if cand in files:
                out.append(cand)
    return out


def import_closure(start: list, files: dict, read: Callable[[str], str]) -> list:
    """Sorted repo paths reached by the imports of the start files (start files and conftest chains included)."""
    seen, todo = set(), list(start)
    while todo:
        p = todo.pop()
        if p in seen or p not in files:
            continue
        seen.add(p)
        for c in conftest_chain(p):
            if c in files and c not in seen:
                todo.append(c)
        try:
            tree = ast.parse(read(files[p]))
        except (SyntaxError, ValueError):
            continue
        for name in _import_names(tree):
            todo += [x for x in _resolve(name, files) if x not in seen]
            parts = name.split(".")
            for i in range(1, len(parts)):              # a.b.c -> package a/__init__.py and a/b/__init__.py run too
                todo += [x for x in _resolve(".".join(parts[:i]), files) if x not in seen]
    return sorted(seen)


def compare_map_imports(base: dict, head: dict, read: Callable[[str], str]) -> list:
    """Changed / added / deleted files in the import closure (base or head) of the red-zone map tests."""
    zones = [red_rows(read(side[INVARIANTS]) if side.get(INVARIANTS) else None) for side in (head, base)]
    all_red = any(z is None for z in zones)
    red_set = set().union(*[z for z in zones if z])
    starts = set()
    for side in (head, base):
        if side.get(MAP_CSV):
            for rid, tests in map_rows(read(side[MAP_CSV])).items():
                if all_red or rid in red_set:
                    starts |= {split_nodeid(t)[0] for t in tests}
    starts = sorted(s for s in starts if s)
    closure = set(import_closure(starts, base, read)) | set(import_closure(starts, head, read))
    found = []
    for p in sorted(closure - set(starts)):
        if base.get(p) == head.get(p):
            continue
        tag = head[p][:32] if p in head else "deleted"
        found.append(f"map_import_changed:{p}::<module>@{tag}")
    return found
