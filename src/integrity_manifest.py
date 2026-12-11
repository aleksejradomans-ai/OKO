"""integrity_manifest.py -- B36 fix2: реальная сверка security_tools/manifest.sha256 перед применением патча.

До B36 docstring src/static_analyzer.py утверждал, что security_tools/apply_patch.ps1 сверяет manifest.sha256 до запуска
PatchApplier. Такого скрипта не было, манифест никто не читал (заявление без механизма). Теперь:
  - verify(root) читает манифест (UTF-8 с BOM или без, строки CRLF / LF, `<64 hex> <путь>`, путь относительно корня
    репозитория, разделители `\\`, `\\\\` или `/`), считает sha256 каждого файла и возвращает список проблем;
  - пусто = всё совпало. Нет манифеста, пустой манифест, битая строка, путь вне корня, нет файла, другой хэш --
    проблема (fail-closed);
  - protected(root) -- файлы манифеста и сам манифест: PatchApplier их не патчит (защита от самоослабления патчем).
Только стандартная библиотека. Манифест пересчитывает security_tools/update_manifest.ps1 (на ПК, по решению Оператора)."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Optional

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_REL = "security_tools/manifest.sha256"
_LINE_RE = re.compile(r"^([0-9A-Fa-f]{64})[ \t]+(\S(?:.*\S)?)$")


class IntegrityError(Exception):
    """Манифест не сходится с файлами -- применять патч нельзя."""


def _norm(raw: str) -> Optional[str]:
    """`src\\x.py`, `src\\\\x.py`, `src/x.py` -> `src/x.py`; абсолютный путь, диск, `..` -> None."""
    p = re.sub(r"[\\/]+", "/", raw.strip())
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        return None
    parts = PurePosixPath(p).parts
    if any(x in ("..", ".") for x in parts):
        return None
    return "/".join(parts)


def parse(text: str) -> tuple:
    """-> ([(sha256 lower, путь posix)], [ошибки])."""
    rows, errs = [], []
    for i, raw in enumerate(text.splitlines(), start=1):
        ln = raw.strip().lstrip("﻿")
        if not ln:
            continue
        m = _LINE_RE.match(ln)
        rel = _norm(m.group(2)) if m else None
        if not m or rel is None:
            errs.append(f"line {i}: '<sha256> <relative path>' expected")
            continue
        rows.append((m.group(1).lower(), rel))
    if not rows and not errs:
        errs.append("manifest is empty")
    return rows, errs


def _sha256(p: Path) -> Optional[str]:
    h = hashlib.sha256()
    try:
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except (OSError, ValueError):
        return None
    return h.hexdigest()


def verify(root: Path = ROOT, manifest: Optional[Path] = None) -> list:
    """Проблемы сверки (пусто = манифест сходится со всеми файлами)."""
    root = Path(root)
    mpath = Path(manifest) if manifest is not None else root / MANIFEST_REL
    try:
        text = mpath.read_bytes().decode("utf-8-sig")
    except OSError:
        return [f"no manifest {MANIFEST_REL}"]
    except UnicodeDecodeError:
        return [f"{MANIFEST_REL}: not UTF-8"]
    rows, errs = parse(text)
    probs = [f"{MANIFEST_REL}: {e}" for e in errs]
    for want, rel in rows:
        got = _sha256(root / rel)
        if got is None:
            probs.append(f"{rel}: missing")
        elif got != want:
            probs.append(f"{rel}: sha256 differs from the manifest")
    return probs


def require(root: Path = ROOT, manifest: Optional[Path] = None) -> None:
    probs = verify(root, manifest)
    if probs:
        raise IntegrityError("; ".join(probs))


def protected(root: Path = ROOT, manifest: Optional[Path] = None) -> set:
    """Абсолютные пути файлов манифеста + сам манифест (их PatchApplier не патчит)."""
    root = Path(root)
    mpath = Path(manifest) if manifest is not None else root / MANIFEST_REL
    out = {mpath.resolve()}
    try:
        rows, _ = parse(mpath.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return out
    return out | {(root / rel).resolve() for _h, rel in rows}
