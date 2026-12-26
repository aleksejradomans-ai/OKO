"""Защита от выхода за пределы выделенного каталога данных.

Два механизма, не один:
1. БЕЛЫЙ список (основной): путь обязан быть внутри BASE_DIR. Это
   структурно надёжнее чёрного списка — не нужно перечислять все опасные
   директории Windows, достаточно знать одну границу, внутри которой
   агенту разрешено работать.
2. ЧЁРНЫЙ список FORBIDDEN_PATHS (defense-in-depth): срабатывает ДОПОЛНИТЕЛЬНО,
   на случай если BASE_DIR когда-нибудь будет расширен до чего-то широкого
   (например, по ошибке конфигурации AI_BASE_DIR=C:\\) — тогда белый список
   сам по себе пропустил бы запись в C:\\Windows, а чёрный список остановит.

3. КОРЕНЬ (B46, S-2): сама граница тоже проверяется. Корень — папка на
   постоянном локальном диске: не корень диска, не съёмный / сетевой / неизвестный
   диск, не UNC и не служебная форма \\\\?\\. Чёрный список действует на любом диске
   (D:\\Windows), а не только на C:.
   Граница метода: вид диска спрашивается у Windows (GetDriveTypeW). Внешний диск,
   который сам называет себя постоянным, отличить нельзя. Вне Windows вид диска не
   определяется: там проверяются только корень «/» и чёрный список.

Оба списка проверяются после Path.resolve() — не до. Проверка нерезолвленного
пути бессмысленна: ".." и симлинки позволяют обойти любую строковую
проверку, выполненную до резолвинга.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path, PurePath, PureWindowsPath
from typing import Iterable, Optional


class SecurityAccessViolation(Exception):
    """Попытка доступа к пути за пределами разрешённой зоны."""


# Известные системные директории Windows, доступ к которым запрещён
# безусловно, даже если по ошибке окажутся технически "внутри" BASE_DIR
# (что само по себе уже сигнал неверной конфигурации, а не штатный сценарий).
# Список заведомо неполный — он не основной механизм защиты (см. docstring
# модуля), а второй барьер поверх белого списка.
FORBIDDEN_PATHS: tuple[Path, ...] = (
    Path(r"C:\Windows"),
    Path(r"C:\Program Files"),
    Path(r"C:\Program Files (x86)"),
    Path(r"C:\ProgramData"),
    Path(r"C:\System Volume Information"),
)


def _is_within(path: Path, parent: Path) -> bool:
    """True если path равен parent или лежит внутри него.
    Path.is_relative_to() появился в Python 3.9 — используем явную
    реализацию через relative_to для совместимости и предсказуемости
    поведения на обеих платформах (Windows-сравнение регистронезависимо
    на уровне ОС, но Path.resolve() уже нормализует регистр диска).
    """
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


SYSTEM_DIR_NAMES: frozenset[str] = frozenset({
    "windows", "program files", "program files (x86)", "programdata", "system volume information", "$recycle.bin"})


def system_dir(path: PurePath, system_root: Optional[str] = None) -> bool:
    """Системная папка Windows на ЛЮБОМ диске: по первому имени после диска или по SystemRoot."""
    if not isinstance(path, PureWindowsPath):
        return False
    parts = path.parts
    if len(parts) > 1 and parts[1].rstrip(" .").lower() in SYSTEM_DIR_NAMES:
        return True
    root = os.environ.get("SystemRoot", "") if system_root is None else system_root
    return bool(root) and path.is_relative_to(PureWindowsPath(root))


def special_form(raw: object) -> bool:
    """UNC и служебные формы Windows (сеть, \\\\?\\, \\\\.\\): диск по ним не определить, поэтому отказ."""
    return isinstance(raw, (str, PureWindowsPath)) and str(raw).replace("/", "\\").startswith("\\\\")


def drive_kind(path: Path) -> str:
    """fixed | removable | remote | cdrom | ramdisk | unknown; вне Windows — "posix" (не определяется)."""
    if sys.platform != "win32":
        return "posix"
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_unicode_buffer(1024)            # том, а не буква: диск может быть подключён в папку
    if not k32.GetVolumePathNameW(ctypes.c_wchar_p(str(path)), buf, ctypes.c_uint32(len(buf))):
        return "unknown"
    return {2: "removable", 3: "fixed", 4: "remote", 5: "cdrom", 6: "ramdisk"}.get(
        k32.GetDriveTypeW(ctypes.c_wchar_p(buf.value)), "unknown")


def check_root(root: Path) -> None:
    """Корень границы (уже после resolve()): не корень диска и только постоянный локальный диск."""
    if root == Path(root.anchor):
        raise SecurityAccessViolation(f"Allowed root {root} is a whole drive")
    kind = drive_kind(root)
    if kind not in ("fixed", "posix"):
        raise SecurityAccessViolation(f"Allowed root {root} is on a {kind} drive, a fixed local drive is required")


def guard_path(candidate: Path | str, allowed_root: Optional[Path] = None) -> Path:
    """Резолвит candidate и проверяет его против белого + чёрного списка.

    Возвращает резолвленный Path при успехе. Бросает SecurityAccessViolation
    при попытке выйти за пределы allowed_root (по умолчанию config.BASE_DIR)
    или при совпадении с FORBIDDEN_PATHS.

    allowed_root параметризован (не всегда жёстко config.BASE_DIR), потому
    что некоторые легитимные пути в системе лежат ВНЕ BASE_DIR намеренно —
    например, run_system.py резолвит путь к knowledge_indexer.py через
    os.path.dirname(os.path.abspath(__file__)), это src/, не data/. Вызывающий
    код должен явно указать, какая граница применима к конкретной операции,
    а не предполагать, что для агента есть только одна священная директория.

    config импортируется ЛЕНИВО, внутри функции, не на уровне модуля —
    это сознательное архитектурное решение, не недосмотр. config.py при
    импорте требует TELEGRAM_TOKEN и завершает процесс через sys.exit(1)
    при его отсутствии (см. _require_env). Если path_guard.py импортирует
    config жёстко на верхнем уровне, любой unit-тест ЭТОГО модуля — даже
    тест, не использующий config.BASE_DIR вообще (allowed_root передан
    явно) — требовал бы валидного TELEGRAM_TOKEN в окружении. Это случайная
    связанность, не отражающая реальную потребность данной функции.
    """
    if allowed_root is None:
        import config
        allowed_root = config.BASE_DIR

    if sys.platform == "win32" and (special_form(candidate) or special_form(allowed_root)):
        raise SecurityAccessViolation(f"Network or device path form is not allowed: {candidate} in {allowed_root}")

    resolved = Path(candidate).resolve()
    # allowed_root ДОЛЖЕН резолвиться той же функцией, что и candidate — иначе
    # на Windows возможно сравнение двух текстовых представлений одного и того
    # же физического пути (короткое 8.3-имя vs развёрнутое длинное имя),
    # которое relative_to() воспринимает как два разных пути и ложно
    # отклоняет легитимный запрос. Подтверждено реальным сбоем: tempfile
    # возвращает путь в одной форме, .resolve() на существующей части этого
    # же пути разворачивает его в другую форму — обе стороны сравнения
    # обязаны пройти через resolve() одинаково, не только candidate.
    allowed_root = Path(allowed_root).resolve()
    if sys.platform == "win32" and (special_form(resolved) or special_form(allowed_root)):   # буква сетевого диска
        raise SecurityAccessViolation(f"Path {resolved} resolves to a network path")

    if system_dir(resolved) or system_dir(allowed_root):
        raise SecurityAccessViolation(f"Path {resolved} falls within a system directory")
    check_root(allowed_root)

    for forbidden in FORBIDDEN_PATHS:
        if _is_within(resolved, forbidden):
            raise SecurityAccessViolation(
                f"Path {resolved} falls within forbidden system directory {forbidden}"
            )

    if not _is_within(resolved, allowed_root):
        raise SecurityAccessViolation(
            f"Path {resolved} is outside allowed root {allowed_root}"
        )

    return resolved
