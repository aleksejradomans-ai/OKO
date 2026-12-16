"""B43 NOTE-14 (audit B42; P7 the 5th time in a row): the B42 guard checked that a guarantee of section 4 named a test
FILE, not that the named thing was the liar of that guarantee. Class (rule 25): a guarantee in a document = an exact
liar id. Invariant: every bullet of section 4 of docs/SECURITY_AND_DATA.md carries a number `§4.N` (1, 2, 3 ... without
gaps or repeats) and, after "тест:", exact ids `src/test_<x>.py::<test function>`; every id names a test function that
exists in that file (AST), and at least one id of the bullet is a liar (`_liar_` in its name).
Honest limit: the guard binds a claim to its liars; that those liars fail when the claim is broken is shown by the
mutants of each block (impl/guard mutation smoke), not by this file."""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from test_b42_docs_section4 import bullets, section4

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "SECURITY_AND_DATA.md"
_ID = re.compile(r"(src/test_[a-z0-9_]+\.py)::(test_[A-Za-z0-9_]+)")
_NUM = re.compile(r"^\*\*§4\.(\d+)\b")


def _tests_of(path: Path) -> set:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError):
        return set()
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name.startswith("test_")}


def claim_problems(sec: str, root: Path = ROOT) -> list:
    out, nums = [], []
    bl = bullets(sec)
    if not bl:
        return ["section 4 has no bullets"]
    cache: dict = {}
    for b in bl:
        head = b.split("\n", 1)[0][:60]
        m = _NUM.match(b)
        if not m:
            out.append(f"no claim number: {head}")
        else:
            nums.append(int(m.group(1)))
        tail = b[b.index("тест:"):] if "тест:" in b else ""
        ids = _ID.findall(re.sub(r"\s+", "", tail))
        if not ids:
            out.append(f"no exact liar id: {head}")
            continue
        for f, t in ids:
            if f not in cache:
                cache[f] = _tests_of(root / f)
            if t not in cache[f]:
                out.append(f"missing test {f}::{t}: {head}")
        if not any("_liar_" in t for _f, t in ids):
            out.append(f"no liar among the ids: {head}")
    if nums and nums != list(range(1, len(nums) + 1)):
        out.append(f"claim numbers not 1..n: {nums}")
    return out


def test_b43_note14_every_claim_of_section4_is_bound_to_existing_liars():
    assert claim_problems(section4(DOC.read_text(encoding="utf-8"))) == []


_OK = "`src/test_b43_docs_claims.py::test_b43_note14_liar_claim_without_a_bound_liar_is_found`"


@pytest.mark.parametrize("bad,why", [
    ("## 4. X\n\n- **Замок.** Закрыто (тест: " + _OK + ").\n\n## 5. Y\n", "no claim number"),
    ("## 4. X\n\n- **§4.1 Замок.** Закрыто (тест: `src/test_b43_docs_claims.py`).\n\n## 5. Y\n", "no exact liar id"),
    ("## 4. X\n\n- **§4.1 Замок.** Закрыто (тест: `src/test_b43_docs_claims.py::test_never_written`).\n\n## 5. Y\n",
     "missing test"),
    ("## 4. X\n\n- **§4.1 Замок.** Закрыто (тест: "
     "`src/test_b43_docs_claims.py::test_b43_note14_every_claim_of_section4_is_bound_to_existing_liars`).\n\n## 5. Y\n",
     "no liar among the ids"),
    ("## 4. X\n\n- **§4.1 А.** (тест: " + _OK + ").\n- **§4.3 Б.** (тест: " + _OK + ").\n\n## 5. Y\n",
     "claim numbers not 1..n"),
])
def test_b43_note14_liar_claim_without_a_bound_liar_is_found(bad, why):
    got = claim_problems(section4(bad))
    assert got and why in got[0], got


def test_b43_note14_id_split_over_lines_still_counts():
    sec = "## 4. X\n\n- **§4.1 А.** (тест:\n  " + _OK + ").\n\n## 5. Y\n"
    assert claim_problems(section4(sec)) == []
