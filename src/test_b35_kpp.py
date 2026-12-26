"""B35 part 5 (task_b35_FINAL sec 2 step 5): liar tests of the KPP (src/kpp.py), its courier (src/kpp_bot.py), the
text console (addendum1 sec 2) and the src/bot.py wiring. Carried over from the cloud draft of 27.11 (src/test_b35.py,
68 tests) where still valid; the draft's own stale filter moved to src/bot.py in part 3 (test_b35_r1.py), so the sec 4
test below runs bot.install_stale_filter + kpp_bot.install.

One red-on-attack case per attack of §7 and of the §8 tail (each test name carries the attack number A01..A18), the §4
precondition (3 presses + 1 command queued before the start -> 0 launches, 0 replies), the §5 receipt liars, and
controls that stay green (a clean SELFRUN / RUN / PROMOTE goes through). No network, no PC, no real scripts: the
launcher is a recorder, kpp.db / consent.db / the word file live in tmp_path."""
from __future__ import annotations

import ast
import re
import asyncio
import datetime as dt
import hashlib
import json
import logging
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import bot
import consent as cs
import kpp
import kpp_bot


@pytest.fixture(autouse=True)
def _b36_talk_judge_passthrough(monkeypatch):
    """B36 fix1 (E1-DEFAULT): судья ТОЛК обязателен (нет судьи -> ответ не выдаётся); здесь судья не предмет проверки --
    пропускающий судья (судья ТОЛК проверяется в src/test_b36_honesty.py)."""
    import sandbox_talk as _st_b36

    async def _pass(user_text, body):
        return body, True
    monkeypatch.setattr(_st_b36, "DEFAULT_JUDGE", _pass)

SRC = Path(__file__).resolve().parent
OWNER = 111
STRANGER = 222
WORD = "Kalnciems-vecais-tilts"
UTC = dt.timezone.utc


def sha16(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


# ============================================================================================ fixtures
class Launcher:
    def __init__(self):
        self.calls = []
        self.rc, self.out = 0, "step\nSIGNAL: 1 - GREEN; ok\n"
        self.gate = None

    def __call__(self, script, cwd, log_path, timeout_s):
        self.calls.append(Path(script))
        if self.gate is not None:
            self.gate.wait(5)
        Path(log_path).write_text(self.out, encoding="utf-8")
        return self.rc, self.out


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def make_block(root: Path, block: str, *, uac_in=None, x="X = 1\n") -> None:
    d = root / block
    (d / "files" / "src").mkdir(parents=True, exist_ok=True)
    (d / "gen").mkdir(exist_ok=True)
    names = []
    for act, n in kpp.SCRIPT_NAMES.items():
        cmd = n.format(b=block)
        ps1 = cmd[:-4] + ".ps1"
        (d / cmd).write_text(f'@echo off\r\npowershell -NoProfile -File "%~dp0{ps1}"\r\n', encoding="ascii")
        body = "# no elevation here; function Invoke-Elevated is defined in common\nWrite-Output 'SIGNAL: 1'\n"
        if uac_in == act:
            body += "Start-Process powershell.exe -Verb RunAs -ArgumentList x\n"
        (d / ps1).write_text(body, encoding="ascii")
        names += [cmd, ps1]
    (d / "files" / "src" / "x.py").write_text(x, encoding="ascii")
    (d / "gen" / "tool.py").write_text("T = 1\n", encoding="ascii")
    lines = [f"{kpp.sha16_file(d / n)} {(d / n).stat().st_size:>7} {n}" for n in sorted(names)]
    (d / f"SCRIPTS_{kpp.task_of(block)}.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    fl = ["# repo path | sha16 | base", f"src/x.py | {kpp.sha16_file(d / 'files/src/x.py')} | absent",
          f"#BLOCK gen/tool.py | {kpp.sha16_file(d / 'gen/tool.py')}"]
    (d / f"FILES_{kpp.task_of(block)}.txt").write_text("\n".join(fl) + "\n", encoding="ascii")


def write_request(root: Path, block: str, action: str, body=None, name=None) -> Path:
    p = root / block / (name or kpp.request_name(block, action))
    p.write_text(json.dumps(body if body is not None else {"block": block, "action": action}), encoding="utf-8")
    return p


# fix6 D-28: the Operator zone of a receipt comes from OKO_TZ, else OKO_TZ_HOME / OKO_TZ_ROAD by topology (B35-TIME).
# The machine's values -- or the ones config.load_dotenv() copied from a live .env into os.environ when config was
# first imported (load_dotenv runs once, at import) -- must not reach the B35 tests: they are removed for every test
# of the modules that use this fixture; a test that needs a zone sets it itself (monkeypatch.setenv / explicit env).
ZONE_VARS = ("OKO_TZ", "OKO_TZ_HOME", "OKO_TZ_ROAD")


@pytest.fixture(autouse=True)
def b35_no_machine_zone(monkeypatch):
    for k in ZONE_VARS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ZONE_VARS:                       # D-28: explicit too (the fixture is imported by other B35 modules)
        monkeypatch.delenv(k, raising=False)
    root = tmp_path / "claude"
    for b in ("b35", "b36"):
        make_block(root, b)
    db = tmp_path / "state" / "kpp.db"
    kpp.init_db(db)
    wf = tmp_path / "secrets" / "kpp_word.json"
    kpp.set_word(WORD, wf)
    ns = SimpleNamespace(root=root, db=db, jdb=tmp_path / "state" / "consent.db", wf=wf, launcher=Launcher(),
                         clock=Clock(), tmp=tmp_path)
    ns.new = lambda **kw: kpp.Kpp(root=root, db=db, journal_db=ns.jdb, word_file=wf, launcher=ns.launcher,
                                  clock=ns.clock, elevated=kw.get("elevated", lambda: False))
    ns.k = ns.new()
    return ns


def card(env, block="b35", action="SELFRUN", k=None):
    write_request(env.root, block, action)
    items = (k or env.k).scan(OWNER)
    cards = [c for c in items if isinstance(c, kpp.Card) and c.block == block and c.action == action]
    assert len(cards) == 1, items
    return cards[0]


def press(k, c, *, user=OWNER, chat=OWNER, chat_type="private", kind="kp"):
    data = c if isinstance(c, str) else f"{kind}:{c.nonce}"
    return k.press(data, user_id=user, chat_id=chat, chat_type=chat_type, owner_id=OWNER)


def green(env, block, action):
    c = card(env, block, action)
    d = press(env.k, c)
    assert d.go, d.code
    assert env.k.launch(d)["result"] == "GREEN"


STAGE_SHA = "a" * 40


def promote_open(env, block="b35") -> Path:
    """B46 P-2 / K-2: what a PROMOTE card needs since B46 -- GREEN SELFRUN, RUN and STAGE of this package through the KPP
    and a real audit file of the staged SHA with the Operator's seal. -> the gate file; the launcher is clean again."""
    import test_b46_audit_seal as seal46
    seal46.wire(env)
    out = env.launcher.out
    for action in ("SELFRUN", "RUN", "STAGE"):
        env.launcher.out = (f"STAGE_SHA {STAGE_SHA}\n" if action == "STAGE" else "") + out
        green(env, block, action)
    env.launcher.out = out
    env.launcher.calls.clear()
    return seal46.open_gate(env.root / block, env.audits, kpp.task_of(block), STAGE_SHA, seal46.NOW)


# ============================================================================================ Telegram fakes
class FakeBot:
    def __init__(self):
        self.sent = []
        self.t = dt.datetime(2026, 11, 27, 1, 0, 0, tzinfo=UTC)

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text, kw))
        m = SimpleNamespace(date=self.t, message_id=len(self.sent), edit_text=self._edit)
        return m

    async def _edit(self, *_a, **_k):
        return None


class FakeQuery:
    def __init__(self, data, user=OWNER, chat=OWNER, chat_type="private"):
        self.data = data
        self.from_user = SimpleNamespace(id=user)
        self.message = SimpleNamespace(chat=SimpleNamespace(id=chat, type=chat_type),
                                       date=dt.datetime(2026, 11, 27, 1, 0, tzinfo=UTC))
        self.answers, self.markup_edits, self.texts = 0, 0, []

    async def answer(self, *a, **k):
        self.answers += 1

    async def edit_message_reply_markup(self, reply_markup=None):
        self.markup_edits += 1
        return SimpleNamespace(edit_date=dt.datetime(2026, 11, 27, 1, 0, 5, tzinfo=UTC))

    async def edit_message_text(self, text, **k):
        self.texts.append(text)


