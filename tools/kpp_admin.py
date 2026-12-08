"""B35: Operator steps of the checkpoint (KPP) on the PC -- run by hand in a PowerShell window, never by the bot.

  python tools/kpp_admin.py init          -> creates kpp.db (data/state/kpp.db or OKO_KPP_DB); the bot never creates it
  python tools/kpp_admin.py word-set      -> asks the PROMOTE secret word twice under stars; keeps only the fingerprint
                                             (salt + scrypt) in <BASE_DIR>/secrets/kpp_word.json, outside git
  python tools/kpp_admin.py word-reset    -> clears the 3-errors lock (silence) of the word
  python tools/kpp_admin.py pkg <block>   -> prints the package sha16 the KPP computes for <root>/<block> (for REQUEST)
The word is never printed, logged or passed on the command line. ASCII output only."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import kpp  # noqa: E402


def _masked(prompt: str) -> str:
    """Input under stars (Windows console); elsewhere getpass (no echo)."""
    try:
        import msvcrt
    except ImportError:
        import getpass
        return getpass.getpass(prompt)
    sys.stdout.write(prompt)
    sys.stdout.flush()
    buf = []
    while True:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            sys.stdout.write("\n")
            return "".join(buf)
        if ch == "\x03":
            raise KeyboardInterrupt
        if ch == "\b":
            if buf:
                buf.pop()
                sys.stdout.write("\b \b")
        else:
            buf.append(ch)
            sys.stdout.write("*")
        sys.stdout.flush()


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if not a:
        print(__doc__)
        return 2
    if a[0] == "init":
        kpp.init_db(kpp.default_db())
        print("KPP init: kpp.db ready")
        return 0
    if a[0] == "word-set":
        w1 = _masked("word: ")
        w2 = _masked("again: ")
        if w1 != w2:
            print("KPP word: the two entries differ, nothing written")
            return 3
        try:
            kpp.set_word(w1, kpp.default_word_file())
        except ValueError:
            print("KPP word: length 6..128, nothing written")
            return 3
        print("KPP word: fingerprint written (the word itself is not kept)")
        return 0
    if a[0] == "word-reset":
        kpp.reset_word(kpp.default_db())
        print("KPP word: lock cleared")
        return 0
    if a[0] == "pkg" and len(a) == 2:
        pkg, why, _n = kpp.package_sha16(kpp.default_root(), a[1])
        print(f"KPP pkg block={a[1]} sha16={pkg or '-'} reason={why or 'complete'}")
        return 0 if pkg else 3
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
