"""B39 tails (audits B36-B38): LOW-3 the integrity manifest and its verifier are in the guarded zone (a changed manifest
needs a signed consent line); LOW-4 the guard says honestly where the key anchor is checked; LOW-5 the block exchange
folders are ignored by git."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

import weakening_guard as wg

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("path", ["security_tools/manifest.sha256", "security_tools/update_manifest.ps1",
                                  "security_tools/new_tool.ps1", "src/integrity_manifest.py"])
def test_b39_low3_manifest_and_verifier_are_guarded(path):
    assert wg.is_guarded_path(path)


def test_b39_low3_liar_changed_manifest_is_a_guarded_finding():
    import hashlib
    base = {"security_tools/manifest.sha256": "a" * 64 + "  src/x.py\n", "src/x.py": "X = 1\n"}
    head = dict(base, **{"security_tools/manifest.sha256": "b" * 64 + "  src/x.py\n"})
    blobs_b = {p: hashlib.sha1(t.encode()).hexdigest() for p, t in base.items()}
    blobs_h = {p: hashlib.sha1(t.encode()).hexdigest() for p, t in head.items()}
    texts = {blobs_b[p]: t for p, t in base.items()} | {blobs_h[p]: t for p, t in head.items()}
    got = wg.compare_guarded(blobs_b, blobs_h, lambda b: texts[b])
    assert any(k.startswith("guarded_change:security_tools/manifest.sha256::") for k in got), got


def test_b39_low4_not_requested_text_names_the_snapshot_step():
    src = (ROOT / "tools" / "weakening_guard.py").read_text(encoding="utf-8")
    assert "CI passes --key-anchor from the repository variable" not in src
    assert "in CI the anchor is checked in the step" in src and "CONSENT_KEY_ANCHOR not_requested" in src


@pytest.mark.skipif(shutil.which("git") is None, reason="git not on PATH")
@pytest.mark.parametrize("rel", ["exchange/claude/b39/run_b39_report.txt", "exchange/claude/b39/run_b39.ps1",
                                 "exchange/gemini/x.json"])
def test_b39_low5_exchange_is_ignored_by_git(rel):
    r = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "--no-index", rel], capture_output=True)
    assert r.returncode == 0, rel