class FakeMsg:
    def __init__(self, text, user=OWNER, chat=OWNER, chat_type="private"):
        self.text = text
        self.from_user = SimpleNamespace(id=user)
        self.chat = SimpleNamespace(id=chat, type=chat_type)
        self.date = dt.datetime(2026, 11, 27, 1, 0, 9, tzinfo=UTC)
        self.deleted = 0

    async def delete(self):
        self.deleted += 1


def ctx(env, k="default"):
    cfg = SimpleNamespace(ADMIN_USER_IDS=frozenset({OWNER}), OKO_HOST_USER_ID=str(OWNER))
    bot = FakeBot()
    app = SimpleNamespace(bot_data={"kpp": env.k if k == "default" else k, "kpp_cfg": cfg,
                                    "kpp_factory": lambda: env.new()})
    return SimpleNamespace(application=app, bot=bot)


def bot_press(env, c, context, **kw):
    q = FakeQuery(c if isinstance(c, str) else f"kp:{c.nonce}", **kw)
    asyncio.run(kpp_bot.on_press(SimpleNamespace(callback_query=q), context))
    return q


def bot_text(text, context, **kw):
    m = FakeMsg(text, **kw)
    stopped = False
    try:
        asyncio.run(kpp_bot.text_gate(SimpleNamespace(message=m), context))
    except kpp_bot.ApplicationHandlerStop:
        stopped = True
    return m, stopped


def receipts(context):
    return [t for _c, t, _k in context.bot.sent if t.startswith("КПП · квитанция")]


# ============================================================================================ controls (green)
def test_b35_control_selfrun_card_press_launch_green(env):
    c = card(env)
    assert len(f"kp:{c.nonce}".encode()) <= 64 and kpp.NONCE_RE.match(c.nonce)
    context = ctx(env)
    q = bot_press(env, c, context)
    assert [p.name for p in env.launcher.calls] == ["selfrun_b35.cmd"]
    # B38 P-1c: the step runs from the run copy of the checked bytes (bot run folder), never from the block folder
    assert env.launcher.calls[0].parent.parent == env.db.parent / "kpp_run"
    assert env.launcher.calls[0].parent != env.root / "b35"
    assert q.markup_edits == 1 and q.texts and q.texts[0].startswith("принято · 2026-11-27 01:00:05 UTC")
    r = receipts(context)
    assert len(r) == 1 and "итог GREEN · код ok" in r[0] and c.pkg_sha16 in r[0]


def test_fix6_d28_machine_zone_vars_never_reach_b35_tests(tmp_path):
    """D-28: a child pytest runs the UTC-label control above with OKO_TZ / OKO_TZ_HOME / OKO_TZ_ROAD set in the
    environment (as on a PC with them in .env: load_dotenv copies them into os.environ) -> still green, still UTC."""
    import os
    import subprocess
    import sys
    child = dict(os.environ, OKO_TZ="Europe/Berlin", OKO_TZ_HOME="Asia/Tokyo", OKO_TZ_ROAD="America/New_York")
    nodes = [f"{Path(__file__).resolve()}::test_b35_control_selfrun_card_press_launch_green",
             f"{Path(__file__).resolve()}::test_fix6_d28_zone_vars_absent_inside_a_b35_test"]
    cp = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp",
                         str(tmp_path / "bt"), *nodes], cwd=str(SRC.parent), env=child, capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=600)
    assert cp.returncode == 0 and "2 passed" in cp.stdout, cp.stdout[-3000:] + cp.stderr[-2000:]


def test_fix6_d28_zone_vars_absent_inside_a_b35_test():
    import os
    assert not [k for k in ZONE_VARS if k in os.environ]
    assert kpp.fmt_time(dt.datetime(2026, 11, 27, 1, 0, 5, tzinfo=UTC)).endswith(" UTC")


def test_b35_control_run_after_green_selfrun_same_pkg(env):
    green(env, "b35", "SELFRUN")
    c = card(env, "b35", "RUN")
    d = press(env.k, c)
    assert d.go and env.k.launch(d)["result"] == "GREEN"
    assert [p.name for p in env.launcher.calls] == ["selfrun_b35.cmd", "run_b35.cmd"]


def test_b35_control_journal_rows_carry_both_times(env):
    c = card(env)
    context = ctx(env)
    bot_press(env, c, context)
    asyncio.run(kpp_bot.scan_once(context.application, context.bot))
    rows = [r for r in cs.list_entries(env.jdb) if r["question_id"].startswith("kpp.")]
    events = [r["question_id"].split(".")[1] for r in rows]
    assert {"press", "launch", "result"} <= set(events)
    assert all(r["ts"] and r["recorded_at"] and r["task"] == "B35" and r["source"] == "telegram" for r in rows)
    assert cs.verify(env.jdb)["ok"]
    ref16 = kpp.nonce_ref(c.nonce)[:16]
    assert all(r["question_id"].endswith(ref16) for r in rows if r["question_id"].split(".")[1] in ("press", "launch"))
    assert c.nonce not in env.jdb.read_bytes().decode("latin-1")      # only the reference, never the nonce


def test_b35_control_promote_with_word_launches_once(env):
    promote_open(env)
    c = card(env, "b35", "PROMOTE")
    context = ctx(env)
    bot_press(env, c, context)
    assert env.launcher.calls == []
    m, stopped = bot_text(WORD, context)
    assert stopped and m.deleted == 1
    assert [p.name for p in env.launcher.calls] == ["push_b35_promote.cmd"]


def test_b35_control_reject_button_closes_card_without_launch(env):
    c = card(env)
    context = ctx(env)
    q = bot_press(env, f"kr:{c.nonce}", context)
    assert env.launcher.calls == [] and q.texts[0].startswith("отклонено")
    assert press(env.k, c).code == "nonce_used"


def test_b35_control_mind_ask_closed_code_notice(env):
    write_request(env.root, "b35", "MIND_ASK", {"block": "b35", "action": "MIND_ASK", "code": "need_q_answer"})
    items = env.k.scan(OWNER)
    assert [type(i).__name__ for i in items] == ["Notice"]
    assert items[0].text == "Штаб ждёт твоего действия: need_q_answer · блок B35"
    assert env.launcher.calls == []


# ============================================================================================ §4 precondition
def _tg_updates(app, boot):
    from telegram import CallbackQuery, Chat, Message, MessageEntity, Update, User
    owner = User(OWNER, "op", False)
    chat = Chat(OWNER, "private")
    old = boot - dt.timedelta(minutes=3)
    ups = []
    for i in range(3):
        card_msg = Message(100 + i, old, chat, from_user=User(999, "oko", True), text="card")
        cq = CallbackQuery(str(i), owner, "ci", message=card_msg, data="kp:" + "A" * 43)
        ups.append(Update(10 + i, callback_query=cq))
    cmd = Message(200, old + dt.timedelta(seconds=30), chat, from_user=owner, text="/status",
                  entities=[MessageEntity("bot_command", 0, 7)])
    ups.append(Update(20, message=cmd))
    for u in ups:
        u.set_bot(app.bot)
        for o in (u.callback_query, u.message):
            if o is not None:
                o.set_bot(app.bot)
                if getattr(o, "message", None) is not None:
                    o.message.set_bot(app.bot)
    return ups


