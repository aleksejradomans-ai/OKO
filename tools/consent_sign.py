"""B34 A2 + addendum 1: Ed25519 key of the consent signatures (PC only; CI checks with src/consent_sig.py).

  python tools/consent_sign.py keygen    [--secrets-dir D]
  python tools/consent_sign.py pub       [--secrets-dir D] --out .github/consent_pub.txt
  python tools/consent_sign.py questions --new F [--new F] [--old F ...]

The private key is <BASE_DIR>/secrets/consent_ed25519 (src/secrets_paths.py; the folder must exist). keygen never
overwrites an existing key. There is NO sign command: only the live consent handler signs (src/consent_handler.py, at
the Operator's Telegram answer); block scripts are couriers and never sign. questions prints, per added line, the key,
the code and the question_sha16 the consent entry has to carry. keygen also writes the public half
consent_ed25519.pub next to the key; pub copies ONLY that public file (no command of this tool reads the key back). Output ASCII. Exit codes: 0 ok, 2 usage / key error."""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import consent_sig as sg  # noqa: E402
import weakening_guard as wg  # noqa: E402


def say(s: str) -> None:
    sys.stdout.buffer.write((s + "\n").encode("ascii", "backslashreplace"))
    sys.stdout.buffer.flush()


def _secrets_dir(arg: str) -> Path:
    if arg:
        return Path(arg)
    import secrets_paths
    return secrets_paths.secrets_dir()


def _allow(paths: list) -> dict:
    out = {}
    for p in paths:
        f = Path(p)
        if f.is_file():
            out.update(wg.parse_allow(f.read_text(encoding="utf-8-sig").splitlines())[0])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="consent_sign")
    ap.add_argument("cmd", choices=("keygen", "pub", "questions"))
    ap.add_argument("--secrets-dir", default="")
    ap.add_argument("--db", default=None)
    ap.add_argument("--new", action="append", default=[])
    ap.add_argument("--old", action="append", default=[])
    ap.add_argument("--out", default="")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "keygen":
            d = _secrets_dir(a.secrets_dir)
            if not d.is_dir():
                say(f"CONSENT_KEY_ERROR the secrets folder does not exist (no key outside it)")
                return 2
            p = d / sg.SECRET_NAME
            if p.exists():
                say("CONSENT_KEY exists (not overwritten)")
                return 0
            secret = os.urandom(32)
            fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as fh:
                fh.write(secret.hex() + "\n")
            (d / (sg.SECRET_NAME + ".pub")).write_bytes(sg.render_pub(sg.public_key(secret)).encode("ascii"))
            say(f"CONSENT_KEY created pub={sg.public_key(secret).hex()[:16]}")
            return 0
        if a.cmd == "pub":
            if not a.out:
                say("CONSENT_KEY_ERROR --out is required")
                return 2
            src = _secrets_dir(a.secrets_dir) / (sg.SECRET_NAME + ".pub")     # the public half only: no key read
            pub, errs = sg.parse_pub(src.read_text(encoding="ascii").splitlines())
            if pub is None:
                say("CONSENT_KEY_ERROR public key file does not parse")
                return 2
            Path(a.out).write_bytes(sg.render_pub(pub).encode("ascii"))
            say(f"CONSENT_PUB written key={pub.hex()[:16]}")
            return 0
        if a.cmd == "questions":
            delta = sg.delta_lines(_allow(a.old), _allow(a.new))
            for k, v in sorted(delta.items()):
                say(f"CONSENT_QUESTION {sg.question_sha16(k, v)} code={v[2]} key={k}")
            say(f"CONSENT_QUESTIONS added={len(delta)}")
            return 0
        return 2
    except (OSError, ValueError) as e:
        say(f"CONSENT_KEY_ERROR {type(e).__name__}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
