"""B36 fix2: security_tools/manifest.sha256 действительно сверяется (src/integrity_manifest.py) перед применением патча
(PatchApplier.apply); раньше это только утверждалось в docstring static_analyzer. Тесты-лжецы: каждая порча -> отказ."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import integrity_manifest as im
from src.patch_applier import PatchApplier

ROOT = Path(__file__).resolve().parent.parent


def _repo(tmp_path, body: bytes = b"x = 1\n", line=None, bom=True, crlf=True):
    (tmp_path / "src").mkdir()
    (tmp_path / "security_tools").mkdir()
    (tmp_path / "src" / "guarded.py").write_bytes(body)
    h = hashlib.sha256(body).hexdigest().upper()
    ln = line if line is not None else f"{h} src\\guarded.py"
    text = ln + ("\r\n" if crlf else "\n")
    (tmp_path / im.MANIFEST_REL).write_bytes((b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8"))
    return tmp_path


def test_b36_im_the_real_manifest_matches_the_tree():
    """Манифест репозитория сходится с файлами (15 строк: + сам механизм, fix3)."""
    assert im.verify(ROOT) == []
    rows, errs = im.parse((ROOT / im.MANIFEST_REL).read_bytes().decode("utf-8-sig"))
    paths = {r for _h, r in rows}
    assert errs == [] and len(rows) == 15 and {"src/patch_applier.py", "src/integrity_manifest.py",
                                               "security_tools/update_manifest.ps1"} <= paths     # fix3 IM-SELF


@pytest.mark.parametrize("sep", ["src\\guarded.py", "src\\\\guarded.py", "src/guarded.py"])
@pytest.mark.parametrize("bom,crlf", [(True, True), (False, False), (True, False)])
def test_b36_im_formats_accepted(tmp_path, sep, bom, crlf):
    h = hashlib.sha256(b"x = 1\n").hexdigest()
    r = _repo(tmp_path, line=f"{h} {sep}", bom=bom, crlf=crlf)
    assert im.verify(r) == []


@pytest.mark.parametrize("line,why", [
    ("0" * 64 + " src\\guarded.py", "differs"),                  # другой хэш
    ("abc src\\guarded.py", "expected"),                         # битая строка
    ("{h} src\\missing.py", "missing"),                          # нет файла
    ("{h} ..\\outside.py", "expected"),                          # путь вне корня
    ("{h} C:\\proj\\src\\guarded.py", "expected"),               # абсолютный путь
    ("", "empty"),                                               # пустой манифест
])
def test_b36_im_liar_each_spoiling_is_a_problem(tmp_path, line, why):
    h = hashlib.sha256(b"x = 1\n").hexdigest()
    r = _repo(tmp_path, line=line.format(h=h))
    probs = im.verify(r)
    assert probs and why in "; ".join(probs), probs
    with pytest.raises(im.IntegrityError):
        im.require(r)


def test_b36_im_liar_no_manifest(tmp_path):
    r = _repo(tmp_path)
    (r / im.MANIFEST_REL).unlink()
    assert im.verify(r) == [f"no manifest {im.MANIFEST_REL}"]


def test_b36_im_liar_file_changed_after_the_manifest(tmp_path):
    r = _repo(tmp_path)
    (r / "src" / "guarded.py").write_bytes(b"x = 2\n")
    assert "sha256 differs" in im.verify(r)[0]


class _NoSandbox:
    def run_tests(self, **kw):
        raise AssertionError("sandbox must not run when the integrity check fails")


def test_b36_im_liar_patch_applier_refuses_on_a_broken_manifest(tmp_path):
    """PatchApplier.apply: манифест не сходится -> отказ ДО статического анализа и песочницы (fail-closed)."""
    r = _repo(tmp_path)
    (r / "src" / "guarded.py").write_bytes(b"x = 2\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    out = PatchApplier(proj, snapshot_manager=None, sandbox_environment=_NoSandbox(), integrity_root=r).apply(
        "m.py", "y = 1\n")
    assert out.success is False and out.stage_failed == "integrity" and "differs" in out.detail


def test_b36_im_liar_patch_applier_refuses_to_patch_a_protected_file(tmp_path):
    """Файл из манифеста (и сам манифест) PatchApplier не патчит -- защита от самоослабления патчем."""
    r = _repo(tmp_path)
    for rel in ("src/guarded.py", im.MANIFEST_REL):
        out = PatchApplier(r, snapshot_manager=None, sandbox_environment=_NoSandbox(), integrity_root=r).apply(
            rel, "y = 1\n")
        assert out.success is False and out.stage_failed == "integrity" and "protected" in out.detail, rel


def test_b36_im_static_analyzer_docstring_tells_the_truth():
    import src.static_analyzer as sa
    doc = sa.__doc__
    assert "integrity_manifest" in doc and "apply_patch.ps1, который сверяет" not in doc
    assert not (ROOT / "security_tools" / "apply_patch.ps1").exists()
    ps1 = (ROOT / "security_tools" / "update_manifest.ps1").read_text(encoding="utf-8-sig")
    assert "src\\\\" not in ps1


def test_b36_pol002_is_checkable_without_a_metric():
    """B36 fix2: POL_002 без «entropy threshold» (числа и формулы не было); ID и разбор вердикта прежние."""
    from src.manifesto import Manifesto
    m = Manifesto()
    rule = m.rules_by_id()["POL_002"]
    assert "entropy" not in rule.text.lower() and "threshold" not in rule.text.lower()
    assert "cannot both be true" in rule.text and rule is m.HALT_CONDITION


@pytest.mark.parametrize("rel", ["integrity_manifest.py", "patch_applier.py", "static_analyzer.py"])
def test_b36_im_liar_the_mechanism_protects_itself(rel):
    """fix3 IM-SELF: патч самого проверяющего модуля (project_root = src реального репозитория) -> отказ."""
    out = PatchApplier(ROOT / "src", snapshot_manager=None, sandbox_environment=_NoSandbox()).apply(
        rel, "def verify(*a, **k):\n    return []\n")
    assert out.success is False and out.stage_failed == "integrity" and "protected" in out.detail, out


def test_b36_im_update_script_is_protected_too():
    assert (ROOT / "security_tools" / "update_manifest.ps1").resolve() in im.protected(ROOT)
    assert (ROOT / im.MANIFEST_REL).resolve() in im.protected(ROOT)


def test_b36_im_protected_matches_through_dot_dot_and_relative_roots(tmp_path, monkeypatch):
    """T20: protected() сравнивает разрешённые пути -- корень вида «x/../repo» или относительный не обходит охрану."""
    (tmp_path / "repo").mkdir()
    r = _repo(tmp_path / "repo")
    (tmp_path / "x").mkdir()
    odd = tmp_path / "x" / ".." / "repo"
    assert (r / "src" / "guarded.py").resolve() in im.protected(odd)
    monkeypatch.chdir(tmp_path)
    assert (r / "src" / "guarded.py").resolve() in im.protected(Path("repo"))
    out = PatchApplier(r, snapshot_manager=None, sandbox_environment=_NoSandbox(), integrity_root=odd).apply(
        "src/guarded.py", "y = 1\n")
    assert out.success is False and out.stage_failed == "integrity"


def _need_symlinks(tmp_path) -> None:
    """The two TOCTOU liars below plant a symlink mid-sandbox. Windows without the symlink privilege (a non-admin PC
    account, WinError 1314) cannot create one -- the attack itself is then impossible for that account, so the liar is
    skipped with that reason instead of failing at the wrong stage. CI runners (Linux; Windows as admin) run it."""
    import os
    probe = tmp_path / "_symlink_probe"
    try:
        os.symlink(tmp_path, probe, target_is_directory=True)
    except OSError as e:
        if os.name == "nt" and getattr(e, "winerror", None) == 1314:
            pytest.skip("symlink privilege missing on this Windows account (WinError 1314)")
        raise
    os.rmdir(probe) if os.name == "nt" else probe.unlink()     # a directory link: rmdir on Windows, unlink elsewhere


class _SwapSandbox:
    """Песочница «прошла», а пока она шла, цель подменили симлинком на охраняемый файл (TOCTOU)."""
    def __init__(self, target, protected_file):
        self.target, self.protected_file = target, protected_file

    def run_tests(self, **kw):
        import os
        os.symlink(self.protected_file, self.target)
        return SimpleNamespace(success=True, returncode=0, stdout="", stderr="", sandbox_dir="x")

    def cleanup(self, d):
        pass


class _Snap:
    def snapshot(self, p):
        raise AssertionError("must not get to the snapshot")


def test_b36_im_liar_target_swapped_for_a_symlink_during_the_sandbox(tmp_path):
    """fix3 IM-TOCTOU: охрана повторяется в _commit; цель-симлинк на охраняемый файл -> отказ, файл цел."""
    _need_symlinks(tmp_path)
    r = _repo(tmp_path)
    guarded = r / "src" / "guarded.py"
    before = guarded.read_bytes()
    target = r / "src" / "new_module.py"
    out = PatchApplier(r, snapshot_manager=_Snap(), sandbox_environment=_SwapSandbox(target, guarded),
                       integrity_root=r).apply("src/new_module.py", "y = 1\n")
    assert out.success is False and out.stage_failed == "commit" and "symlink" in out.detail, out
    assert guarded.read_bytes() == before


class _DirSwapSandbox:
    """Пока шла песочница, РОДИТЕЛЬСКИЙ каталог цели подменили ссылкой на каталог охраняемого файла (M15)."""
    def __init__(self, work, real):
        self.work, self.real = work, real

    def run_tests(self, **kw):
        import os
        self.work.rmdir()
        os.symlink(self.real, self.work, target_is_directory=True)
        return SimpleNamespace(success=True, returncode=0, stdout="", stderr="", sandbox_dir="x")

    def cleanup(self, d):
        pass


class _TamperSandbox:
    """Пока шла песочница, охраняемый файл изменили (манифест больше не сходится) -- M16."""
    def __init__(self, guarded):
        self.guarded = guarded

    def run_tests(self, **kw):
        self.guarded.write_bytes(b"x = 666\n")
        return SimpleNamespace(success=True, returncode=0, stdout="", stderr="", sandbox_dir="x")

    def cleanup(self, d):
        pass


def test_b36_im_liar_parent_dir_swapped_to_the_protected_dir_during_the_sandbox(tmp_path):
    """fix4 M15: цель сама не симлинк, но её каталог стал ссылкой на src/ -- повторная охрана в _commit -> отказ."""
    _need_symlinks(tmp_path)
    r = _repo(tmp_path)
    (r / "work").mkdir()
    guarded = r / "src" / "guarded.py"
    before = guarded.read_bytes()
    out = PatchApplier(r, snapshot_manager=_Snap(), sandbox_environment=_DirSwapSandbox(r / "work", r / "src"),
                       integrity_root=r).apply("work/guarded.py", "y = 1\n")
    assert out.success is False and out.stage_failed == "commit" and "protected" in out.detail, out
    assert guarded.read_bytes() == before


def test_b36_im_liar_protected_file_changed_during_the_sandbox(tmp_path):
    """fix4 M16: манифест перестал сходиться во время песочницы -- повторная сверка в _commit -> отказ, запись не идёт."""
    r = _repo(tmp_path)
    out = PatchApplier(r, snapshot_manager=_Snap(), sandbox_environment=_TamperSandbox(r / "src" / "guarded.py"),
                       integrity_root=r).apply("src/new_module.py", "y = 1\n")
    assert out.success is False and out.stage_failed == "commit" and "integrity" in out.detail, out
    assert not (r / "src" / "new_module.py").exists()
