"""consent_bot.py -- B34 attempt 3 (Operator Q1 / Q7): the host-only Telegram command `/consent` (texts for the
Operator in Russian; src/bot.py only wires it, commands are routed before the model).

The bot SHOWS the exact allow line before any answer; the live handler (src/consent_handler.answer_live) writes the
journal entry and the seal only after the Operator confirmed the key fingerprint in Telegram (journal entry
question_id = consent_pub:<fp16>, code consent_key_fp, source telegram, origin live) -- this closes the first-use
self-seal. Questions come from <BASE_DIR>/consent_pending/questions_<block>.txt (pass 1 of the block run writes it: a
courier file; the Operator seals what the bot SHOWED). The desktop window has no route here and any channel but
Telegram is refused. The private key file must be readable only by the bot service account (Operator step).
Standard library only."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Optional

import consent as cs
import consent_sig as sg
import weakening_guard as wg
from consent_handler import (KEY_FP_CODE, answer_live, answer_live_batch, fingerprint, key_confirmed, load_secret,
                             read_questions)


def _pub_of(secret_path: Path) -> Optional[bytes]:
    try:
        sec = load_secret(secret_path)
    except OSError:
        return None
    return sg.public_key(sec) if sec else None


# B38 (PLAN priority 1, Operator 12.12): ONE answer signs the whole block. `/consent all` shows a card -- block, number
# of lines, the list and the manifest code; `/consent all <manifest16> 1` signs exactly that set. The manifest is the
# sha16 of every open (not yet sealed) question line of ONE block and ONE zone: code, key, reason, day, version. Any
# change of a single line, an added or removed line, a second block, a manifest of an earlier set -> nothing is signed.
# Each line still gets its own live journal entry and its own Ed25519 seal, so CI checks exactly what it checked before.
# B39 C-B1 (audit B38, MEDIUM, Operator Q1=[1] 12.12): no blind signature. The card shows per line the kind, the path,
# the reason (80 chars) and the first 8 hex of the version. Lines of the RED ZONE (guarded_change, anything under
# .github/, the guard / workflow / consent modules) never ride in the ordinary package: `/consent all` covers only the
# ordinary lines; the red lines get their own package `/consent red` whose card shows every line in FULL (key, reason,
# day, version) and its own manifest code. B39 LOW-9: the seals of a package are written in one write
# (consent_handler.answer_live_batch) -- a failure in the middle leaves no seal of the set.
BATCH_TAG = "oko-consent-batch-v2"
RED_KINDS = ("guarded_change",)
RED_PATHS = ("src/workflow_guard.py", "src/weakening_guard.py", "tools/weakening_guard.py", "src/map_body_guard.py",
             "src/consent_sig.py", "src/consent_handler.py", "src/consent_bot.py", "src/consent.py",
             "tools/consent_lines.py", "tools/audit_gate.py")
ZONES = {"all": "обычные", "red": "красная зона"}


def key_parts(key: str) -> tuple:
    """allow-line key -> (kind, path): 'guarded_change:src/x.py::<module>@<blob>' -> ('guarded_change', 'src/x.py')."""
    kind, _, rest = str(key).partition(":")
    return kind, rest.split("::")[0]


def is_red(key: str) -> bool:
    """B40 LOW-11 (audit B39): ONE source of the red zone -- the guarded zone of the weakening guard
    (weakening_guard.is_guarded_path: guarded files, tools/, workflows, conftest / pytest config / dependency files),
    plus every .github/ path and the kinds in RED_KINDS. RED_PATHS stays as a list for the card text only; a test keeps
    it a subset of the guarded zone, so the two lists cannot drift apart."""
    kind, path = key_parts(key)
    return kind in RED_KINDS or path.startswith(".github/") or path in RED_PATHS or wg.is_guarded_path(path)


def sealed_keys(pending_dir: Path, block: str) -> set:
    """{(key, version)} already sealed in the pending file of the block (outside git)."""
    from consent_handler import pending_path
    out = set()
    try:
        for ln in pending_path(pending_dir, block).read_text(encoding="utf-8").splitlines():
            parts = [x.strip() for x in ln.split("|")]
            if len(parts) == 5 and parts[1] == block:
                out.add((parts[0], parts[3]))
    except OSError:
        pass
    return out


def open_batch(qs: dict, pending_dir: Path, zone: str = "all") -> tuple:
    """-> (block | None, [(code, key, reason, day, version)] of the zone sorted by code, manifest16 | None, problem).
    zone: 'all' (ordinary lines) | 'red' (red zone). problem: '' | 'none' (nothing open in the zone) | 'blocks' (open
    lines of more than one block, any zone)."""
    if zone not in ZONES:
        raise ValueError("zone")
    rows = {}
    for code, (block, key, reason, day, version) in qs.items():
        if (key, version) not in sealed_keys(pending_dir, block):
            rows.setdefault(block, []).append((code, key, reason, day, version))
    if len(rows) > 1:
        return None, [], None, "blocks"
    if not rows:
        return None, [], None, "none"
    block, items = next(iter(rows.items()))
    items = sorted(x for x in items if is_red(x[1]) == (zone == "red"))
    if not items:
        return block, [], None, "none"
    text = BATCH_TAG + "|" + zone + "|" + block + "\n" + "\n".join("|".join(x) for x in items)
    return block, items, sg.sha16(text.encode("utf-8")), ""


def card_line(item: tuple) -> str:
    """One line of the ordinary card: code, kind, path, reason (80 chars), 8 hex of the version."""
    code, key, reason, _day, version = item
    kind, path = key_parts(key)
    r = reason if len(reason) <= 80 else reason[:79] + "…"
    return f"· {code}: {kind} {path} -- {r} · v{version[:8]}"


def card_full(item: tuple) -> str:
    """One line of the red card: the WHOLE line (key, reason, day, version)."""
    code, key, reason, day, version = item
    return f"· {code}\n  ключ: {key}\n  причина: {reason}\n  дата: {day} · версия: {version}"


def _batch(a: list, zone: str, *, qs: dict, pub: bytes, fp: str, secret_path: Path, db: Path, pending_dir: Path) -> str:
    block, items, m16, problem = open_batch(qs, pending_dir, zone)
    cmd = f"/consent {zone}"
    if problem == "blocks":
        return "Открыты строки разных блоков: пакетная подпись только для одного блока. Ничего не подписано."
    if problem == "none":
        other = "red" if zone == "all" else "all"
        rest = open_batch(qs, pending_dir, other)[1]
        tail = f" Открыто в другом пакете ({ZONES[other]}): {len(rest)} — /consent {other}." if rest else ""
        return f"Открытых строк ({ZONES[zone]}) нет: подписывать нечего.{tail}"
    if len(a) == 1:
        body = "\n".join((card_full if zone == "red" else card_line)(x) for x in items)
        red_note = ""
        if zone == "all":
            n_red = len(open_batch(qs, pending_dir, "red")[1])
            if n_red:
                red_note = f"\nКрасная зона ({n_red}) в этот пакет не входит: отдельно /consent red."
        return (f"Блок {block}, пакет «{ZONES[zone]}»: {len(items)} строк, код пакета {m16}.\n{body}{red_note}\n"
                f"Подписать этот пакет одним ответом: {cmd} {m16} 1 (или 0 -- отказ по всем его строкам).")
    if len(a) != 3 or a[2] not in ("0", "1"):
        return f"Формат: {cmd} <код пакета> 1|0"
    if a[1] != m16:
        return f"Код пакета не совпадает с открытыми строками (сейчас {m16}): состав изменился. Ничего не подписано."
    if a[2] == "1" and not key_confirmed(db, pub):
        return f"Сначала подтвердите отпечаток ключа: /consent key (ключ {fp} не подтверждён). Ничего не подписано."
    try:
        res = answer_live_batch(secret=load_secret(secret_path), db=db, pending_dir=pending_dir, block=block,
                                answer=int(a[2]), items=items)
    except Exception as e:  # noqa: BLE001 -- the seals are written in one write at the end: none of this set exists
        return f"Пакет {m16}: сбой ({type(e).__name__}); печатей этого пакета нет, ответ можно повторить."
    verb = "подписан целиком" if a[2] == "1" else "отклонён целиком (записаны отказы; строки остаются открытыми)"
    return f"Пакет {m16} блока {block} ({ZONES[zone]}): {verb}, строк {len(res)}."


def telegram_command(args: list, *, is_host: bool, channel: str, secret_path: Path, db: Path, pending_dir: Path,
                     questions_dir: Path) -> str:
    """Host-only `/consent` (Telegram only). Forms:
      /consent                      -> list of open codes
      /consent key                  -> the key fingerprint to confirm
      /consent key <fp16> 1         -> confirm the fingerprint (journal entry, live)
      /consent <code>               -> the exact line that would be sealed
      /consent <code> 1|0           -> live answer: journal entry; for 1 a seal (only with a confirmed key)
      /consent all                  -> B38/B39: card of the ordinary lines (kind, path, reason, version prefix, code)
      /consent all <manifest16> 1|0 -> one answer for every open ordinary line of the block (fail-closed on any change)
      /consent red                  -> B39: card of the red-zone lines, every line in full
      /consent red <manifest16> 1|0 -> one answer for every open red-zone line of the block
    The reply is the Operator's text (Russian); machine codes stay ASCII."""
    if not is_host:
        return "Команда согласий доступна только хозяину."
    if channel != "telegram":
        return "Согласия принимаются только в Telegram (окно ПК не подписывает)."
    pub = _pub_of(secret_path)
    if pub is None:
        return "Ключ согласий не найден (CONSENT_KEY_MISSING): сначала первый проход run блока."
    fp = fingerprint(pub)
    qs = read_questions(questions_dir)
    a = [str(x).strip() for x in (args or []) if str(x).strip()]
    if not a:
        codes = ", ".join(sorted(qs)) or "нет"
        return f"Открытые вопросы: {codes}. Ключ {fp} {'подтверждён' if key_confirmed(db, pub) else 'НЕ подтверждён'}."
    if a[0] == "key":
        if len(a) == 1:
            return (f"Отпечаток ключа согласий: {fp}. Сверьте его с выводом первого прохода run и ответьте "
                    f"/consent key {fp} 1 (или 0).")
        if len(a) != 3 or a[2] not in ("0", "1"):
            return "Формат: /consent key <отпечаток> 1|0"
        if a[1] != fp:
            return f"Отпечаток не совпадает с ключом ({fp}). Ничего не записано."
        now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None)
        blocks = sorted({q[0] for q in qs.values()}) or ["B34"]
        cs.add({"ts": now.isoformat(), "source": "telegram", "question_id": "consent_pub:" + fp, "answer": int(a[2]),
                "question_sha16": sg.sha16(pub.hex().encode("ascii")), "question_code": KEY_FP_CODE,
                "task": blocks[-1], "origin": "live"}, db, now=now)
        return f"Ключ {fp}: {'подтверждён' if a[2] == '1' else 'отклонён'} (запись журнала)."
    if a[0] in ZONES:
        return _batch(a, a[0], qs=qs, pub=pub, fp=fp, secret_path=secret_path, db=db, pending_dir=pending_dir)
    code = a[0]
    if code not in qs:
        return f"Вопроса с кодом {code} нет."
    block, key, reason, day, version = qs[code]
    line = sg.core_line(key, (reason, day, code, ""))
    if len(a) == 1:
        return (f"Блок {block}, строка согласия:\n{line}\nверсия файла {version}\n"
                f"Ответ: /consent {code} 1 (да) или /consent {code} 0 (нет).")
    if len(a) != 2 or a[1] not in ("0", "1"):
        return f"Формат: /consent {code} 1|0"
    if a[1] == "1" and not key_confirmed(db, pub):
        return f"Сначала подтвердите отпечаток ключа: /consent key (ключ {fp} не подтверждён). Ничего не подписано."
    r = answer_live(secret=load_secret(secret_path), db=db, pending_dir=pending_dir, key=key, reason=reason, day=day,
                    code=code, block=block, answer=int(a[1]), version=version)
    return (f"{code}: {'да, печать записана' if r['signed'] else 'нет (записан отказ)'}; entry {r['entry_sha16']}.")