def test_b35_s4_queue_before_start_three_presses_and_command_zero_launch_zero_reply(env, monkeypatch):
    """§4 liar: 3 presses + 1 command dated before the start -> after the start 0 launches, 0 Telegram calls."""
    from telegram.ext import ApplicationBuilder, CommandHandler, ExtBot
    api_calls, handled = [], []

    async def fake_post(self, endpoint, *a, **k):
        if endpoint == "getMe":
            return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
        api_calls.append(endpoint)
        return True

    monkeypatch.setattr(ExtBot, "_post", fake_post)
    app = ApplicationBuilder().token("123:TEST").build()
    cfg = SimpleNamespace(ADMIN_USER_IDS=frozenset({OWNER}), OKO_HOST_USER_ID=str(OWNER))
    bot.install_stale_filter(app)
    kpp_bot.install(app, cfg, factory=env.new)
    app.bot_data["kpp"] = env.k

    async def status(update, context):
        handled.append("status")
        await update.message.reply_text("status")

    app.add_handler(CommandHandler("status", status))
    boot = bot._BOOT_UTC["ts"]
    c = card(env)                                        # a live card exists: a stale press must not reach it

    async def go(ups):
        await app.initialize()
        try:
            for u in ups:
                await app.process_update(u)
        finally:
            await app.shutdown()

    ups = _tg_updates(app, boot)
    asyncio.run(go(ups))
    assert env.launcher.calls == [] and api_calls == [] and handled == []
    # control: the same command dated after the start IS handled (the filter is not a blanket block)
    from telegram import Chat, Message, MessageEntity, Update, User
    fresh = Message(300, boot + dt.timedelta(seconds=5), Chat(OWNER, "private"), from_user=User(OWNER, "op", False),
                    text="/status", entities=[MessageEntity("bot_command", 0, 7)])
    u = Update(30, message=fresh)
    u.set_bot(app.bot)
    fresh.set_bot(app.bot)
    asyncio.run(go([u]))
    assert handled == ["status"] and c.nonce


def test_b35_s4_bot_main_drops_pending_updates_and_installs_filter_first():
    """main(): run_polling(drop_pending_updates=True) and kpp_bot.install before every other add_handler."""
    tree = ast.parse((SRC / "bot.py").read_text(encoding="utf-8-sig"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
    rp = [c for c in calls if c.func.attr == "run_polling"]
    assert len(rp) == 1
    kw = {k.arg: k.value for k in rp[0].keywords}
    assert isinstance(kw.get("drop_pending_updates"), ast.Constant) and kw["drop_pending_updates"].value is True
    inst = [c.lineno for c in calls if c.func.attr == "install" and getattr(c.func.value, "id", "") == "kpp_bot"]
    adds = [c.lineno for c in calls if c.func.attr == "add_handler"]
    assert len(inst) == 1 and adds and inst[0] < min(adds)


# ============================================================================================ §7 attacks
def test_b35_a01_replay_of_an_old_press_refused(env):
    c = card(env)
    d = press(env.k, c)
    env.k.launch(d)
    d2 = press(env.k, c)
    assert not d2.go and d2.code == "nonce_used" and len(env.launcher.calls) == 1


def test_b35_a02_foreign_user_id_refused_and_receipt_goes_to_owner_only(env):
    c = card(env)
    context = ctx(env)
    bot_press(env, c, context, user=STRANGER, chat=STRANGER)
    assert env.launcher.calls == []
    assert {cid for cid, _t, _k in context.bot.sent} == {OWNER}
    assert "код wrong_user" in receipts(context)[0]
    assert press(env.k, c).go                              # the owner's card is still valid after the stranger


def test_b35_a03_group_chat_instead_of_private_refused(env):
    c = card(env)
    d = press(env.k, c, chat=-100500, chat_type="supergroup")
    assert not d.go and d.code == "wrong_user"
    d = press(env.k, c, chat=OWNER, chat_type="group")
    assert not d.go and d.code == "wrong_user" and env.launcher.calls == []


def test_b35_a04_nonce_at_minute_61_expired(env):
    c = card(env)
    env.clock.t += 61 * 60
    d = press(env.k, c)
    assert not d.go and d.code == "nonce_expired" and env.launcher.calls == []


def test_b35_a04_control_minute_59_still_valid(env):
    c = card(env)
    env.clock.t += 59 * 60
    assert press(env.k, c).go


def test_b35_a05_double_press_one_launch(env):
    c = card(env)
    context = ctx(env)
    bot_press(env, c, context)
    bot_press(env, c, context)
    assert len(env.launcher.calls) == 1
    assert "код nonce_used" in receipts(context)[1]


def test_b35_a05_double_press_concurrent_threads_one_go(env):
    c = card(env)
    ks = [env.k, env.k]
    out, bar = [], threading.Barrier(2)

    def one(k):
        bar.wait()
        out.append(press(k, c).code)

    ts = [threading.Thread(target=one, args=(k,)) for k in ks]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ["nonce_used", "ok"] or sorted(out) == ["busy", "ok"]


def test_b35_a06_package_file_changed_after_card(env):
    c = card(env)
    (env.root / "b35" / "files" / "src" / "x.py").write_text("X = 2  # swapped\n", encoding="ascii")
    d = press(env.k, c)
    assert not d.go and d.code == "pkg_changed" and env.launcher.calls == []


def test_b35_a06_script_swapped_after_card(env):
    c = card(env)
    (env.root / "b35" / "selfrun_b35.ps1").write_text("Write-Output evil\n", encoding="ascii")
    assert press(env.k, c).code == "pkg_changed" and env.launcher.calls == []


@pytest.mark.parametrize("data", [
    "kp:" + "A" * 43 + r"|C:\app\exchange\claude\b35\evil.cmd",
    "kp:" + "A" * 43 + ":RUN",
    "kp:../../evil.cmd",
    "kp:" + "A" * 42 + "/",
    "kp:{\"nonce\":\"x\",\"path\":\"C:/x.cmd\"}",
])
def test_b35_a07_callback_with_path_or_extra_field_refused(env, data):
    c = card(env)
    d = press(env.k, data)
    assert not d.go and env.launcher.calls == []
    # the right nonce glued to a path is refused too, the card stays usable
    d2 = press(env.k, f"kp:{c.nonce}|C:\\x.cmd")
    assert not d2.go and press(env.k, c).go


def test_b35_a08_restart_with_presses_in_queue(env):
    c = card(env)
    k2 = env.new()                                         # the bot restarted: a new process, a new boot_id
    d = press(k2, c)
    assert not d.go and d.code in ("nonce_used", "nonce_expired") and env.launcher.calls == []
    # the never-pressed request is re-carded once by the new process; that new card works
    items = [i for i in k2.scan(OWNER) if isinstance(i, kpp.Card)]
    assert len(items) == 1 and press(k2, items[0]).go


def test_b35_a09_two_blocks_pressed_at_once_one_launch_at_a_time(env):
    ca, cb = card(env, "b35"), card(env, "b36")
    da = press(env.k, ca)
    db_ = press(env.k, cb)
    assert da.go and not db_.go and db_.code == "busy"
    env.k.launch(da)
    assert press(env.k, cb).go                             # busy did not burn the other card


def test_b35_a09_two_blocks_concurrent_threads(env):
    ca, cb = card(env, "b35"), card(env, "b36")
    env.launcher.gate = threading.Event()
    res, bar = {}, threading.Barrier(2)

    def run(c):
        bar.wait()
        d = press(env.k, c)
        res[c.block] = d.code
        if d.go:
            env.k.launch(d)

    ts = [threading.Thread(target=run, args=(c,)) for c in (ca, cb)]
    [t.start() for t in ts]
    import time as _t
    _t.sleep(0.3)
    env.launcher.gate.set()
    [t.join() for t in ts]
    assert sorted(res.values()) == ["busy", "ok"] and len(env.launcher.calls) == 1


@pytest.mark.parametrize("bad", ["Traceback (most recent call last):\n  File \"x\"", r"C:\app\secrets\x",
                                 "rtsp://192.168.1.20/stream", "/home/op/x", "ZeroDivisionError"])
def test_b35_a10_receipt_with_exception_text_or_path_fails_to_assemble(bad):
    base = dict(block="b35", action="SELFRUN", result="RED", code="script_red", pkg_sha16="0123456789abcdef",
                duration_s=3, time_utc="2026-11-27 01:00:00 UTC")
    for fld in ("code", "block", "action", "pkg_sha16", "time_utc", "result"):
        with pytest.raises(kpp.ReceiptError):
            kpp.build_receipt(**{**base, fld: bad})
    with pytest.raises(kpp.ReceiptError):
        kpp.build_receipt(**{**base, "duration_s": bad})


def test_b35_a10_script_traceback_never_reaches_the_receipt(env):
    env.launcher.rc, env.launcher.out = 1, "Traceback (most recent call last):\n  C:\\app\\x.py\nrtsp://10.0.0.5/s\n"
    c = card(env)
    context = ctx(env)
    bot_press(env, c, context)
    r = receipts(context)
    assert len(r) == 1 and "код script_red" in r[0]
    for bad in ("Traceback", "C:\\", "rtsp", "10.0.0.5", "x.py"):
        assert bad not in "\n".join(t for _c, t, _k in context.bot.sent)


def test_b35_a10_control_receipt_whitelist_builds():
    t = kpp.build_receipt(block="b35", action="RUN", result="REFUSED", code="busy", pkg_sha16="0123456789abcdef",
                          duration_s=0, time_utc="2026-11-27 01:00:00 UTC")
    assert "итог ОТКАЗ · код busy" in t and "блок B35 · RUN" in t


def test_b35_a11_promote_without_audit_gate(env):
    g = promote_open(env)
    good = g.read_bytes()
    g.unlink()                                             # everything but the gate is in place
    write_request(env.root, "b35", "PROMOTE")
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []          # no card at all
    g.write_bytes(good)
    write_request(env.root, "b35", "PROMOTE", {"block": "b35", "action": "PROMOTE", "seq": 2})
    c = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)][0]
    g.unlink()                                             # gate removed between card and press
    d = press(env.k, c)
    assert not d.go and d.code == "precondition" and env.launcher.calls == []


