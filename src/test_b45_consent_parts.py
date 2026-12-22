"""B45 (Operator Q5=[1] 21.12.2026): the /consent card of a big block is sent in parts that Telegram accepts.

Class: a reply composed by tool code (the /consent card lists every open line of a block) was sent in ONE
reply_text; above 4096 characters Telegram refuses the message -> the card with the package code never arrives and
the block cannot be signed (EXEC 21.12: the ISO block would open 185 ordinary lines, card ~24 800 characters).
Invariant (src/bot.py split_reply / reply_in_parts): every part <= MAX_MSG_LEN (< 4096), split on line breaks,
labelled «(часть i/n)»; the bodies joined back give the whole text: nothing cut, nothing reordered.

Liars:
  p1  the real card of src/consent_bot.py for 185 / 400 lines: every part fits, the package code is in part 1, the
      signing command in the last part, joined bodies == the card
  p2  shapes of the class: empty, exactly the limit, limit + 1, one line longer than a part, many short lines,
      text ending with a newline
  p3  /consent handler wiring: a fake message receives only parts <= the limit; with the 2872a74 behaviour (one
      reply_text) the same card is longer than 4096 -> the liar proves it can turn red
Standard library + pytest only; no network.
"""
from __future__ import annotations

import asyncio
import re

import pytest

import bot
import consent_bot as cb

TG_LIMIT = 4096
LABEL = re.compile(r"^\(часть (\d+)/(\d+)\)\n")


def _bodies(parts: list) -> str:
    if len(parts) == 1 and not LABEL.match(parts[0]):
        return parts[0]
    out = []
    for i, p in enumerate(parts, 1):
        m = LABEL.match(p)
        assert m and int(m.group(1)) == i and int(m.group(2)) == len(parts), p[:40]
        out.append(p[m.end():])
    return "".join(out)


def _card(n: int) -> str:
    items = [(f"b45b_tb_{i:03d}", f"map_test_body_changed:src/test_mod_{i % 37}.py::test_case_number_{i}@{'a' * 32}",
              "B45b ISO: the conftest chain changed (environment whitelist); body of the test unchanged",
              "2026-12-21", f"{i:032x}") for i in range(n)]
    body = "\n".join(cb.card_line(x) for x in items)
    return (f"Блок B45b, пакет «обычные»: {n} строк, код пакета 0123456789abcdef.\n{body}\n"
            f"Подписать этот пакет одним ответом: /consent all 0123456789abcdef 1 (или 0 -- отказ по всем его строкам).")


@pytest.mark.parametrize("n", [185, 400])
def test_b45_p1_real_card_fits_in_parts_and_keeps_every_line(n):
    card = _card(n)
    assert len(card) > TG_LIMIT                                    # the case of the class
    parts = bot.split_reply(card)
    assert len(parts) > 1 and all(len(p) <= bot.MAX_MSG_LEN < TG_LIMIT for p in parts)
    assert _bodies(parts) == card
    assert "код пакета 0123456789abcdef" in parts[0] and "/consent all 0123456789abcdef 1" in parts[-1]


# Short explicit ids: the data itself must never become the test name (selfrun B45 #1 21.12, Windows: a 3000-line
# Cyrillic parameter as the node id -> 2 ERRORs at the pre-check).
SHAPES = {"empty": "", "exactly_limit": "x" * bot.MAX_MSG_LEN, "limit_plus_1": "x" * (bot.MAX_MSG_LEN + 1),
          "one_line_longer_than_a_part": "a\n" + "y" * 9000 + "\nb",
          "many_short_cyrillic_lines": "\n".join(f"строка {i}" for i in range(3000)),
          "ends_with_newline": "\n".join("z" * 50 for _ in range(200)) + "\n"}


@pytest.mark.parametrize("text", list(SHAPES.values()), ids=list(SHAPES))
def test_b45_p2_every_shape_of_the_class(text):
    parts = bot.split_reply(text)
    assert all(len(p) <= bot.MAX_MSG_LEN for p in parts)
    assert _bodies(parts) == text
    if len(text) <= bot.MAX_MSG_LEN:
        assert parts == [text]


class _Msg:
    def __init__(self):
        self.sent = []

    async def reply_text(self, text, **kw):
        if len(text) > TG_LIMIT:                                     # what Telegram does
            raise ValueError("Message is too long")
        self.sent.append(text)


def test_b45_p3_handler_sends_only_parts_telegram_accepts():
    card = _card(185)
    msg = _Msg()
    n = asyncio.run(bot.reply_in_parts(msg, card))
    assert n == len(msg.sent) > 1 and _bodies(msg.sent) == card


def test_b45_p3_mutant_one_reply_text_is_refused():
    msg = _Msg()
    with pytest.raises(ValueError):
        asyncio.run(msg.reply_text(_card(185)))                      # 2872a74: the whole card in one message
    assert msg.sent == []


def test_b45_p3_consent_handler_uses_the_parts():
    import inspect
    src = inspect.getsource(bot)
    i = src.index('answer = "Сбой команды согласий, ничего не подписано (подробности в журнале)."')
    assert "await reply_in_parts(update.message, answer)" in src[i:i + 300]
