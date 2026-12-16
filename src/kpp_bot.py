"""kpp_bot.py -- B35: the Telegram courier of the checkpoint (src/kpp.py). The bot sends the card, passes the press and
the word to the KPP and sends the receipt; it launches nothing and decides nothing itself (task_b35 §1).

§4 (B33r R1) lives in src/bot.py since part 3 (install_stale_filter, group -3; run_polling(drop_pending_updates=True));
B35-UNSUP is group -2 of src/bot.py (media never reaches this module).

Handlers: text_gate (group -2, plain text only: 1) the PROMOTE word -- while a PROMOTE waits for the word, or when the
text IS the word, the message is deleted and stops here: it never reaches the model, the memory or a log; 2) the text
console of addendum1 sec 2 -- "/kpp <ACTION> <block>" / "KPP <ACTION> <block>" parsed by an allowlist, the bot shows
the CANONICAL command on a card with the buttons; anything else goes on as usual), on_press (group 0, pattern
^k[pr]: -- before the generic callback handler), scan_job (job queue: request files -> cards / MIND_ASK notices;
cards past their 60 min = HALT, closed in Telegram).
User-facing texts are Russian like the rest of the bot; log lines carry codes only (never a text, a word or a path)."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ApplicationHandlerStop, CallbackQueryHandler, ContextTypes, MessageHandler, filters

import host_only
import kpp

logger = logging.getLogger("oko.kpp")

SCAN_INTERVAL_S = 15.0
WORD_PROMPT = "PROMOTE: пришли секретное слово одним сообщением (5 минут). Сообщение со словом бот сразу удалит."
WORD_WRONG = "Слово не подошло. После 3 ошибок подряд -- молчание до сброса на ПК."
WORD_OUT_OF_TURN = "Слово пришло без кнопки PROMOTE: не принято, сообщение удалено."
CLOSED_TEXT = "internal"
CONSOLE_HELP = "КПП: команда не из списка. Список: KPP SELFRUN|RUN|STAGE|PROMOTE <блок>, например KPP SELFRUN b35."
HALT_LABEL = "истёк срок · HALT"


def _utc(t: Optional[dt.datetime]) -> Optional[dt.datetime]:
    if t is None:
        return None
    return t.replace(tzinfo=dt.timezone.utc) if t.tzinfo is None else t.astimezone(dt.timezone.utc)


# ------------------------------------------------------------------------------------------- helpers
def _kpp(app) -> Optional[kpp.Kpp]:
    return app.bot_data.get("kpp")


def _owner(app) -> Optional[int]:
    return host_only.host_id(app.bot_data.get("kpp_cfg"))


async def _send(bot, chat_id, text, **kw):
    try:
        return await bot.send_message(chat_id=chat_id, text=text, **kw)
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] send failed: %s", type(e).__name__)
        return None


async def _refuse_card(bot, m, chat_id) -> bool:
    """B43 «Тишина» (A): a card the KPP did not register is refused visibly. The card text is replaced by the refusal;
    if that edit fails, a separate refusal message goes to the same chat and the failure is logged (never silence).
    -> True when the owner was told by one of the two ways."""
    try:
        await m.edit_text("отказ: internal")
        return True
    except Exception as e:  # noqa: BLE001
        logger.error("[KPP] card refusal edit failed: %s -> separate message", type(e).__name__)
    return await _send(bot, chat_id, "отказ: internal (карточка не зарегистрирована, кнопки недействительны)") is not None


async def _receipt(app, bot, owner, *, block, action, result, code, pkg, duration_s=0, event="result", ref16="-"):
    """Assemble the whitelist receipt; an assembly failure sends the fixed 'internal' receipt (never the cause)."""
    if owner is None:
        return None
    now = dt.datetime.now(dt.timezone.utc)
    try:
        text = kpp.build_receipt(block=block, action=action, result=result, code=code, pkg_sha16=pkg,
                                 duration_s=duration_s, time_utc=now)
    except kpp.ReceiptError as e:
        logger.warning("[KPP] receipt refused field=%s", e.args[0] if e.args else "-")
        text = kpp.build_receipt(block="-", action="-", result="RED", code="internal", pkg_sha16="-", duration_s=0,
                                 time_utc=now)
        code, result = "internal", "RED"
    msg = await _send(bot, owner, text)
    _journal(app, event, code, block=block, action=action, pkg=pkg, ref16=ref16,
             tg_time=getattr(msg, "date", None), answer=1 if result == "GREEN" else 0, rid=getattr(text, "rid", ""))
    return msg


def _reason(d) -> str:
    return str((getattr(d, "extra", None) or {}).get("reason", "")) if d is not None else ""


def _journal(app, event, code, **kw) -> bool:
    k = _kpp(app)
    if k is None:
        return False
    try:
        k.journal(event, code if code in kpp.CODES else "internal", **kw)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] journal failed event=%s: %s", event, type(e).__name__)
        return False


async def _close_card(query, label: str) -> Optional[dt.datetime]:
    """Buttons removed (editMessageReplyMarkup); the Telegram server time of that edit goes into the new text."""
    tg = None
    try:
        m = await query.edit_message_reply_markup(reply_markup=None)
        tg = _utc(getattr(m, "edit_date", None))
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] markup not removed: %s", type(e).__name__)
    try:
        await query.edit_message_text(f"{label} · {kpp.fmt_time(tg) if tg else 'время Telegram неизвестно'}")
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] card text not changed: %s", type(e).__name__)
    return tg


async def _run(app, bot, owner, k: kpp.Kpp, d: kpp.Decision, tg) -> None:
    if not _journal(app, "launch", "ok", block=d.block, action=d.action, pkg=d.pkg_sha16, ref16=d.ref16, tg_time=tg,
                    answer=1):
        k.release(d)
        await _receipt(app, bot, owner, block=d.block, action=d.action, result="REFUSED", code="internal",
                       pkg=d.pkg_sha16, event="refuse", ref16=d.ref16)
        return
    jobs, pusher = app.bot_data.get("beacon_jobs"), app.bot_data.get("beacon_push")
    with (jobs.job(d.action.lower()) if jobs is not None else contextlib.nullcontext()):   # B35-LED: dec in finally
        if pusher is not None:     # push "started"; finished / failed = the receipt below (code + receipt id)
            try:
                await pusher.push(d.action.lower(), "started", "started", block=kpp.task_of(d.block), action=d.action)
            except Exception as e:  # noqa: BLE001 -- UX only, never blocks the launch
                logger.warning("[KPP] beacon push failed: %s", type(e).__name__)
        r = await asyncio.to_thread(k.launch, d)
    logger.info("[KPP] result block=%s action=%s result=%s code=%s", d.block, d.action, r["result"], r["code"])
    await _receipt(app, bot, owner, block=d.block, action=d.action, result=r["result"], code=r["code"],
                   pkg=d.pkg_sha16, duration_s=r["duration_s"], ref16=d.ref16)


# ------------------------------------------------------------------------------------------- the press
async def on_press(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    if q is None or q.from_user is None:
        return
    app, bot = context.application, context.bot
    owner = _owner(app)
    k = _kpp(app)
    chat = getattr(q.message, "chat", None)
    if type(owner) is int and q.from_user.id == owner and getattr(chat, "type", "") == "private" \
            and getattr(chat, "id", None) == owner:            # B35 fix2 D-06: answer only the owner's own chat
        try:
            await q.answer()
        except Exception as e:  # noqa: BLE001 -- UI spinner only; the press itself is decided below
            logger.info("[KPP] callback answer failed: %s", type(e).__name__)
    if k is None:
        logger.warning("[KPP] press refused: kpp closed")
        await _receipt(app, bot, owner, block="-", action="-", result="REFUSED", code="internal", pkg="-",
                       event="refuse")
        return
    try:
        d = await asyncio.to_thread(k.press, q.data or "", user_id=q.from_user.id, chat_id=getattr(chat, "id", None),
                                    chat_type=getattr(chat, "type", ""), owner_id=owner)
    except Exception as e:  # noqa: BLE001 -- kpp.db gone / broken -> refusal, never a launch
        logger.warning("[KPP] press failed: %s", type(e).__name__)
        d = kpp.Decision(False, "internal")
    logger.info("[KPP] press code=%s block=%s action=%s", d.code, d.block, d.action)
    if d.code == "word_locked":
        _journal(app, "refuse", "precondition", block=d.block, action=d.action, pkg=d.pkg_sha16, ref16=d.ref16,
                 tg_time=None, answer=0)
        return                                                    # silence until the reset on the PC
    if d.code == "rejected":
        tg = await _close_card(q, "отклонено · HALT")
        _journal(app, "reject", "ok", block=d.block, action=d.action, pkg=d.pkg_sha16, ref16=d.ref16, tg_time=tg,
                 answer=0)
        return
    if d.code == "word_needed":
        tg = await _close_card(q, "принято, ждёт слово")
        _journal(app, "press", "ok", block=d.block, action=d.action, pkg=d.pkg_sha16, ref16=d.ref16, tg_time=tg,
                 answer=1)
        await _send(bot, owner, WORD_PROMPT)
        return
    if not d.go:
        if d.code in ("pkg_changed", "precondition", "uac_needed", "nonce_used", "nonce_expired") and \
                getattr(chat, "id", None) == owner:
            await _close_card(q, "отказ")
        _journal(app, "refuse_reason", d.code if d.code in kpp.CODES else "internal", block=d.block,
                 action=d.action, pkg=d.pkg_sha16, ref16=d.ref16, tg_time=None, answer=0, reason=_reason(d)) \
            if _reason(d) else None
        await _receipt(app, bot, owner, block=d.block, action=d.action, result="REFUSED",
                       code=d.code if d.code in kpp.CODES else "internal", pkg=d.pkg_sha16, event="refuse",
                       ref16=d.ref16)
        return
    tg = await _close_card(q, "принято")
    if not _journal(app, "press", "ok", block=d.block, action=d.action, pkg=d.pkg_sha16, ref16=d.ref16, tg_time=tg,
                    answer=1):
        k.release(d)
        await _receipt(app, bot, owner, block=d.block, action=d.action, result="REFUSED", code="internal",
                       pkg=d.pkg_sha16, event="refuse", ref16=d.ref16)
        return
    await _run(app, bot, owner, k, d, tg)


# ------------------------------------------------------------------------------------------- the word (PROMOTE)
async def console_card(app, bot, msg, k, owner) -> bool:
    """Text console (addendum1 sec 2). -> True when the text was a console command (handled here)."""
    try:
        r = await asyncio.to_thread(k.console, msg.text, user_id=msg.from_user.id, chat_id=msg.chat.id,
                                    chat_type=msg.chat.type, owner_id=owner)
    except Exception as e:  # noqa: BLE001 -- kpp.db gone -> closed
        logger.warning("[KPP] console failed: %s", type(e).__name__)
        r = kpp.Decision(False, "internal")
    if r is None:
        return False
    if isinstance(r, kpp.Card):
        m = await _send(bot, r.chat_id, r.text, reply_markup=keyboard(r.nonce))
        if m is None:
            k.kill(r.nonce)
        elif not k.card_sent(r, _utc(getattr(m, "date", None)), getattr(m, "message_id", None)):
            await _refuse_card(bot, m, r.chat_id)
        logger.info("[KPP] console card action=%s block=%s", r.action, r.block)
        return True
    logger.info("[KPP] console refused code=%s reason=%s", r.code, _reason(r) or "-")
    if r.code == "wrong_user":
        return True                                               # stranger / group: silence, stops here
    _journal(app, "console", r.code if r.code in kpp.CODES else "internal", block=r.block, action=r.action,
             pkg=r.pkg_sha16, ref16="-", tg_time=_utc(getattr(msg, "date", None)), answer=0, reason=_reason(r))
    if _reason(r) == "console_not_allowlisted":
        await _send(bot, owner, CONSOLE_HELP)
        return True
    await _receipt(app, bot, owner, block=r.block, action=r.action, result="REFUSED",
                   code=r.code if r.code in kpp.CODES else "internal", pkg=r.pkg_sha16, event="refuse")
    return True


async def text_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """group -2, plain text: the PROMOTE word first, then the text console; anything else goes on as usual.
    fix3 D-18 (M7): when this gate STOPS the update (ApplicationHandlerStop), group -1 (_touch_activity) never runs,
    so the owner's own console command / word in the owner's private chat is marked as activity here, exactly once.
    A stranger / another chat: 0 calls. Not stopped (any other text): nothing here, group -1 marks it as usual."""
    try:
        await _text_gate(update, context)
    except ApplicationHandlerStop:
        msg = update.message
        app = context.application
        owner = _owner(app)
        chat = getattr(msg, "chat", None)
        if type(owner) is int and msg is not None and getattr(msg.from_user, "id", None) == owner \
                and getattr(chat, "type", "") == "private" and getattr(chat, "id", None) == owner:
            fn = app.bot_data.get("kpp_activity")
            if fn is not None:
                try:
                    await fn(update, context)
                except Exception as e:  # noqa: BLE001 -- UX only, never changes the KPP decision
                    logger.warning("[KPP] activity mark failed: %s", type(e).__name__)
        raise


async def _text_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or msg.from_user is None or msg.text is None:
        return
    app, bot = context.application, context.bot
    if kpp.parse_console(msg.text) is not None:
        k, owner = _open(app), _owner(app)
        if owner is None or msg.from_user.id != owner or getattr(msg.chat, "type", "") != "private":
            raise ApplicationHandlerStop                          # a console command of a stranger: silence
        if k is None:
            await _receipt(app, bot, owner, block="-", action="-", result="REFUSED", code="internal", pkg="-",
                           event="refuse")
            raise ApplicationHandlerStop
        if await console_card(app, bot, msg, k, owner):
            raise ApplicationHandlerStop
        return
    await word_gate(update, context)


async def word_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or msg.from_user is None or msg.text is None or msg.text.startswith("/"):
        return                                                    # commands are never a word (set_word forbids '/')
    app, bot = context.application, context.bot
    k, owner = _kpp(app), _owner(app)
    if k is None or owner is None or msg.from_user.id != owner:
        return
    try:
        kind, d = await asyncio.to_thread(k.word_attempt, msg.text, user_id=msg.from_user.id, chat_id=msg.chat.id,
                                          chat_type=msg.chat.type, owner_id=owner)
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] word check failed: %s", type(e).__name__)
        return
    if kind == "pass":
        return
    try:
        await msg.delete()
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] word message not deleted: %s", type(e).__name__)
    logger.info("[KPP] word kind=%s", kind)
    blk = d.block if d else "-"
    act = d.action if d else "-"
    pkg = d.pkg_sha16 if d else "-"
    ref = d.ref16 if d else "-"
    if kind == "silent":
        _journal(app, "word", "precondition", block=blk, action=act, pkg=pkg, ref16=ref, tg_time=_utc(msg.date), answer=0)
    elif kind == "out_of_turn":
        _journal(app, "word", "precondition", block=blk, action=act, pkg=pkg, ref16=ref, tg_time=_utc(msg.date), answer=0)
        await _send(bot, owner, WORD_OUT_OF_TURN)
    elif kind == "wrong":
        _journal(app, "word", "precondition", block=blk, action=act, pkg=pkg, ref16=ref, tg_time=_utc(msg.date), answer=0)
        await _send(bot, owner, WORD_WRONG)
    elif kind == "locked_now":
        _journal(app, "word", "precondition", block=blk, action=act, pkg=pkg, ref16=ref, tg_time=_utc(msg.date), answer=0)
        await _send(bot, owner, kpp.mind_ask_text("word_reset_pc", blk))
    elif kind == "refused":
        await _receipt(app, bot, owner, block=blk, action=act, result="REFUSED",
                       code=d.code if d.code in kpp.CODES else "internal", pkg=pkg, event="refuse", ref16=ref)
    elif kind == "go":
        _journal(app, "word", "ok", block=blk, action=act, pkg=pkg, ref16=ref, tg_time=_utc(msg.date), answer=1)
        await _run(app, bot, owner, k, d, _utc(msg.date))
    raise ApplicationHandlerStop


# ------------------------------------------------------------------------------------------- cards
def _open(app) -> Optional[kpp.Kpp]:
    k = _kpp(app)
    if k is not None:
        return k
    try:
        k = app.bot_data["kpp_factory"]()
    except kpp.KppUnavailable as e:
        if app.bot_data.get("kpp_closed_reason") != str(e):
            logger.warning("[KPP] closed (fail-closed): %s", e)
            app.bot_data["kpp_closed_reason"] = str(e)
        return None
    app.bot_data["kpp"] = k
    logger.info("[KPP] open")
    return k


def keyboard(nonce: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Запустить", callback_data="kp:" + nonce),
                                  InlineKeyboardButton("Отклонить", callback_data="kr:" + nonce)]])


async def scan_once(app, bot) -> int:
    k = _open(app)
    owner = _owner(app)
    if k is None or owner is None:
        return 0
    try:
        items = await asyncio.to_thread(k.scan, owner)
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] scan failed: %s", type(e).__name__)
        return 0
    n = 0
    for it in items:
        if isinstance(it, kpp.Notice):
            await _send(bot, owner, it.text)
            continue
        m = await _send(bot, it.chat_id, it.text, reply_markup=keyboard(it.nonce))
        if m is None:
            k.kill(it.nonce)
            continue
        if not k.card_sent(it, _utc(getattr(m, "date", None)), getattr(m, "message_id", None)):
            await _refuse_card(bot, m, it.chat_id)
            continue
        n += 1
    return n


async def halt_expired(app, bot) -> int:
    """Silence until the TTL = HALT: the card loses its buttons and says so; nothing is launched."""
    k = _kpp(app)
    if k is None:
        return 0
    try:
        due = await asyncio.to_thread(k.expire_due)
    except Exception as e:  # noqa: BLE001
        logger.warning("[KPP] expire failed: %s", type(e).__name__)
        return 0
    for chat, mid, block, action in due:
        logger.info("[KPP] halt ttl block=%s action=%s", block, action)
        if type(mid) is int:
            try:
                await bot.edit_message_text(chat_id=chat, message_id=mid, text=f"КПП · {kpp.canonical(action, block)}"
                                            f" · {HALT_LABEL}", reply_markup=None)
            except Exception as e:  # noqa: BLE001
                logger.warning("[KPP] halt card not edited: %s", type(e).__name__)
    return len(due)


async def scan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    await scan_once(context.application, context.bot)
    await halt_expired(context.application, context.bot)


def install(app, cfg, factory=None, activity=None) -> None:
    """Called once by src/bot.py main() right after install_unsup_guard (before every handler of group 0).
    `activity` (fix3 D-18): the bot's _touch_activity, called by text_gate for the owner's stopped updates."""
    app.bot_data["kpp_cfg"] = cfg
    if activity is not None:
        app.bot_data["kpp_activity"] = activity
    app.bot_data["kpp_factory"] = factory or (lambda: kpp.Kpp())
    app.add_handler(MessageHandler(filters.TEXT & filters.ChatType.PRIVATE, text_gate), group=-2)
    app.add_handler(CallbackQueryHandler(on_press, pattern=r"^k[pr]:"))
    if getattr(app, "job_queue", None) is not None:
        app.job_queue.run_repeating(scan_job, interval=SCAN_INTERVAL_S, first=10.0, name="kpp_scan")