@pytest.mark.parametrize("gate", ["VERDICT PASS\n", f"STAGE_SHA {'a' * 40}\nVERDICT FAIL\nAUDIT_SHA256 {'b' * 64}\n",
                                  f"STAGE_SHA {'a' * 40}\nVERDICT PASS\nVERDICT PASS\nAUDIT_SHA256 {'b' * 64}\n"])
def test_b35_a11_promote_with_malformed_audit_gate(env, gate):
    promote_open(env).write_text(gate, encoding="ascii")
    write_request(env.root, "b35", "PROMOTE")
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []


def test_b35_a12_run_without_green_selfrun_of_same_pkg(env):
    write_request(env.root, "b35", "RUN")
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []          # no selfrun at all
    green(env, "b35", "SELFRUN")
    make_block(env.root, "b35", x="X = 2  # new package\n")                         # package P -> P2 (lists rebuilt)
    write_request(env.root, "b35", "RUN", {"block": "b35", "action": "RUN", "seq": 2})
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []          # GREEN was for P, not P2
    assert [p.name for p in env.launcher.calls] == ["selfrun_b35.cmd"]
    # control: GREEN selfrun of P2 opens RUN of P2
    write_request(env.root, "b35", "SELFRUN", {"block": "b35", "action": "SELFRUN", "seq": 2})
    c = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)][0]
    env.k.launch(press(env.k, c))
    write_request(env.root, "b35", "RUN", {"block": "b35", "action": "RUN", "seq": 3})
    assert len([i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)]) == 1


def test_b35_a12_red_selfrun_does_not_open_run(env):
    env.launcher.rc, env.launcher.out = 0, "SIGNAL: 2 - RED\n"
    c = card(env)
    d = press(env.k, c)
    assert env.k.launch(d)["result"] == "RED"
    write_request(env.root, "b35", "RUN")
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []


@pytest.mark.parametrize("body", [{"block": "b36", "action": "SELFRUN"}, {"block": "b35", "action": "PROMOTE"},
                                  {"block": "b35", "action": "SELFRUN", "path": r"C:\evil.cmd"},
                                  {"block": "b35", "action": "SELFRUN", "pkg_sha16": "ffffffffffffffff"},
                                  {"block": "b35", "action": "DELETE"}])
def test_b35_a13_request_file_for_another_block_or_action(env, body):
    write_request(env.root, "b35", "SELFRUN", body)
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []
    assert env.launcher.calls == []


def test_b35_a13_request_swapped_after_card(env):
    c = card(env)
    write_request(env.root, "b35", "SELFRUN", {"block": "b36", "action": "PROMOTE"})
    d = press(env.k, c)
    assert not d.go and d.code == "pkg_changed" and env.launcher.calls == []


def test_b35_a14_bot_without_kpp_db_is_closed_not_open(env, tmp_path):
    missing = tmp_path / "nowhere" / "kpp.db"
    with pytest.raises(kpp.KppUnavailable):
        kpp.Kpp(root=env.root, db=missing, journal_db=env.jdb, launcher=env.launcher)
    assert not missing.exists()                            # the bot never creates kpp.db
    c = card(env)
    context = ctx(env, k=None)
    context.application.bot_data["kpp_factory"] = lambda: kpp.Kpp(root=env.root, db=missing, journal_db=env.jdb,
                                                                   launcher=env.launcher)
    assert asyncio.run(kpp_bot.scan_once(context.application, context.bot)) == 0
    bot_press(env, c, context)
    assert env.launcher.calls == [] and "код internal" in receipts(context)[0]
    # kpp.db removed while the bot runs -> refusal, not a launch
    env.db.unlink()
    d = None
    try:
        d = press(env.k, c)
    except kpp.KppUnavailable:
        pass
    assert d is None or not d.go
    assert env.launcher.calls == []


# ============================================================================================ §8 tail (Q1, Q2, Q3)
def _promote_ready(env):
    promote_open(env)
    return card(env, "b35", "PROMOTE")


def test_b35_a15_word_never_in_log_receipt_journal_or_output(env, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    c = _promote_ready(env)
    context = ctx(env)
    bot_press(env, c, context)
    bot_text("wrong-word-1", context)
    m, stopped = bot_text(WORD, context)
    assert stopped and m.deleted == 1 and len(env.launcher.calls) == 1
    out = capsys.readouterr()
    hay = [caplog.text, out.out, out.err, "\n".join(t for _c, t, _k in context.bot.sent),
           env.db.read_bytes().decode("latin-1"), env.jdb.read_bytes().decode("latin-1"),
           env.wf.read_text(encoding="ascii")]
    hay += [p.read_text(encoding="utf-8", errors="replace") for p in (env.root / "b35").glob("kpp_*.log")]
    for h in hay:
        assert WORD not in h and WORD.encode().hex() not in h
    assert "wrong-word-1" not in caplog.text


def test_b35_a16_fourth_word_after_three_errors_silent_no_launch(env):
    c = _promote_ready(env)
    context = ctx(env)
    bot_press(env, c, context)
    for i in range(3):
        m, stopped = bot_text(f"bad-{i}", context)
        assert stopped and m.deleted == 1
    n_sent = len(context.bot.sent)
    assert "word_reset_pc" in context.bot.sent[-1][1]
    m, stopped = bot_text(WORD, context)                   # 4th attempt, the RIGHT word
    assert stopped and m.deleted == 1 and env.launcher.calls == [] and len(context.bot.sent) == n_sent
    # a new PROMOTE card is also silent until the reset on the PC
    write_request(env.root, "b35", "PROMOTE", {"block": "b35", "action": "PROMOTE", "seq": 2})
    c2 = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)][0]
    bot_press(env, c2, context)
    bot_text(WORD, context)
    assert env.launcher.calls == [] and len(context.bot.sent) == n_sent             # silence: no reply at all
    kpp.reset_word(env.db)                                 # the PC reset (Operator step) opens it again
    write_request(env.root, "b35", "PROMOTE", {"block": "b35", "action": "PROMOTE", "seq": 3})
    c3 = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)][0]
    bot_press(env, c3, context)
    bot_text(WORD, context)
    assert [p.name for p in env.launcher.calls] == ["push_b35_promote.cmd"]


def test_b35_a17_promote_by_button_without_word_no_launch(env):
    c = _promote_ready(env)
    context = ctx(env)
    q = bot_press(env, c, context)
    assert env.launcher.calls == [] and q.texts[0].startswith("принято, ждёт слово")
    assert press(env.k, c).code == "nonce_used"            # pressing again does not skip the word
    env.clock.t += kpp.WORD_WAIT_S + 1                    # the word comes too late
    m, _ = bot_text(WORD, context)
    assert m.deleted == 1 and env.launcher.calls == []


def test_b35_a17_promote_direct_launch_call_refused(env):
    c = _promote_ready(env)
    d = press(env.k, c)
    assert d.code == "word_needed" and not d.go
    assert env.k.launch(d)["result"] == "REFUSED" and env.launcher.calls == []


