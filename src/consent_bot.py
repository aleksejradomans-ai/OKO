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
from consent_handler import KEY_FP_CODE, answer_live, fingerprint, key_confirmed, load_secret, read_questions


def _pub_of(secret_path: Path) -> Optional[bytes]:
    try:
        sec = load_secret(secret_path)
    except OSError:
        return None
    return sg.public_key(sec) if sec else None


# B38 (PLAN priority 1, Operator 12.12): ONE answer signs the whole block. `/consent all` shows a card -- block, number
# of lines, the short list and the manifest code; `/consent all <manifest16> 1` signs exactly that set. The manifest is
# the sha16 of every open (not yet sealed) question line of ONE block: code, key, reason, day, version. Any change of a
# single line, an added or removed line, a second block, a manifest of an earlier set -> nothing is signed (fail-closed).
# Each line still gets its own live journal entry and its own Ed25519 seal (src/consent_handler.answer_live), so CI and
# the guard check exactly what they checked before; a repeated answer finds no open lines (sealed ones are skipped).
BATCH_TAG = "oko-consent-batch-v1"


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


def open_batch(qs: dict, pending_dir: Path) -> tuple:
    """-> (block | None, [(code, key, reason, day, version)] sorted by code, manifest16 | None, problem).
    problem: '' | 'none' (nothing open) | 'blocks' (open lines of more than one block)."""
    rows = {}
    for code, (block, key, reason, day, version) in qs.items():
        if (key, version) not in sealed_keys(pending_dir, block):
            rows.setdefault(block, []).append((code, key, reason, day, version))
    if not rows:
        return None, [], None, "none"
    if len(rows) != 1:
        return None, [], None, "blocks"
    block, items = next(iter(rows.items()))
    items.sort()
    text = BATCH_TAG + "|" + block + "\n" + "\n".join("|".join(x) for x in items)
    return block, items, sg.sha16(text.encode("utf-8")), ""


def _batch(a: list, *, qs: dict, pub: bytes, fp: str, secret_path: Path, db: Path, pending_dir: Path) -> str:
    block, items, m16, problem = open_batch(qs, pending_dir)
    if problem == "none":
        return "Открытых строк согласия нет: подписывать нечего."
    if problem == "blocks":
        return "Открыты строки разных блоков: пакетная подпись только для одного блока. Ничего не подписано."
    if len(a) == 1:
        short = "\n".join(f"· {c}: {k.split(':', 1)[-1].split('::')[0]}" for c, k, _r, _d, _v in items)
        return (f"Блок {block}: {len(items)} строк согласия, пакет {m16}.\n{short}\n"
                f"Подписать весь пакет одним ответом: /consent all {m16} 1 (или 0 -- отказ по всем строкам).")
    if len(a) != 3 or a[2] not in ("0", "1"):
        return "Формат: /consent all <код пакета> 1|0"
    if a[1] != m16:
        return f"Код пакета не совпадает с открытыми строками (сейчас {m16}): состав изменился. Ничего не подписано."
    if a[2] == "1" and not key_confirmed(db, pub):
        return f"Сначала подтвердите отпечаток ключа: /consent key (ключ {fp} не подтверждён). Ничего не подписано."
    secret = load_secret(secret_path)
    done = []
    for code, key, reason, day, version in items:
        try:
            answer_live(secret=secret, db=db, pending_dir=pending_dir, key=key, reason=reason, day=day, code=code,
                        block=block, answer=int(a[2]), version=version)
        except Exception as e:  # noqa: BLE001 -- stop at the first failure and say exactly how far it went
            return (f"Пакет {m16}: сбой на строке {code} ({type(e).__name__}); подписано {len(done)} из {len(items)}: "
                    f"{', '.join(done) or 'ничего'}. Остальное не подписано.")
        done.append(code)
    verb = "подписан целиком" if a[2] == "1" else "отклонён целиком (записаны отказы)"
    return f"Пакет {m16} блока {block}: {verb}, строк {len(done)}."


def telegram_command(args: list, *, is_host: bool, channel: str, secret_path: Path, db: Path, pending_dir: Path,
                     questions_dir: Path) -> str:
    """Host-only `/consent` (Telegram only). Forms:
      /consent                      -> list of open codes
      /consent key                  -> the key fingerprint to confirm
      /consent key <fp16> 1         -> confirm the fingerprint (journal entry, live)
      /consent <code>               -> the exact line that would be sealed
      /consent <code> 1|0           -> live answer: journal entry; for 1 a seal (only with a confirmed key)
      /consent all                  -> B38: card of the whole block (number of lines, list, manifest code)
      /consent all <manifest16> 1|0 -> B38: one answer for every open line of the block (fail-closed on any change)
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
    if a[0] == "all":
        return _batch(a, qs=qs, pub=pub, fp=fp, secret_path=secret_path, db=db, pending_dir=pending_dir)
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
