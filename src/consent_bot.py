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


def telegram_command(args: list, *, is_host: bool, channel: str, secret_path: Path, db: Path, pending_dir: Path,
                     questions_dir: Path) -> str:
    """Host-only `/consent` (Telegram only). Forms:
      /consent                      -> list of open codes
      /consent key                  -> the key fingerprint to confirm
      /consent key <fp16> 1         -> confirm the fingerprint (journal entry, live)
      /consent <code>               -> the exact line that would be sealed
      /consent <code> 1|0           -> live answer: journal entry; for 1 a seal (only with a confirmed key)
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