def test_b35_a18_word_sent_before_the_button_not_accepted(env):
    c = _promote_ready(env)
    context = ctx(env)
    m, stopped = bot_text(WORD, context)
    assert stopped and m.deleted == 1 and env.launcher.calls == []
    assert context.bot.sent[-1][1] == kpp_bot.WORD_OUT_OF_TURN
    bot_press(env, c, context)
    assert env.launcher.calls == []                        # the early word is not reused for this button


def test_b35_q2_ordinary_text_passes_through_the_word_gate(env):
    context = ctx(env)
    m, stopped = bot_text("сделай подсветку музыка", context)
    assert not stopped and m.deleted == 0


def test_b35_q2_word_fingerprint_is_salted_slow_hash(env, tmp_path):
    rec = json.loads(env.wf.read_text(encoding="ascii"))
    assert rec["kdf"] == "scrypt" and rec["n"] >= 2 ** 14 and len(bytes.fromhex(rec["salt"])) == 16
    w2 = tmp_path / "w2.json"
    kpp.set_word(WORD, w2)
    assert json.loads(w2.read_text())["dk"] != rec["dk"]  # salt differs -> fingerprint differs
    p = kpp.default_word_file()
    assert p.name == "kpp_word.json" and p.parent.name == "secrets"
    assert SRC.parent.resolve() not in p.resolve().parents            # outside the repository (BASE_DIR/secrets)


def test_b35_q1_step_with_uac_not_launched(env):
    make_block(env.root, "b36", uac_in="SELFRUN")
    write_request(env.root, "b36", "SELFRUN")
    assert [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)] == []
    rows = [r for r in cs.list_entries(env.jdb) if r["question_code"] == "kpp_uac_needed"]
    assert rows and env.launcher.calls == []


def test_b35_q1_elevated_bot_process_launches_nothing(env):
    flag = {"v": False}
    k = kpp.Kpp(root=env.root, db=env.db, journal_db=env.jdb, word_file=env.wf, launcher=env.launcher,
                clock=env.clock, elevated=lambda: flag["v"])
    c = card(env, k=k)
    flag["v"] = True                                        # the bot process runs elevated (service with rights)
    d = press(k, c)
    assert not d.go and d.code == "uac_needed" and env.launcher.calls == []
    write_request(env.root, "b36", "SELFRUN")
    assert [i for i in k.scan(OWNER) if isinstance(i, kpp.Card)] == []             # and no new cards either


def test_b35_q1_elevation_required_at_launch_is_uac_needed(env):
    def boom(*a):
        e = OSError("elevation")
        e.winerror = kpp.ERROR_ELEVATION_REQUIRED
        raise e
    env.k.launcher = boom
    c = card(env)
    d = press(env.k, c)
    assert env.k.launch(d)["code"] == "uac_needed"
    env.k.launcher = env.launcher
    env.launcher.rc, env.launcher.out = 1, "METRIC fail_code=uac_cancelled\nSIGNAL: 2 - RED\n"
    write_request(env.root, "b36", "SELFRUN")
    c2 = [i for i in env.k.scan(OWNER) if isinstance(i, kpp.Card)][0]
    assert env.k.launch(press(env.k, c2))["code"] == "uac_needed"


@pytest.mark.parametrize("code", ["rm -rf", "free text please run", "need_uac; run_b35", "block_ready\n/start"])
def test_b35_q3_mind_ask_free_text_refused(env, code):
    write_request(env.root, "b35", "MIND_ASK", {"block": "b35", "action": "MIND_ASK", "code": code})
    assert env.k.scan(OWNER) == []
    with pytest.raises(kpp.ReceiptError):
        kpp.mind_ask_text(code, "b35")


def test_b35_path_is_built_by_kpp_only():
    root = Path("/x/claude")
    assert kpp.script_path(root, "b35", "STAGE") == root / "b35" / "push_b35_stage.cmd"
    for bad in ("../b35", "b35/..", "C:\\x", "b35;x", "B35", "b3"):
        with pytest.raises(ValueError):
            kpp.script_path(root, bad, "RUN")
    with pytest.raises(ValueError):
        kpp.script_path(root, "b35", "MIND_ASK")


def test_b35_launcher_env_strips_secrets(monkeypatch, tmp_path):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw, argv=argv)
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("OKO_SECRET_X", "s")
    monkeypatch.setattr(kpp.subprocess, "run", fake_run)
    kpp._default_launcher(tmp_path / "a.cmd", tmp_path, tmp_path / "l.log", 5) if (tmp_path / "l.log").write_text("") == 0 else None
    assert seen["shell"] is False and seen["argv"][:3] == ["cmd.exe", "/d", "/c"]
    assert "TELEGRAM_TOKEN" not in seen["env"] and "OKO_SECRET_X" not in seen["env"]


# ============================================================================================ second layers (each check alone)
def test_b35_layer_host_only_closed_refuses_even_the_stored_owner(env):
    c = card(env)
    d = env.k.press(f"kp:{c.nonce}", user_id=OWNER, chat_id=OWNER, chat_type="private", owner_id=None)
    assert not d.go and d.code == "wrong_user"
    assert env.k.scan(None) == [] and env.launcher.calls == []


def test_b35_layer_nonce_of_another_boot_refused_even_if_unused(env):
    c = card(env)
    con = sqlite3.connect(env.db)
    con.execute("UPDATE nonce SET boot_id = 'feedfacefeedface'")
    con.commit()
    con.close()
    d = press(env.k, c)
    assert not d.go and d.code == "nonce_expired" and env.launcher.calls == []


def test_b35_layer_receipt_code_outside_closed_list_without_forbidden_chars():
    for code in ("free_text", "GREEN", "all_ok_trust_me"):
        with pytest.raises(kpp.ReceiptError):
            kpp.build_receipt(block="b35", action="RUN", result="RED", code=code, pkg_sha16="0123456789abcdef",
                              duration_s=0, time_utc="2026-11-27 01:00:00 UTC")


def test_b35_layer_word_lock_holds_with_two_promote_cards_waiting(env):
    for b in ("b35", "b36"):
        promote_open(env, b)
    ca, cb = card(env, "b35", "PROMOTE"), card(env, "b36", "PROMOTE")
    context = ctx(env)
    bot_press(env, ca, context)
    bot_press(env, cb, context)
    for i in range(3):
        bot_text(f"bad-{i}", context)
    n = len(context.bot.sent)
    m, stopped = bot_text(WORD, context)
    assert stopped and m.deleted == 1 and env.launcher.calls == [] and len(context.bot.sent) == n


def test_b35_q2_command_while_waiting_is_not_a_word_attempt(env):
    c = _promote_ready(env)
    context = ctx(env)
    bot_press(env, c, context)
    for _ in range(3):
        m, stopped = bot_text("/status", context)
        assert not stopped and m.deleted == 0
    bot_text(WORD, context)
    assert [p.name for p in env.launcher.calls] == ["push_b35_promote.cmd"]
    with pytest.raises(ValueError):
        kpp.set_word("/secret-word", env.tmp / "w3.json")


def test_b35_s6_journal_failure_means_no_launch(env, monkeypatch):
    c = card(env)
    context = ctx(env)

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr(cs, "add", broken)
    bot_press(env, c, context)
    assert env.launcher.calls == []
    con = sqlite3.connect(env.db)
    assert con.execute("SELECT COUNT(*) FROM lock").fetchone()[0] == 0          # the lock was released
    con.close()


def test_b35_kpp_admin_init_and_pkg(env, tmp_path, monkeypatch, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("kpp_admin", SRC.parent / "tools" / "kpp_admin.py")
    adm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adm)
    db = tmp_path / "x" / "kpp.db"
    monkeypatch.setenv("OKO_KPP_DB", str(db))
    monkeypatch.setenv("OKO_KPP_ROOT", str(env.root))
    assert adm.main(["init"]) == 0 and db.is_file()
    assert adm.main(["pkg", "b35"]) == 0
    out = capsys.readouterr().out
    pkg, _w, _n = kpp.package_sha16(env.root, "b35")
    assert f"sha16={pkg}" in out and "\\" not in out


