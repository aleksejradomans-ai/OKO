"""B43 S0a-1 (audit B42, LOW): notify_wait read the text file as strict UTF-8 and caught only OSError -- a file written
by Windows PowerShell 5.1 (Set-Content -> cp1251) or Out-File (UTF-16 with BOM) raised UnicodeDecodeError: exit 1,
no message, and the helper runs hidden, so nobody saw it. Class (rule 25): the signal helper never fails silently --
any text file gives the text or exit 2 with a line. Liars w7..w11."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parent.parent / "tools" / "notify_wait.py"
TEXT = "Око ждёт подтверждения UAC: блок B43"


def _load():
    spec = importlib.util.spec_from_file_location("oko_notify_wait_tool_b43", TOOL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["oko_notify_wait_tool_b43"] = mod
    spec.loader.exec_module(mod)
    return mod


nw = _load()


@pytest.mark.parametrize("name,data", [
    ("w7_cp1251", TEXT.encode("cp1251")),
    ("w8_utf16_bom", TEXT.encode("utf-16")),
    ("w9_utf8_bom", b"\xef\xbb\xbf" + TEXT.encode("utf-8")),
    ("w9b_utf8", TEXT.encode("utf-8")),
    ("w9c_utf16_be_bom", b"\xfe\xff" + TEXT.encode("utf-16-be")),
])
def test_b43_s0a1_liar_any_windows_encoding_gives_the_text(tmp_path, name, data):
    f = tmp_path / f"{name}.txt"
    f.write_bytes(data)
    assert nw.read_text_any(f) == TEXT


def test_b43_s0a1_liar_w10_cp1251_file_through_main_is_not_an_error(tmp_path, capsys):
    f = tmp_path / "t.txt"
    f.write_bytes(TEXT.encode("cp1251"))
    stop = tmp_path / "stop.flag"
    stop.write_text("x", encoding="utf-8")                     # nothing is sent: the stop file is already there
    rc = nw.main(["--status", "ASK", "--text-file", str(f), "--stop-file", str(stop), "--env", str(tmp_path / ".env")])
    assert rc == 0 and "error" not in capsys.readouterr().out


@pytest.mark.parametrize("data", [b"", b"\xff\xfe", b"\xef\xbb\xbf   ", b"\x00\x00"])
def test_b43_s0a1_liar_w11_empty_after_decoding_is_exit_2_with_a_line(tmp_path, capsys, data):
    f = tmp_path / "t.txt"
    f.write_bytes(data)
    rc = nw.main(["--status", "ASK", "--text-file", str(f), "--stop-file", str(tmp_path / "s"),
                  "--env", str(tmp_path / ".env")])
    assert rc == 2 and "NOTIFY_WAIT error" in capsys.readouterr().out


def test_b43_s0a1_unreadable_is_exit_2_with_a_line(tmp_path, capsys):
    rc = nw.main(["--status", "ASK", "--text-file", str(tmp_path / "missing.txt"), "--stop-file", str(tmp_path / "s"),
                  "--env", str(tmp_path / ".env")])
    assert rc == 2 and "unreadable" in capsys.readouterr().out
