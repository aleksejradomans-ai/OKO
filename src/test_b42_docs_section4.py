"""B42 NOTE-14 (audit B41; P7 the 4th time in a row): section 4 of docs/SECURITY_AND_DATA.md promised more than the
code (refuted by P-1h). Class (rule 25): a guarantee in a document only with a reference to a liar test that exists.
Invariant: every bullet of section 4 names at least one test file (`src/test_*.py`) after "тест:", and every named test
file exists in the repository. Liars: a bullet without a test reference, a reference to a missing file."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "SECURITY_AND_DATA.md"


def section4(text: str) -> str:
    m = re.search(r"^## 4\..*?(?=^## 5\.|\Z)", text, re.S | re.M)
    return m.group(0) if m else ""


def bullets(sec: str) -> list:
    body = sec.split("### По-человечески")[0]
    return [b.strip() for b in re.split(r"^- ", body, flags=re.M)[1:]]


def problems(sec: str, root: Path = ROOT) -> list:
    out = []
    bl = bullets(sec)
    if not bl:
        return ["section 4 has no bullets"]
    for b in bl:
        head = b.split("\n", 1)[0][:60]
        if "тест:" not in b:
            out.append(f"no test reference: {head}")
            continue
        refs = re.findall(r"src/test_[a-z0-9_]+\.py", b[b.index("тест:"):])
        if not refs:
            out.append(f"no test file after 'тест:': {head}")
        for r in refs:
            if not (root / r).is_file():
                out.append(f"missing test file {r}: {head}")
    return out


def test_b42_note14_every_guarantee_of_section4_names_an_existing_liar_test():
    assert problems(section4(DOC.read_text(encoding="utf-8"))) == []


@pytest.mark.parametrize("bad,why", [
    ("## 4. X\n\n- **Замок.** Всё закрыто навсегда.\n\n## 5. Y\n", "no test reference"),
    ("## 4. X\n\n- **Замок.** Закрыто (тест: смотри выше).\n\n## 5. Y\n", "no test file"),
    ("## 4. X\n\n- **Замок.** Закрыто (тест: `src/test_zz_never_written.py`).\n\n## 5. Y\n", "missing test file"),
])
def test_b42_note14_liar_unbacked_promise_is_found(bad, why):
    got = problems(section4(bad))
    assert got and why in got[0]