# ============================================================================================ part 5 additions
# ---- nonce in kpp.db as sha256 (task_b35 sec 3)
def test_b35_p5_nonce_stored_as_full_sha256_never_raw(env):
    c = card(env)
    con = sqlite3.connect(str(env.db))
    refs = [r[0] for r in con.execute("SELECT ref FROM nonce")]
    con.close()
    want = hashlib.sha256(("oko-kpp-nonce|" + c.nonce).encode("ascii")).hexdigest()
    assert refs == [want] and len(want) == 64
    assert c.nonce not in env.db.read_bytes().decode("latin-1")
    con = sqlite3.connect(str(env.db))
    with pytest.raises(sqlite3.IntegrityError):              # a short (truncated) ref is refused by the schema
        con.execute("INSERT INTO nonce (ref, block, action, pkg_sha16, req_sha16, issued_at, expires_at, chat_id, "
                    "owner_id, state, boot_id, canon_sha256) VALUES ('ab', 'b35', 'RUN', 'x', 'x', 0, 0, 1, 1, 's', "
                    "'b', 'c')")
    con.close()


# ---- text console (addendum1 sec 2): allowlist, canonical command, sha256(canonical) + nonce + TTL
def console(env, text, context=None, **kw):
    context = context or ctx(env)
    m, stopped = bot_text(text, context, **kw)
    return context, m, stopped


@pytest.mark.parametrize("text", ["/kpp selfrun b35", "KPP SELFRUN b35", "kpp SelfRun B35", "кпп selfrun b35",
                                  "/kpp@oko_demo_bot   selfrun   b35  ", "  /KPP SELFRUN B35"])
def test_b35_p5_console_canonical_card_then_press_launches_exactly_the_shown(env, text):
    context, m, stopped = console(env, text)
    assert stopped and env.launcher.calls == []
    cards = [(t, kw) for _c, t, kw in context.bot.sent if "reply_markup" in kw]
    assert len(cards) == 1
    t, kw = cards[0]
    assert "команда: KPP SELFRUN b35" in t and f"sha256 команды: {kpp.canon_sha256('SELFRUN', 'b35')[:16]}" in t
    data = kw["reply_markup"].inline_keyboard[0][0].callback_data
    assert data.startswith("kp:") and len(data.encode()) <= 64
    bot_press(env, data, context)
    assert [p.name for p in env.launcher.calls] == ["selfrun_b35.cmd"]


@pytest.mark.parametrize("text", ["/kpp selfrun ../b35", "/kpp selfrun b35 && del x", "/kpp mind_ask b35",
                                  "/kpp rm b35", "/kpp selfrun b35\nkpp run b36", "/kpp", "KPP run",
                                  "/kpp selfrun C:\\app\\exchange\\claude\\b35\\run_b35.cmd", "/kpp run_b35.cmd",
                                  "kpp selfrun b3", "kpp selfrun b355", "kpp promote b35 слово", "/kpp SELFRUN b35;RUN"])
def test_b35_p5_console_outside_allowlist_refused_no_card_no_launch(env, text):
    context, m, stopped = console(env, text)
    assert stopped and env.launcher.calls == []
    assert not [1 for _c, _t, kw in context.bot.sent if "reply_markup" in kw]
    assert context.bot.sent[-1][1] == kpp_bot.CONSOLE_HELP


