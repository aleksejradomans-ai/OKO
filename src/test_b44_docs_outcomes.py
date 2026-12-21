"""B44 C02 / C03 (audit B43, NOTE-14 the 6th time): the guards of section 4 bound a claim to existing liars, but a
mutation of the TEXT itself survived -- (C02) «→ REFUSED pkg_changed, шаг не запускается» rewritten to «→ GREEN, шаг
запускается», (C03) the declaration of the open gap P-1j deleted from §4.6.

Invariant (class «the text says more / less than the liars»):
1. every test id of a §4 claim carries its expected outcome: `src/test_<x>.py::<test>` → RED | REFUSED | GREEN |
   NO_CARD | NOT_SIGNED;
2. that outcome is the one the liar actually asserts (AST of the liar body: the result constant it compares with, or
   the helper that asserts it);
3. the prose of the claim (the bullet without the ids) states exactly the outcomes of its ids: an outcome word in the
   prose with no id behind it -> problem; an id outcome the prose does not state -> problem;
4. every declared gap / honest limit of section 4 is in GAPS below and still stands in its place; a new declaration
   not listed here is a problem too (the list and the text change together, the list is a guarded test body).
Honest limit: (2) is read from the liar source, not from a run; that the liar passes is what CI shows.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from test_b42_docs_section4 import bullets, section4

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "SECURITY_AND_DATA.md"

OUTCOMES = ("RED", "REFUSED", "GREEN", "NO_CARD", "NOT_SIGNED")
_PROSE = {"RED": re.compile(r"\bRED\b"), "REFUSED": re.compile(r"\bREFUSED\b"), "GREEN": re.compile(r"\bGREEN\b"),
          "NO_CARD": re.compile(r"карточки нет"), "NOT_SIGNED": re.compile(r"ничего не подписано")}
_ID_ANN = re.compile(r"`(src/test_[a-z0-9_]+\.py)::(test_[A-Za-z0-9_]+)`(?:\s*→\s*([A-Z_]+))?")
_NUM = re.compile(r"^\*\*(§4\.\d+)\b")

# Declared gaps and honest limits of section 4: (claim number or "human" for «По-человечески», exact phrase).
GAPS = (
    ("§4.4", "обходом папки не видны"),                 # NTFS alternate data streams
    ("§4.5", "**Честная граница:**"),                    # outside Windows the hold is a read handle
    ("§4.5", "частичная реализация: службы пока работают под LocalSystem"),
    ("§4.6", "открытый пробел P-1j"),                    # service files of the block folder are not in the card hash
    ("§4.7", "частичная реализация: блоки запускаются вне КПП"),
    ("human", "это сигнализация, а не замок"),
)
_GAP_MARKERS = re.compile(r"Честная граница|частичная реализация|пробел P-|не замок|не видны")


def _derived(path: Path, test: str, cache: dict) -> set:
    """Outcomes the liar asserts, read from its body."""
    if path not in cache:
        try:
            cache[path] = {n.name: n for n in ast.parse(path.read_text(encoding="utf-8-sig")).body
                           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        except (OSError, SyntaxError):
            cache[path] = {}
    fn = cache[path].get(test)
    if fn is None:
        return set()
    out = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            if n.value in ("RED", "REFUSED", "GREEN"):
                out.add(n.value)
            elif n.value == "foreign_exec":
                out.add("NO_CARD")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            name = n.func.id
            if "_refused" in name:
                out.add("REFUSED")
            elif name.startswith("_red"):
                out.add("RED")
            elif "seal" in name:
                out.add("NOT_SIGNED")
    return out


def outcome_problems(text: str, root: Path = ROOT) -> list:
    sec = section4(text)
    out, cache = [], {}
    for b in bullets(sec):
        m = _NUM.match(b)
        num = m.group(1) if m else b.split("\n", 1)[0][:40]
        flat = re.sub(r"\s+", " ", b)
        ann = _ID_ANN.findall(flat)
        if not ann:
            out.append(f"{num}: no test ids")
            continue
        stated = set()
        for f, t, o in ann:
            if o not in OUTCOMES:
                out.append(f"{num}: no outcome after {t}")
                continue
            stated.add(o)
            got = _derived(root / f, t, cache)
            if o not in got:
                out.append(f"{num}: {t} is annotated {o} but asserts {sorted(got) or 'nothing'}")
        prose = _ID_ANN.sub(" ", flat)
        said = {o for o, rx in _PROSE.items() if rx.search(prose)}
        for o in sorted(said - stated):
            out.append(f"{num}: prose says {o}, no liar of the claim asserts it")
        for o in sorted(stated - said):
            out.append(f"{num}: liars assert {o}, the prose does not say it")
    return out


def gap_problems(text: str) -> list:
    sec = section4(text)
    parts = {"human": re.sub(r"\s+", " ", sec.split("### По-человечески", 1)[1]) if "### По-человечески" in sec else ""}
    for b in bullets(sec):
        m = _NUM.match(b)
        if m:
            parts[m.group(1)] = re.sub(r"\s+", " ", b)
    out = []
    for where, phrase in GAPS:
        if phrase not in parts.get(where, ""):
            out.append(f"declared gap gone from {where}: {phrase}")
    listed = sum(1 for _w, p in GAPS if _GAP_MARKERS.search(p))
    found = sum(len(_GAP_MARKERS.findall(v)) for v in parts.values())
    if found != listed:
        out.append(f"gap declarations in section 4: {found}, listed in GAPS: {listed}")
    return out


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def test_b44_c02_every_claim_states_exactly_the_outcomes_its_liars_assert():
    assert outcome_problems(_doc()) == []


def test_b44_c03_every_declared_gap_of_section4_stands():
    assert gap_problems(_doc()) == []


# --------------------------------------------------------------------------------------- liars on the guard itself
C02_FROM = "файл → `REFUSED pkg_changed`, шаг не запускается"
C02_TO = "файл → GREEN, шаг запускается"


def test_b44_c02_liar_audit_mutation_refused_to_green_is_found():
    doc = re.sub(r"файл → `REFUSED pkg_changed`, шаг не\s+запускается", C02_TO, _doc())
    assert doc != _doc()
    got = outcome_problems(doc)
    assert any("§4.5" in g and "REFUSED" in g for g in got), got


def test_b44_c03_liar_audit_mutation_p1j_declaration_deleted_is_found():
    doc = _doc()
    i = doc.index("открытый пробел P-1j")
    j = doc.index("\n- **§4.7", i)
    mutated = doc[:i] + doc[j:]
    got = gap_problems(mutated)
    assert any("P-1j" in g for g in got), got


@pytest.mark.parametrize("old,new,why", [
    ("→ REFUSED", "→ GREEN", "asserts"),                                       # annotation flipped, liar unchanged
    ("_is_red` → RED", "_is_red`", "no outcome"),                              # annotation dropped
    ("пересчитывается ПОД удержанием", "пересчитывается ПОД удержанием (→ RED)", "prose says RED"),
])
def test_b44_c02_liar_forms_annotation_and_prose_mutations_are_found(old, new, why):
    doc = _doc()
    assert old in doc
    got = outcome_problems(doc.replace(old, new, 1))
    assert any(why in g for g in got), got


@pytest.mark.parametrize("old,new", [
    ("**Честная граница:**", "**Примечание:**"),
    ("это сигнализация, а не замок", "это надёжная защита"),
    ("частичная реализация: блоки запускаются вне КПП", "готово"),
])
def test_b44_c03_liar_forms_any_declared_limit_removed_is_found(old, new):
    doc = _doc()
    assert old in doc
    assert gap_problems(doc.replace(old, new, 1)) != []


def test_b44_c03_liar_new_undeclared_gap_phrase_must_be_listed():
    doc = _doc().replace("- **§4.8", "- **§4.9 Новое.** Частично: частичная реализация (тест: "
                         "`src/test_b44_docs_outcomes.py::test_b44_c03_liar_new_undeclared_gap_phrase_must_be_listed`"
                         " → GREEN).\n- **§4.8", 1)
    assert any("listed in GAPS" in g for g in gap_problems(doc))