def test_b35_p5_console_class_generator_only_exact_grammar_issues_cards():
    import random
    rnd = random.Random(35)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 /\\.:;&|$`'\"-_@\n\t"
    good = re.compile(r"^\s*(?:/kpp(?:@[A-Za-z0-9_]{1,64})?|kpp|кпп)[ \t]+(selfrun|run|stage|promote)[ \t]+(b\d{2}[a-z]?)[ \t]*$",
                      re.IGNORECASE)
    for _ in range(3000):
        body = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 20)))
        for t in (f"/kpp {body}", f"kpp {body}", f"KPP {rnd.choice(kpp.ACTIONS)} {body}", body):
            r = kpp.parse_console(t)
            if isinstance(r, tuple):
                assert good.match(t) and r[0] in kpp.CONSOLE_ACTIONS and kpp.BLOCK_RE.match(r[1]), t
                assert kpp.canonical(*r) == f"KPP {r[0]} {r[1]}"


def test_b35_p5_console_ordinary_text_passes_through(env):
    context, m, stopped = console(env, "включи телевизор")
    assert not stopped and context.bot.sent == [] and m.deleted == 0
    context, m, stopped = console(env, "kppx run b35")
    assert not stopped


def test_b35_p5_console_stranger_or_group_silent(env):
    context, m, stopped = console(env, "/kpp selfrun b35", user=STRANGER, chat=STRANGER)
    assert stopped and context.bot.sent == [] and env.launcher.calls == []
    r = env.k.console("/kpp selfrun b35", user_id=OWNER, chat_id=-100, chat_type="group", owner_id=OWNER)
    assert isinstance(r, kpp.Decision) and r.code == "wrong_user"


def test_b35_p5_console_conditions_hold_like_request_cards(env):
    context, m, stopped = console(env, "/kpp run b35")                  # RUN without GREEN selfrun
    assert stopped and env.launcher.calls == [] and "код precondition" in receipts(context)[-1]
    (env.root / "b35" / "files" / "src" / "x.py").write_text("X = 2\n", encoding="ascii")
    context, m, stopped = console(env, "/kpp selfrun b35")              # package changed vs its list
    assert "код pkg_changed" in receipts(context)[-1] and env.launcher.calls == []


def test_b35_p5_console_promote_needs_the_word(env):
    promote_open(env)
    context, m, stopped = console(env, "/kpp promote b35")
    data = [kw for _c, _t, kw in context.bot.sent if "reply_markup" in kw][0]["reply_markup"].inline_keyboard[0][0].callback_data
    bot_press(env, data, context)
    assert env.launcher.calls == [] and context.bot.sent[-1][1] == kpp_bot.WORD_PROMPT
    m, stopped = bot_text(WORD, context)
    assert stopped and m.deleted == 1 and [p.name for p in env.launcher.calls] == ["push_b35_promote.cmd"]


def test_b35_p5_console_without_kpp_db_is_closed(env, tmp_path):
    missing = tmp_path / "none" / "kpp.db"
    context = ctx(env, k=None)
    context.application.bot_data["kpp_factory"] = lambda: kpp.Kpp(root=env.root, db=missing, journal_db=env.jdb,
                                                                   launcher=env.launcher)
    m, stopped = bot_text("/kpp selfrun b35", context)
    assert stopped and env.launcher.calls == [] and "код internal" in receipts(context)[-1] and not missing.exists()


def _tamper(env, sql, args=()):
    con = sqlite3.connect(str(env.db))
    con.execute(sql, args)
    con.commit()
    con.close()


@pytest.mark.parametrize("how", ["canon_of_other_action", "row_action_swapped", "row_block_swapped", "canon_empty"])
def test_b35_p5_shown_differs_from_executed_refused(env, how):
    make_block(env.root, "b36")
    c = card(env)
    ref = kpp.nonce_ref(c.nonce)
    if how == "canon_of_other_action":
        _tamper(env, "UPDATE nonce SET canon_sha256 = ? WHERE ref = ?", (kpp.canon_sha256("RUN", "b35"), ref))
    elif how == "row_action_swapped":
        _tamper(env, "UPDATE nonce SET action = 'STAGE' WHERE ref = ?", (ref,))
    elif how == "row_block_swapped":
        _tamper(env, "UPDATE nonce SET block = 'b36' WHERE ref = ?", (ref,))
    else:
        _tamper(env, "UPDATE nonce SET canon_sha256 = '' WHERE ref = ?", (ref,))
    context = ctx(env)
    bot_press(env, c, context)
    assert env.launcher.calls == [] and "итог ОТКАЗ" in receipts(context)[-1]
    rows = [r["question_id"] for r in cs.list_entries(env.jdb)]
    assert any(".canon_mismatch." in q for q in rows), rows


def test_b35_p5_launch_rechecks_the_executed_command(env):
    c = card(env)
    d = press(env.k, c)
    assert d.go
    _tamper(env, "UPDATE nonce SET action = 'STAGE' WHERE ref = ?", (kpp.nonce_ref(c.nonce),))
    r = env.k.launch(d)
    assert r == {"result": "REFUSED", "code": "precondition", "duration_s": 0} and env.launcher.calls == []


# ---- HALT: silence (TTL) / Reject / expired
def test_b35_p5_silence_ttl_is_halt_card_closed_and_journaled(env):
    c = card(env)
    context = ctx(env)
    env.k.card_sent(c, None, 77)
    env.clock.t += kpp.NONCE_TTL_S + 1
    edits = []

    async def edit_message_text(**kw):
        edits.append(kw)
    context.bot.edit_message_text = edit_message_text
    assert asyncio.run(kpp_bot.halt_expired(context.application, context.bot)) == 1
    assert edits and edits[0]["message_id"] == 77 and kpp_bot.HALT_LABEL in edits[0]["text"]
    assert "KPP SELFRUN b35" in edits[0]["text"] and edits[0]["reply_markup"] is None
    assert any(".halt.ttl_silence." in r["question_id"] for r in cs.list_entries(env.jdb))
    assert press(env.k, c).code == "nonce_used" and env.launcher.calls == []
    assert asyncio.run(kpp_bot.halt_expired(context.application, context.bot)) == 0       # once


def test_b35_p5_reject_is_halt(env):
    c = card(env)
    context = ctx(env)
    q = bot_press(env, f"kr:{c.nonce}", context)
    assert q.texts[0].startswith("отклонено · HALT") and env.launcher.calls == []


# ---- unpressed cards re-sent ONCE after a restart (draft Q5)
def test_b35_p5_unpressed_card_resent_once_after_restart_with_new_nonce(env):
    c1 = card(env)
    k2 = env.new()                                           # restart 1
    assert press(k2, c1).code == "nonce_used"                 # old nonce retired
    items = [i for i in k2.scan(OWNER) if isinstance(i, kpp.Card)]
    assert len(items) == 1 and items[0].nonce != c1.nonce and items[0].action == "SELFRUN"
    k3 = env.new()                                           # restart 2: not re-sent again
    assert [i for i in k3.scan(OWNER) if isinstance(i, kpp.Card)] == []
    assert press(k3, items[0]).code == "nonce_used" and env.launcher.calls == []


# ---- refused pkg_changed / precondition / uac_needed use up the card; busy does not
def test_b35_p5_busy_does_not_use_up_the_card(env):
    c = card(env)
    _tamper(env, "INSERT INTO lock (id, holder, since) VALUES (1, 'other', ?)", (env.clock.t,))
    assert press(env.k, c).code == "busy"
    _tamper(env, "DELETE FROM lock")
    d = press(env.k, c)
    assert d.go and env.k.launch(d)["result"] == "GREEN"


@pytest.mark.parametrize("how", ["pkg_changed", "uac_needed", "precondition"])
def test_b35_p5_refusal_uses_up_the_card(env, how):
    c = card(env)
    p = env.root / "b35" / "files" / "src" / "x.py"
    if how == "pkg_changed":
        p.write_text("X = 3\n", encoding="ascii")
    elif how == "uac_needed":
        env.k.elevated = lambda: True
    else:
        (env.root / "b35" / "selfrun_b35.cmd").unlink()
    assert press(env.k, c).code in (how, "pkg_changed")
    if how == "pkg_changed":
        p.write_text("X = 1\n", encoding="ascii")
    env.k.elevated = lambda: False
    assert press(env.k, c).code == "nonce_used" and env.launcher.calls == []


# ---- journal keeps the real reason, the receipt only the closed code (draft Q3)
def test_b35_p5_malformed_callback_reason_in_pc_journal_code_in_receipt(env):
    context = ctx(env)
    bot_press(env, "kp:../../run_b35.cmd", context)
    assert "код nonce_expired" in receipts(context)[-1] and "callback_malformed" not in receipts(context)[-1]
    assert any(".callback_malformed." in r["question_id"] for r in cs.list_entries(env.jdb))


def test_b35_p5_mind_codes_closed_list_has_word_reset_pc():
    assert kpp.MIND_CODES == ("need_uac", "need_selfrun_pc", "need_q_answer", "block_ready", "block_red",
                              "audit_needed", "word_reset_pc")
    assert kpp.ACTIONS == ("SELFRUN", "RUN", "STAGE", "PROMOTE", "MIND_ASK")
    with pytest.raises(ValueError):
        kpp.canonical("RUN", "../b35")


def test_b35_p5_receipt_has_no_free_text_path_or_word(env):
    for bad in ({"code": "ok because x"}, {"block": "b35/../x"}, {"pkg_sha16": "C:\\app"}, {"action": "RUN; del"}):
        kw = dict(block="b35", action="RUN", result="GREEN", code="ok", pkg_sha16="a" * 16, duration_s=1,
                  time_utc="2026-12-02 09:00:00 UTC")
        kw.update(bad)
        with pytest.raises(kpp.ReceiptError):
            kpp.build_receipt(**kw)


# ---- wiring in the REAL bot.main(): group -2 = UNSUP guard + KPP text gate, KPP press first in group 0
def test_b35_p5_bot_main_wiring(monkeypatch):
    from telegram.ext import Application, ExtBot
    got = {}
    monkeypatch.setattr(Application, "run_polling", lambda self, *a, **k: got.setdefault("app", self))

    async def fake_post(self, endpoint, *a, **k):
        return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"} if endpoint == "getMe" else True
    monkeypatch.setattr(ExtBot, "_post", fake_post)
    monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
    bot.main()
    app = got["app"]
    assert [h.callback for h in app.handlers[-2]] == [bot.refuse_unsupported, kpp_bot.text_gate]
    cbs = [h for h in app.handlers[0] if type(h).__name__ == "CallbackQueryHandler"]
    assert cbs[0].callback is kpp_bot.on_press and cbs[1].callback is bot.handle_staging_callback
    assert "kpp" not in app.bot_data                         # opened lazily; kpp.db never created by the bot


def test_b35_p5_check1_stranger_refused_before_any_db_access(env):
    """Check 1 is the first gate: a stranger's press never reaches kpp.db (even a missing kpp.db is not touched)."""
    c = card(env)
    env.db.unlink()
    d = env.k.press(f"kp:{c.nonce}", user_id=STRANGER, chat_id=OWNER, chat_type="private", owner_id=OWNER)
    assert d.code == "wrong_user" and not d.go and env.launcher.calls == []


def test_b35_p5_receipt_last_layer_scan_catches_what_the_field_checks_miss(monkeypatch):
    monkeypatch.setitem(kpp.RESULTS, "RED", "Traceback C:\\app")
    with pytest.raises(kpp.ReceiptError):
        kpp.build_receipt(block="b35", action="RUN", result="RED", code="script_red", pkg_sha16="a" * 16,
                          duration_s=1, time_utc="2026-12-02 09:00:00 UTC")


# ============================================================================================ fix2 (Revizor D-06)
@pytest.mark.parametrize("who", [dict(user=STRANGER, chat=STRANGER), dict(user=OWNER, chat=OWNER, chat_type="group"),
                                 dict(user=OWNER, chat=-100500, chat_type="supergroup"),
                                 dict(user=OWNER, chat=STRANGER, chat_type="private")])
def test_fix2_d06_foreign_press_gets_no_answer_callback(env, who):
    """D-06: q.answer() only AFTER the owner / private / own-chat check: a foreign or forged press -> 0 API calls
    toward the presser (the receipt to the OWNER and the journal stay as in a02); nothing is launched."""
    c = card(env)
    context = ctx(env)
    q = bot_press(env, c, context, **who)
    assert q.answers == 0 and env.launcher.calls == []
    assert {cid for cid, _t, _k in context.bot.sent} <= {OWNER}


def test_fix2_d06_owner_press_is_answered_once(env):
    c = card(env)
    context = ctx(env)
    q = bot_press(env, c, context)
    assert q.answers == 1 and len(env.launcher.calls) == 1



# ============================================================================================ fix3 (Revizor r2 D-17)
@pytest.mark.parametrize("kind", ["kp", "kr"])
@pytest.mark.parametrize("who", [dict(user=STRANGER, chat=STRANGER), dict(user=STRANGER, chat=OWNER),
                                 dict(user=OWNER, chat=OWNER, chat_type="group"),
                                 dict(user=OWNER, chat=-100500, chat_type="supergroup"),
                                 dict(user=OWNER, chat=STRANGER, chat_type="private")])
def test_fix3_d17_foreign_press_never_edits_the_card(env, who, kind):
    """D-17: a foreign / forged press (launch or reject button) does not touch the card: 0 edit_message_reply_markup,
    0 edit_message_text (query or bot), 0 answer; Q1=[1]: exactly one receipt `wrong_user`, to the OWNER only; the
    owner's card stays valid and launches on the owner's own press."""
    c = card(env)
    context = ctx(env)
    bot_edits = []

    async def rec(*a, **k):
        bot_edits.append((a, k))
    context.bot.edit_message_text = rec
    context.bot.edit_message_reply_markup = rec
    q = FakeQuery(f"{kind}:{c.nonce}", **who)
    asyncio.run(kpp_bot.on_press(SimpleNamespace(callback_query=q), context))
    assert q.markup_edits == 0 and q.texts == [] and q.answers == 0 and bot_edits == []
    assert env.launcher.calls == []
    assert [cid for cid, _t, _k in context.bot.sent] == [OWNER]
    rs = receipts(context)
    assert len(rs) == 1 and "код wrong_user" in rs[0]
    q2 = bot_press(env, c, context)                          # the owner's own press still works on the same card
    assert q2.answers == 1 and q2.markup_edits == 1 and len(env.launcher.calls) == 1


# ============================================================================================ fix3 (Revizor r2 D-18)
@pytest.fixture
def real_bot(env, monkeypatch, tmp_path):
    """The REAL bot.main() (all handler groups: -3 stale, -2 UNSUP + KPP text gate, -1 report + _touch_activity, 0 ...)
    with a fake Telegram API; bot._touch_activity replaced BEFORE main() by a counting spy that calls the original,
    the sleep timer starts from 0.0 (no clock read by the test); the test env's kpp is the bot's kpp."""
    from telegram.ext import Application, ExtBot
    from test_b35_hygiene import _now
    r = SimpleNamespace(app=None, api=[], touches=[], now=_now)
    monkeypatch.setattr(Application, "run_polling", lambda self, *a, **k: setattr(r, "app", self))

    async def fake_post(self, endpoint, data=None, *a, **k):
        if endpoint == "getMe":
            return {"id": 999, "is_bot": True, "first_name": "oko", "username": "oko_bot"}
        d = dict(data or {})
        r.api.append((endpoint, {k: v for k, v in d.items() if isinstance(v, (str, int, float))}))
        if endpoint == "sendMessage":
            return {"message_id": len(r.api), "date": _now(), "text": str(d.get("text", "")),
                    "chat": {"id": d.get("chat_id"), "type": "private", "first_name": "op"}}
        return True
    monkeypatch.setattr(ExtBot, "_post", fake_post)
    monkeypatch.setattr(bot.oko_logger, "setup_logging", lambda *a, **k: None)
    monkeypatch.setattr(bot.config, "TELEGRAM_TOKEN", "123:TEST", raising=False)
    monkeypatch.setattr(bot.config, "ADMIN_USER_IDS", frozenset({OWNER}), raising=False)
    monkeypatch.setattr(bot.config, "OKO_HOST_USER_ID", str(OWNER), raising=False)
    monkeypatch.setenv("OKO_CONSENT_DB", str(tmp_path / "state" / "consent_bot.db"))
    orig = bot._touch_activity

    async def spy(update, context):
        r.touches.append(getattr(getattr(update, "effective_user", None), "id", None))
        return await orig(update, context)
    monkeypatch.setattr(bot, "_touch_activity", spy)
    monkeypatch.setitem(bot._sleep_state, "last_activity", 0.0)

    async def no_llm(*a, **k):
        r.api.append(("LLM", {}))
        return "ok"
    monkeypatch.setattr(bot, "_route_reply", no_llm)
    monkeypatch.setattr(bot, "process_logic", no_llm)
    bot.main()
    assert r.app is not None
    r.app.bot_data["kpp"] = env.k

    def feed(*dicts):
        from telegram import Update

        async def go():
            await r.app.initialize()
            try:
                for d in dicts:
                    await r.app.process_update(Update.de_json(d, r.app.bot))
            finally:
                await r.app.shutdown()
        asyncio.run(go())
    r.feed = feed
    return r


def _tg_text(uid, text, user=OWNER, chat_id=None, chat_type="private"):
    from test_b35_hygiene import _now
    chat = {"id": chat_id if chat_id is not None else user, "type": chat_type}
    chat.update({"first_name": "op"} if chat_type == "private" else {"title": "g"})
    return {"update_id": uid, "message": {"message_id": uid, "date": _now(), "chat": chat, "text": text,
                                          "from": {"id": user, "is_bot": False, "first_name": "op"}}}


def _tg_press(uid, data, user=OWNER):
    from test_b35_hygiene import _now
    return {"update_id": uid, "callback_query": {
        "id": str(uid), "chat_instance": "ci", "data": data, "from": {"id": user, "is_bot": False, "first_name": "op"},
        "message": {"message_id": 77, "date": _now(), "chat": {"id": user, "type": "private", "first_name": "op"},
                    "text": "x", "from": {"id": 999, "is_bot": True, "first_name": "oko"}}}}


@pytest.mark.parametrize("text", ["KPP SELFRUN b35", "/kpp RUN b35", "KPP FROBNICATE b35"])
def test_fix3_d18_owner_console_counts_as_activity_exactly_once(real_bot, text):
    """D-18 (M7): the owner's console command is stopped in group -2 (before group -1) -- it is still the Operator's
    live interaction: _touch_activity exactly once (not 0, not 2), last_activity moves; nothing else runs."""
    real_bot.feed(_tg_text(1, text))
    assert real_bot.touches == [OWNER] and bot._sleep_state["last_activity"] > 0.0
    assert ("LLM", {}) not in real_bot.api and [e for e, _d in real_bot.api].count("sendMessage") == 1


def test_fix3_d18_owner_promote_word_counts_as_activity_once_per_action(real_bot, env):
    """Card press (group -1 marks it) + the PROMOTE word (stopped in group -2, marked by the KPP gate): 2 actions ->
    exactly 2 marks, one each; the launch happens once."""
    c = _promote_ready(env)
    real_bot.feed(_tg_press(1, f"kp:{c.nonce}"))
    assert real_bot.touches == [OWNER]
    real_bot.feed(_tg_text(2, WORD))
    assert real_bot.touches == [OWNER, OWNER] and len(env.launcher.calls) == 1
    assert ("deleteMessage" in [e for e, _d in real_bot.api]) and ("LLM", {}) not in real_bot.api


def test_fix3_d18_owner_word_out_of_turn_counts_once(real_bot):
    real_bot.feed(_tg_text(1, WORD))
    assert real_bot.touches == [OWNER] and bot._sleep_state["last_activity"] > 0.0
    assert ("LLM", {}) not in real_bot.api


def test_fix3_d18_owner_ordinary_text_still_once_via_group_minus_1(real_bot):
    """Not stopped by the KPP gate -> the gate adds nothing; group -1 marks it once (the D-02 contract stays)."""
    real_bot.feed(_tg_text(1, "привет, как дела"))
    assert real_bot.touches == [OWNER] and bot._sleep_state["last_activity"] > 0.0


@pytest.mark.parametrize("who", [dict(user=STRANGER), dict(user=OWNER, chat_id=STRANGER)])
@pytest.mark.parametrize("text", ["KPP SELFRUN b35", WORD])
def test_fix3_d18_foreign_console_or_word_marks_nothing(real_bot, env, who, text):
    """A stranger (or a forged private chat that is not the owner's): 0 marks by the KPP gate; the sleep timer does
    not move; nothing is launched and no card goes to the stranger."""
    real_bot.feed(_tg_text(1, text, **who))
    assert bot._sleep_state["last_activity"] == 0.0 and env.launcher.calls == []
    stopped = text.startswith("KPP")
    if stopped:                                   # stopped in group -2: group -1 is not reached, the gate adds 0
        assert real_bot.touches == []
    assert all(d.get("chat_id") in (None, OWNER) for _e, d in real_bot.api)


def test_fix3_d18_owner_console_in_a_group_marks_nothing(real_bot, env):
    real_bot.feed(_tg_text(1, "KPP SELFRUN b35", chat_id=-100500, chat_type="supergroup"))
    assert bot._sleep_state["last_activity"] == 0.0 and env.launcher.calls == []
    assert [e for e, _d in real_bot.api if e == "sendMessage"] == []
