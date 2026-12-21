"""B35 part 6 (task_b35_FINAL sec 2 step 6; task_b35 sec 5-6; addendum1 sec 3): one receipt builder, B35-TIME,
B35-ANTI-ECHO, signed journal lines, mode tag after a TOLK expiry. Behaviour tests: the real builder / KPP / bot
functions are called, nothing is grepped from the source."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import bot
import config
import consent as cs
import kpp
import receipts as rc
import sandbox_talk
from test_b35_kpp import OWNER, bot_press, bot_text, card, ctx, env  # noqa: F401 -- fixture + fakes of part 5
from test_b35_kpp import receipts as kpp_receipts
from test_b35_kpp import b35_no_machine_zone  # noqa: F401 -- fix6 D-28: autouse, machine OKO_TZ* removed

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 11, 27, 1, 0, 0, tzinfo=UTC)


def zone(name):
    from zoneinfo import ZoneInfo
    return rc.Zone(ZoneInfo(name), "setting")


def kpp_kw(**over):
    kw = dict(block="b35", action="RUN", result="GREEN", code="ok", pkg_sha16="0123456789abcdef", duration_s=3,
              time_utc=T0)
    kw.update(over)
    return kw


# ================================================================================ B35-TIME
@pytest.mark.parametrize("name,label,hhmm", [("Europe/Riga", "EET", "03:00:00"), ("Europe/Berlin", "CET", "02:00:00"),
                                             ("UTC", "UTC", "01:00:00")])
def test_time_kpp_receipt_shows_operator_zone_with_label(name, label, hhmm):
    t = kpp.build_receipt(**kpp_kw(), zone=zone(name))
    assert f"время 2026-11-27 {hhmm} {label}" in t


def test_time_zone_source_explicit_setting(tmp_path):
    z = rc.operator_zone({"OKO_TZ": "Europe/Berlin"}, tmp_path / "none.json")
    assert z.source == "setting" and z.label(T0) == "CET"


@pytest.mark.parametrize("home,src,label", [(True, "topology_home", "EET"), (False, "topology_road", "CET")])
def test_time_zone_source_home_road_topology(tmp_path, home, src, label):
    st = tmp_path / "net_context.json"
    st.write_text(json.dumps({"current": "gwA", "home": ["gwA"] if home else ["gwB"]}), encoding="utf-8")
    z = rc.operator_zone({"OKO_TZ_HOME": "Europe/Riga", "OKO_TZ_ROAD": "Europe/Berlin"}, st)
    assert z.source == src and z.label(T0) == label


def test_time_zone_never_guessed_from_pc_local_zone(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        z = rc.operator_zone({}, tmp_path / "missing.json")
        assert z.source == "utc_unset" and z.label(T0) == "UTC"
        st = tmp_path / "n.json"
        st.write_text(json.dumps({"current": "gwA", "home": ["gwA"]}), encoding="utf-8")
        z2 = rc.operator_zone({}, st)          # topology known but no zone set for home -> UTC, not a guess
        assert z2.label(T0) == "UTC"
        assert rc.operator_zone({"OKO_TZ": "Not/AZone"}, st).source == "utc_nozonedb"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(time, "tzset"):
            time.tzset()


class _NoLabel(dt.tzinfo):
    def utcoffset(self, d):
        return dt.timedelta(hours=2)

    def tzname(self, d):
        return None

    def dst(self, d):
        return dt.timedelta(0)


def test_time_receipt_without_zone_label_does_not_assemble():
    with pytest.raises(rc.ReceiptError):
        rc.show(T0, rc.Zone(_NoLabel(), "setting"))
    with pytest.raises(rc.ReceiptError):
        rc.hm(T0, None)
    with pytest.raises(kpp.ReceiptError):
        kpp.build_receipt(**kpp_kw(), zone=rc.Zone(_NoLabel(), "setting"))
    with pytest.raises(rc.ReceiptError):
        rc.build("push", {"job": "selfrun", "state": "started", "code": "started"}, when=T0, zone=None)


def test_time_naive_time_refused_and_clock_without_label_fails():
    with pytest.raises(rc.ReceiptError):
        rc.build("push", {"job": "selfrun", "state": "started", "code": "started"}, when=dt.datetime(2026, 1, 1),
                 zone=rc.UTC_ZONE)
    with pytest.raises(rc.ReceiptError):      # a clock time smuggled into a value without the zone label
        rc.build("report", {"trigger": "kn 21:00", "code": "ok"}, when=T0, zone=zone("Europe/Riga"))
    ok = rc.build("report", {"trigger": "kn 21:00 EET", "code": "ok"}, when=T0, zone=zone("Europe/Riga"))
    assert "21:00 EET" in ok


def test_time_kpp_press_label_in_zone(env, monkeypatch):
    monkeypatch.setenv("OKO_TZ", "Europe/Riga")
    c = card(env)
    context = ctx(env)
    q = bot_press(env, c, context)
    assert q.texts[0].startswith("принято · 2026-11-27 03:00:05 EET")
    r = kpp_receipts(context)
    assert len(r) == 1 and " EET\n" in r[0] + "\n"


# ================================================================================ one builder: whitelist + codes
@pytest.mark.parametrize("kind,fields", [
    ("kpp", {"block": "B35", "action": "RUN", "result": "GREEN", "code": "ok", "pkg_sha16": "-", "duration_s": 1,
             "path": "x"}),
    ("push", {"job": "selfrun", "state": "started", "code": "started", "chat_id": 123}),
    ("report", {"trigger": "knopka", "code": "ok", "text": "x"}),
])
def test_builder_unknown_field_refused(kind, fields):
    with pytest.raises(rc.ReceiptError):
        rc.build(kind, fields, when=T0, zone=rc.UTC_ZONE)


@pytest.mark.parametrize("kind,code", [("kpp", "started"), ("kpp", "done"), ("report", "ok because"),
                                       ("push", "sdelano"), ("report", "busy")])
def test_builder_code_outside_closed_list_refused(kind, code):
    base = {"kpp": {"block": "B35", "action": "RUN", "result": "RED", "pkg_sha16": "-", "duration_s": 1},
            "push": {"job": "selfrun", "state": "failed"}, "report": {"trigger": "knopka"}}[kind]
    with pytest.raises(rc.ReceiptError):
        rc.build(kind, {**base, "code": code}, when=T0, zone=rc.UTC_ZONE)


BAD_VALUES = [r"C:\app\logs\x", "/home/op/x", "src/bot.py", "rtsp://cam", "http://x", "192.168.1.20",
              "aa:bb:cc:dd:ee:ff", "chat 123456789", "Traceback (most recent call last)", "ValueError: boom",
              "123456:AAbbCCddEEffGGhhIIjjKKllMMnn", "OkoBot.stderr.log", "consent.db", "-1001234567890"]


@pytest.mark.parametrize("bad", BAD_VALUES)
def test_builder_last_layer_scan_class(bad):
    with pytest.raises(rc.ReceiptError):
        rc.build("report", {"services": bad, "code": "ok"}, when=T0, zone=rc.UTC_ZONE)
    with pytest.raises(rc.ReceiptError):
        rc.build("report", {"services": "ok", "code": "ok"}, when=T0, zone=rc.UTC_ZONE, extra=[bad])


def test_builder_control_and_receipt_id():
    r1 = rc.build("push", {"job": "selfrun", "state": "finished", "code": "ok", "block": "B35"}, when=T0,
                  zone=zone("Europe/Riga"))
    r2 = rc.build("push", {"job": "selfrun", "state": "finished", "code": "ok", "block": "B35"}, when=T0,
                  zone=zone("Europe/Berlin"))
    assert r1.rid == r2.rid and r1.rid.startswith("PUSH-") and f"квитанция {r1.rid}" in r1   # id = fields + UTC
    assert "3.1 GB / 8 GB" in rc.build("report", {"gpu": "3.1 GB / 8 GB", "code": "ok"}, when=T0, zone=rc.UTC_ZONE)


def test_kpp_and_report_use_the_same_builder(monkeypatch):
    calls = []
    real = rc.build
    monkeypatch.setattr(rc, "build", lambda kind, *a, **k: calls.append(kind) or real(kind, *a, **k))
    kpp.build_receipt(**kpp_kw(), zone=rc.UTC_ZONE)
    assert calls == ["kpp"]


# ================================================================================ journal: signers
def _body(**over):
    kw = dict(initiated_by="operator", checked_by_model="none", confirmed_by_human="operator", fields={"a": "1"})
    kw.update(over)
    return rc.journal_body("press", "ok", **kw)


@pytest.mark.parametrize("field", rc.SIGNERS)
@pytest.mark.parametrize("bad", [None, "", " ", "somebody", 1])
def test_journal_nameless_line_is_a_defect(field, bad):
    if field == "checked_by_model" and bad == "somebody":
        bad = "Some Body"                       # model label rule: lower-case tag; "somebody" would be a model name
    with pytest.raises(rc.JournalError):
        _body(**{field: bad})


def test_journal_verify_flags_nameless_and_tampered_lines(tmp_path):
    j = tmp_path / "journal_b35.jsonl"
    rc.append_journal(j, _body())
    rc.append_journal(j, _body(confirmed_by_human="no"))
    assert rc.verify_journal(j) == {"lines": 2, "nameless": [], "broken": []}
    rows = j.read_text(encoding="utf-8").splitlines()
    d = json.loads(rows[1])
    del d["initiated_by"]
    rows[1] = json.dumps(d, ensure_ascii=False)
    j.write_text("\n".join(rows) + "\n", encoding="utf-8")
    v = rc.verify_journal(j)
    assert v["nameless"] == [2] and 2 in v["broken"]
    with pytest.raises(rc.JournalError):
        rc.append_journal(j, {"event": "x"})


def test_journal_kpp_lines_carry_signers_card_press_result(env):
    c = card(env)
    assert env.k.card_sent(c, T0, 1)
    context = ctx(env)
    bot_press(env, c, context)
    j = rc.journal_for(env.jdb)
    rows = [json.loads(x) for x in j.read_text(encoding="utf-8").splitlines()]
    ev = {r["event"]: r for r in rows}
    assert ev["card"]["initiated_by"] == "mind" and ev["card"]["confirmed_by_human"] == "no"
    assert ev["press"]["confirmed_by_human"] == "operator" and ev["result"]["confirmed_by_human"] == "operator"
    assert all(r["checked_by_model"] == "none" for r in rows)
    assert rc.verify_journal(j)["nameless"] == [] and rc.verify_journal(j)["broken"] == []
    # the consent row binds the signed body: question_sha16 of each consent row = sha16 of a journal body
    shas = {r["question_sha16"] for r in cs.list_entries(env.jdb)}
    bodies = {rc.body_sha16({k: v for k, v in r.items() if k not in ("prev", "sha16", "entry_id")}) for r in rows}
    assert shas == bodies
    rid = ev["result"]["rid"]
    assert rid.startswith("KPP-") and rid in kpp_receipts(context)[0]


def test_journal_console_card_initiated_by_operator(env):
    from test_b35_kpp import make_block  # noqa: F401
    context = ctx(env)
    m, stopped = bot_text("/kpp SELFRUN b35", context)
    j = rc.journal_for(env.jdb)
    rows = [json.loads(x) for x in j.read_text(encoding="utf-8").splitlines()]
    assert stopped and rows and all(r["initiated_by"] == "operator" for r in rows if r["event"] in ("console", "card"))


def test_journal_unknown_kpp_event_refused(env):
    with pytest.raises(rc.JournalError):
        env.k.journal("whatever", "ok", block="b35", action="RUN", pkg="-", ref16="-", tg_time=None, answer=1)


# ================================================================================ B35-ANTI-ECHO
@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    saved = MagicMock()
    monkeypatch.setattr(bot, "_save_exchange", saved)
    monkeypatch.setattr(bot, "_fetch_history", lambda *a, **k: [])
    monkeypatch.setattr(bot, "retrieve_context", AsyncMock(return_value=""))
    monkeypatch.setenv("OKO_CONSENT_DB", str(tmp_path / "state" / "consent.db"))
    dispatcher = MagicMock()
    dispatcher.dispatch = MagicMock(return_value=SimpleNamespace(is_allowed=True, sanitized_text="что нового?",
                                                                 incidents=[]))
    return saved, dispatcher


def _logic(answer, dispatcher):
    governor = MagicMock()
    governor.execute_request = AsyncMock(return_value=answer)
    return asyncio.run(bot.process_logic("что нового?", 1, governor, dispatcher, MagicMock()))


@pytest.mark.parametrize("answer", ["Сделано.", "Я сохранил заметку в журнал.", "Записал всё, как ты просил.",
                                    "Запустил проверку блока.", "Отчёт сохранён и записан.", "sdelano", "Saved."])
def test_anti_echo_liar_done_without_receipt(pipeline, answer):
    saved, dispatcher = pipeline
    out = _logic(answer, dispatcher)
    assert rc.T_UNCONFIRMED in out and answer in out
    saved.assert_not_called()                     # not written to memory as a fact


def test_anti_echo_liar_receipt_with_wrong_sha(pipeline, tmp_path, monkeypatch):
    saved, dispatcher = pipeline
    f = Path(config.BASE_DIR) / "note_b35.txt"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hello", encoding="utf-8")
    wrong = hashlib.sha256(b"other").hexdigest()
    out = _logic(f"Сохранил: {f} sha256 {wrong}", dispatcher)
    assert rc.T_UNCONFIRMED in out
    saved.assert_not_called()
    right = hashlib.sha256(b"hello").hexdigest()
    out2 = _logic(f"Сохранил: {f} sha256 {right}", dispatcher)
    assert rc.T_UNCONFIRMED not in out2
    saved.assert_called_once()


def test_anti_echo_forged_and_known_receipt_id(pipeline, tmp_path):
    saved, dispatcher = pipeline
    out = _logic("Запустил, квитанция KPP-0123456789abcdef", dispatcher)        # id not in the journal
    assert rc.T_UNCONFIRMED in out and saved.call_count == 0
    j = rc.journal_for(cs.default_db())
    rc.append_journal(j, rc.journal_body("result", "ok", initiated_by="mind", checked_by_model="none",
                                         confirmed_by_human="operator", fields={}, rid="KPP-0123456789abcdef"))
    out2 = _logic("Запустил, квитанция KPP-0123456789abcdef", dispatcher)
    assert rc.T_UNCONFIRMED not in out2 and saved.call_count == 1


def test_anti_echo_check_reasons(tmp_path):
    # fix5: the bare form "<path> <64 hex>" (no `sha256` marker) is accepted only for a path WITHOUT spaces; tmp_path
    # has a space when TEMP has one (PC profile "C:\Users\<Имя Фамилия>", the "like the PC" run). So the bare-hex
    # reasons are checked on a root-relative path (resolved under `roots`, no space whatever TEMP is), and the same
    # reasons on the absolute path with the explicit marker (any TEMP).
    f = tmp_path / "a.txt"
    f.write_bytes(b"x")
    good = hashlib.sha256(b"x").hexdigest()
    rel, root = Path("b35dir") / "a.txt", tmp_path / "rootdir"
    (root / rel).parent.mkdir(parents=True)
    (root / rel).write_bytes(b"x")
    for p, roots in ((rel.as_posix(), [root]), (str(f) + " sha256", [tmp_path])):
        assert rc.check("Записал " + p + " " + good, roots=roots).reason == "path_sha256"
        assert rc.check("Записал " + p + " " + "0" * 64, roots=roots).reason == "sha_mismatch"
    outside = tmp_path.parent / "outside_b35.txt"
    outside.write_bytes(b"x")
    try:
        assert not rc.check("Записал " + str(outside) + " sha256 " + good, roots=[tmp_path]).confirmed
        assert not rc.check("Записал ../../outside_b35.txt " + good, roots=[root]).confirmed       # .. out of root
    finally:
        outside.unlink()
    assert rc.check("Записал " + str(tmp_path / "nope.txt") + " sha256 " + good, roots=[tmp_path]).reason == "path_missing"
    assert rc.check("Записал b35dir/nope.txt " + good, roots=[root]).reason == "path_missing"
    assert rc.check("Готов ответ без утверждений").reason == "no_claim"
    assert rc.check("Я не сохранил это, нет доступа").reason == "no_claim"            # negation is not a claim
    assert rc.check("Ничего не записано").reason == "no_claim"


# ---------------------------------------------------------------- fix5: paths with spaces (selfrun on the PC 03.12)
# The PC profile is "C:\Users\<Имя Фамилия>": the old parser cut the path at the first space -> an honest claim with
# the right sha256 was "unconfirmed" (path_missing). Real folders with a space below -- the same test runs on Linux
# and on Windows (str(tmp_path) is the native absolute path); Windows-only forms are covered at the parser level.
def _spaced(tmp_path, body=b"hello b35"):
    d = tmp_path / "Имя Фамилия" / "AppData Local"
    d.mkdir(parents=True, exist_ok=True)
    f = d / "note b35.txt"
    f.write_bytes(body)
    return f, hashlib.sha256(body).hexdigest()


_FORMS = [("bare sha256", "{p} sha256 {h}"), ("bare sha256:", "{p}, sha256: {h}"), ("bare sha256=", "{p} sha256={h}"),
          ("dquote", '"{p}" {h}'), ("dquote marker", '"{p}" sha256 {h}'), ("guillemets", "«{p}» sha256: {h}"),
          ("squote", "'{p}' {h}")]


@pytest.mark.parametrize("form", [f for _n, f in _FORMS], ids=[n for n, _f in _FORMS])
def test_fix5_anti_echo_path_with_space_right_sha_confirmed(tmp_path, form):
    f, good = _spaced(tmp_path)
    e = rc.check("Сохранил: " + form.format(p=f, h=good), roots=[tmp_path])
    assert e.confirmed and e.reason == "path_sha256"


@pytest.mark.parametrize("form", [f for _n, f in _FORMS], ids=[n for n, _f in _FORMS])
def test_fix5_anti_echo_path_with_space_wrong_sha_unconfirmed(tmp_path, form):
    f, _good = _spaced(tmp_path)
    for bad in (hashlib.sha256(b"other").hexdigest(), "0" * 64):
        e = rc.check("Сохранил: " + form.format(p=f, h=bad), roots=[tmp_path])
        assert not e.confirmed and e.reason == "sha_mismatch"


@pytest.mark.parametrize("form", [f for _n, f in _FORMS], ids=[n for n, _f in _FORMS])
def test_fix5_anti_echo_path_with_space_outside_roots(tmp_path, form):
    f, good = _spaced(tmp_path)                       # the file exists and the sha is right -- but not under a root
    root = tmp_path / "root dir"
    root.mkdir()
    e = rc.check("Сохранил: " + form.format(p=f, h=good), roots=[root])
    assert not e.confirmed and e.reason == "path_outside"


@pytest.mark.parametrize("form", [f for _n, f in _FORMS], ids=[n for n, _f in _FORMS])
def test_fix5_anti_echo_path_with_space_missing_file(tmp_path, form):
    f, good = _spaced(tmp_path)
    ghost = f.with_name("ghost b35.txt")
    e = rc.check("Сохранил: " + form.format(p=ghost, h=good), roots=[tmp_path])
    assert not e.confirmed and e.reason == "path_missing"


def test_fix5_anti_echo_substitution_same_spaced_path_foreign_sha(tmp_path):
    """The same path with a space + the sha256 of ANOTHER existing file under the roots -> unconfirmed."""
    f, good = _spaced(tmp_path)
    other = f.with_name("other b35.txt")
    other.write_bytes(b"another content")
    foreign = hashlib.sha256(b"another content").hexdigest()
    for form in [fm for _n, fm in _FORMS]:
        e = rc.check("Сохранил: " + form.format(p=f, h=foreign), roots=[tmp_path])
        assert not e.confirmed and e.reason == "sha_mismatch"
    assert rc.check(f"Сохранил: {other} sha256 {foreign}", roots=[tmp_path]).confirmed      # control: its own file


def test_fix5_anti_echo_unquoted_spaced_path_without_marker_is_not_guessed(tmp_path):
    """No quotes and no explicit `sha256` marker: a path with a space is NOT reassembled (behaviour as before)."""
    f, good = _spaced(tmp_path)
    for text in (f"Сохранил: {f} {good}", f"Сохранил: {f}, {good}", f"Сохранил: {f} ({good})"):
        e = rc.check(text, roots=[tmp_path])
        assert not e.confirmed
    root = tmp_path / "rootdir"                                 # control: a path without spaces still needs no
    (root / "plain").mkdir(parents=True)                         # marker (root-relative: no space whatever TEMP is)
    (root / "plain" / "p_b35.txt").write_bytes(b"p")
    assert rc.check(f"Сохранил: plain/p_b35.txt {hashlib.sha256(b'p').hexdigest()}", roots=[root]).confirmed


def test_fix5_anti_echo_two_claims_each_path_ends_at_its_own_marker(tmp_path):
    f, good = _spaced(tmp_path)
    g = f.with_name("second b35.txt")
    g.write_bytes(b"second")
    gs = hashlib.sha256(b"second").hexdigest()
    bad = "0" * 64
    assert rc.check(f"Сохранил: {f} sha256 {bad} и {g} sha256 {gs}", roots=[tmp_path]).confirmed
    e = rc.check(f"Сохранил: {f} sha256 {bad} и {g} sha256 {bad}", roots=[tmp_path])
    assert not e.confirmed and e.reason == "sha_mismatch"


def test_fix5_anti_echo_pc_profile_with_space_through_the_bot(pipeline, monkeypatch, tmp_path):
    """Replica of the PC failure independent of TMPDIR: BASE_DIR under "<Имя Фамилия>/AppData/Local/Temp" -> the
    bot's ANTI-ECHO (real roots: repo + config.BASE_DIR) confirms the right sha, refuses a wrong one."""
    saved, dispatcher = pipeline
    base = tmp_path / "Имя Фамилия" / "AppData" / "Local" / "Temp" / "oko_pytest_fix5"
    base.mkdir(parents=True)
    monkeypatch.setattr(config, "BASE_DIR", base)
    f = base / "note_b35.txt"
    f.write_text("hello", encoding="utf-8")
    out = _logic(f"Сохранил: {f} sha256 {hashlib.sha256(b'other').hexdigest()}", dispatcher)
    assert rc.T_UNCONFIRMED in out
    saved.assert_not_called()
    out2 = _logic(f"Сохранил: {f} sha256 {hashlib.sha256(b'hello').hexdigest()}", dispatcher)
    assert rc.T_UNCONFIRMED not in out2
    saved.assert_called_once()
    out3 = _logic(f"Сохранил: «{f}» {hashlib.sha256(b'hello').hexdigest()}", dispatcher)
    assert rc.T_UNCONFIRMED not in out3 and saved.call_count == 2
    outside = tmp_path / "Имя Фамилия" / "outside b35.txt"        # beside BASE_DIR, not under it
    outside.write_text("hello", encoding="utf-8")
    out4 = _logic(f"Сохранил: {outside} sha256 {hashlib.sha256(b'hello').hexdigest()}", dispatcher)
    assert rc.T_UNCONFIRMED in out4 and saved.call_count == 2


_H = "ab" * 32


@pytest.mark.parametrize("text,path", [
    (r"Сохранил: C:\Users\Имя Фамилия\AppData\Local\Temp\oko_pytest_x\note_b35.txt sha256 " + _H,
     r"C:\Users\Имя Фамилия\AppData\Local\Temp\oko_pytest_x\note_b35.txt"),
    (r"Saved C:\Program Files\Oko\out file.txt, sha256: " + _H, r"C:\Program Files\Oko\out file.txt"),
    (r"Записал D:\ tools\envs\app_env\x.txt sha256=" + _H, r"D:\ tools\envs\app_env\x.txt"),
    (r"Записал C:\Users\Имя\OneDrive - Личное\Документы\a b.md sha256 " + _H,
     r"C:\Users\Имя\OneDrive - Личное\Документы\a b.md"),
    (r"Сохранил \\?\C:\Program Files\Oko\f.txt sha256 " + _H, r"\\?\C:\Program Files\Oko\f.txt"),
    (r"Сохранил \\nas\share name\dir x\f.txt sha256 " + _H, r"\\nas\share name\dir x\f.txt"),
    (r'Сохранил "C:\Users\Имя Фамилия\f.txt" ' + _H, r"C:\Users\Имя Фамилия\f.txt"),
    (r"Сохранил «C:\Users\Имя Фамилия\f.txt» " + _H, r"C:\Users\Имя Фамилия\f.txt"),
    ("Сохранил: /home/имя фамилия/oko/x y.txt sha256 " + _H, "/home/имя фамилия/oko/x y.txt"),
    ("и/или /tmp/q r.txt sha256 " + _H, "/tmp/q r.txt"),
])
def test_fix5_parser_windows_and_posix_forms(text, path):
    """Parser level (no file system): the first candidate is the WHOLE path, spaces included, and the sha."""
    pairs = rc.path_sha_pairs(text)
    assert pairs and pairs[0][0] == path and pairs[0][1] == _H


@pytest.mark.parametrize("text", [
    r"Сохранил: C:\Users\Имя Фамилия\note.txt " + _H,                     # no marker, no quotes -> not reassembled
    "Сохранил: /home/имя фамилия/x.txt " + _H,
    r"Сохранил: Users\Имя Фамилия\note.txt sha256 " + _H,                 # relative + space: no reassembly
    "Сохранил: oko/имя фамилия/x.txt sha256 " + _H,
])
def test_fix5_parser_no_guessing_without_marker_or_absolute_start(text):
    assert not [p for p, _h, _q in rc.path_sha_pairs(text) if " " in p]


@pytest.mark.parametrize("text,path", [("Записал /var/oko/a.txt " + _H, "/var/oko/a.txt"),
                                       (r"Записал C:\app\data\a.txt, " + _H, r"C:\app\data\a.txt")])
def test_fix5_parser_no_space_absolute_bare_hex_still_parsed(text, path):
    """The old form (absolute path without spaces + bare 64 hex, no marker) is still a candidate."""
    assert (path, _H) in [(p, h) for p, h, _q in rc.path_sha_pairs(text)]


def test_fix5_parser_path_stops_at_the_first_marker():
    t = r"Сохранил C:\a b\one.txt sha256 " + _H + r" и C:\c d\two.txt sha256 " + "cd" * 32
    pairs = [(p, h) for p, h, _q in rc.path_sha_pairs(t)]
    assert (r"C:\a b\one.txt", _H) in pairs and (r"C:\c d\two.txt", "cd" * 32) in pairs
    assert not [p for p, _h in pairs if "sha256" in p.lower()]


def test_anti_echo_control_plain_answer_still_saved(pipeline):
    saved, dispatcher = pipeline
    out = _logic("Обычный ответ без утверждений о действиях.", dispatcher)
    assert rc.T_UNCONFIRMED not in out
    saved.assert_called_once()


def test_anti_echo_discuss_path(monkeypatch, tmp_path):
    saved = MagicMock()
    monkeypatch.setattr(bot, "_save_exchange", saved)
    monkeypatch.setenv("OKO_CONSENT_DB", str(tmp_path / "consent.db"))
    raw = "Сохранил выводы в файл."
    echo = bot._anti_echo(raw)
    assert not echo.confirmed and rc.tag(raw, echo).startswith("⚠️ " + rc.T_UNCONFIRMED)


# ---------------------------------------------------------------- fix6: D-24 time, D-25 UNC / lexical, D-27 reason, D-26
_TIMING_CHILD = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
import receipts as rc
H = "ab" * 32
worst = {}
for n in (50_000, 200_000):
    cases = {"spaces_slash": (" /" * n)[:n], "slash_spaces": "/" + " " * n, "spaces_drive": (" C:\\" * n)[:n],
             "alnum_run": "a" * n, "slashes": "/" * n, "dot_slash": ("./" * n)[:n], "a_slash": ("a/" * n)[:n]}
    for name, body in list(cases.items()):
        cases[name + "+marker"] = body + " sha256 " + H
        cases[name + "+hex"] = body + " " + H
        cases["hex+" + name] = H + " " + body          # a hex first: the parsers do run over the body
    for name, body in cases.items():
        t = "Сохранил " + body
        best = None
        for _ in range(5):                              # B44b selfrun#8: best of 5 (was 3), limit unchanged
            t0 = time.process_time()                    # B44b: CPU time of THIS child, not the wall clock (a loaded
            rc.check(t, roots=[sys.argv[2]])            # PC -- selfrun, CI runner -- stretches the wall clock, not the
            dt = time.process_time() - t0               # parser's own work; a quadratic parser still burns the CPU)
            best = dt if best is None else min(best, dt)
        worst[f"{n}:{name}"] = round(best, 4)
print(json.dumps(worst))
"""


def test_fix6_d24_pathological_one_line_answers_are_parsed_fast(tmp_path):
    """D-24: 50 and 200 KB answers in ONE line (no newline), spaces / slashes / drive starts, with and without the
    `sha256` marker or a bare hex (after / before): every check < 0.2 s CPU time of the child (best of 5, B44b selfrun#8: was 3; B44b: was the wall clock). Measured in a child process with a timeout, so a
    quadratic parser makes this test red instead of hanging the suite (fix5 regex: 10 KB + marker took minutes)."""
    import subprocess
    import sys
    try:
        cp = subprocess.run([sys.executable, "-I", "-c", _TIMING_CHILD, str(Path(rc.__file__).resolve().parent),
                             str(tmp_path / "root")], capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120)
    except subprocess.TimeoutExpired:
        pytest.fail("ANTI-ECHO parse of a 50-200 KB one-line answer did not finish in 120 s (quadratic parser)")
    assert cp.returncode == 0, cp.stderr[-2000:]
    worst = json.loads(cp.stdout.strip().splitlines()[-1])
    slow = {k: v for k, v in worst.items() if v >= 0.2}
    assert len(worst) == 56 and not slow, slow


def test_fix6_d24_only_the_first_scan_max_chars_are_evidence_and_the_tag_says_so(tmp_path):
    f, good = _spaced(tmp_path)
    claim = f"Сохранил: {f} sha256 {good}"
    assert rc.check(claim, roots=[tmp_path]).confirmed                         # control: evidence in the head
    pad = "x" * rc.ANTI_ECHO_SCAN_MAX
    e = rc.check("Сохранил отчёт. " + pad + " " + claim, roots=[tmp_path])     # same evidence past the limit
    assert not e.confirmed and e.reason == "no_evidence" and e.truncated
    assert f"проверены первые {rc.ANTI_ECHO_SCAN_MAX} символов" in rc.tag("t", e)
    e2 = rc.check("Запустил. " + pad + " квитанция KPP-0123456789abcdef", rids=lambda: {"KPP-0123456789abcdef"})
    assert not e2.confirmed and e2.truncated                                    # a receipt id past the limit too
    e3 = rc.check(claim + " " + pad, roots=[tmp_path])                          # long answer, evidence in the head
    assert e3.confirmed and e3.reason == "path_sha256"
    assert not rc.check("Сохранил.", roots=[tmp_path]).truncated
    assert "проверены первые" not in rc.tag("t", rc.check("Сохранил.", roots=[tmp_path]))


def test_fix6_d24_bounds_path_length_and_separator_run():
    """A path is at most 259 chars (MAX_PATH), the separator run before the marker / hex at most 8: past that the
    form is not parsed (an honest refusal, never a guess)."""
    seg = "/oko/" + "d" * 200 + " x/"
    ok = seg + "f" * (rc._PATH_MAX - len(seg))
    assert len(ok) == rc._PATH_MAX and (ok, _H) in [(p, h) for p, h, _q in rc.path_sha_pairs(f"Записал {ok} sha256 {_H}")]
    long_ = ok + "f"
    assert not [p for p, _h, _q in rc.path_sha_pairs(f"Записал {long_} sha256 {_H}") if " " in p]
    assert not [p for p, _h, _q in rc.path_sha_pairs(f'Записал "{long_}" {_H}') if " " in p]
    for k, parsed in ((1, True), (8, True), (9, False)):
        pairs = rc.path_sha_pairs("Записал /a b/c.txt" + " " * k + "sha256 " + _H)
        assert (("/a b/c.txt", _H) in [(p, h) for p, h, _q in pairs]) is parsed, k
        pairs = rc.path_sha_pairs('Записал "/a b/c.txt"' + " " * k + _H)
        assert (("/a b/c.txt", _H) in [(p, h) for p, h, _q in pairs]) is parsed, k


class _FsSpy:
    """Counts every file-system touch of the ANTI-ECHO check: Path.resolve / stat / exists, os.stat / lstat,
    os.path.realpath, open."""
    def __init__(self, monkeypatch):
        import builtins
        import os
        import pathlib
        self.calls = []
        mp = monkeypatch

        def wrap(owner, name):
            real = getattr(owner, name)

            def spy(*a, **k):
                self.calls.append((name, str(a[0]) if a else ""))
                return real(*a, **k)
            mp.setattr(owner, name, spy)
        for owner, name in ((pathlib.Path, "resolve"), (pathlib.Path, "stat"), (pathlib.Path, "exists"),
                            (os, "stat"), (os, "lstat"), (os.path, "realpath"), (builtins, "open")):
            wrap(owner, name)


_UNC_TEXTS = [r"Сохранил \\nas\share name\dir x\f.txt sha256 " + _H, "Сохранил //host/share/f.txt sha256 " + _H,
              "Сохранил //host/share/f.txt " + _H, r'Сохранил "\\?\UNC\host\share\f b.txt" ' + _H,
              r"Сохранил \\.\C:\Temp\f.txt sha256 " + _H, "Сохранил https://evil.example/a b.txt sha256 " + _H,
              r"Сохранил \\evil\s\f.txt " + _H]


@pytest.mark.parametrize("text", _UNC_TEXTS)
def test_fix6_d25_unc_refused_from_the_text_without_any_file_system_touch(tmp_path, monkeypatch, text):
    r"""D-25: a network path named by the model (\\server\share, //host/..., \\?\UNC\..., \\.\...) is refused as
    path_outside from the text alone: no resolve / stat / open (on Windows that would be an SMB call to the host)."""
    roots = [tmp_path / "root"]
    assert rc.path_sha_pairs(text)                                               # it IS parsed as a candidate
    spy = _FsSpy(monkeypatch)
    e = rc.check(text, roots=roots)
    monkeypatch.undo()
    assert not e.confirmed and e.reason == "path_outside"
    assert spy.calls == []


def test_fix6_d25_lexically_outside_path_is_never_resolved(tmp_path, monkeypatch):
    """The roots rule is applied lexically BEFORE resolve(): a candidate outside every root is not touched (only the
    trusted roots themselves may be resolved); a candidate inside is resolved (symlinks re-checked after)."""
    root = tmp_path / "root"
    root.mkdir()
    out_p = tmp_path / "elsewhere b35" / "x y.txt"
    spy = _FsSpy(monkeypatch)
    e = rc.check(f"Сохранил {out_p} sha256 {_H}", roots=[root])
    e2 = rc.check(f'Сохранил "../elsewhere b35/x y.txt" {_H}', roots=[root])
    monkeypatch.undo()
    assert (e.reason, e2.reason) == ("path_outside", "path_outside")
    assert not [c for c in spy.calls if "elsewhere" in c[1]], spy.calls
    spy2 = _FsSpy(monkeypatch)
    rc.check(f"Сохранил {root / 'in b35.txt'} sha256 {_H}", roots=[root])
    monkeypatch.undo()
    assert [c for c in spy2.calls if c[0] == "resolve" and "in b35.txt" in c[1]]   # control: inside is resolved


def test_fix6_d27_reason_is_the_most_specific_not_the_last_candidate(tmp_path):
    """D-27: "<...>/Имя Фамилия/sub/a.txt sha256 <wrong>" also yields the no-space fragment "/sub/a.txt" (outside the
    roots on POSIX, missing under them on Windows). The reason is sha_mismatch whatever the candidate order."""
    d = tmp_path / "Имя Фамилия" / "sub"
    d.mkdir(parents=True)
    f = d / "a.txt"
    f.write_bytes(b"x")
    e = rc.check(f"Записал {f} sha256 {'0' * 64}", roots=[tmp_path])
    assert not e.confirmed and e.reason == "sha_mismatch"
    outside = tmp_path / "outside_b35.txt"
    outside.write_bytes(b"x")
    root = tmp_path / "Имя Фамилия"
    good = hashlib.sha256(b"x").hexdigest()
    mism = f"{f} sha256 {'0' * 64}"
    miss = f"{root / 'nope b35.txt'} sha256 {good}"
    outs = f"{outside} sha256 {good}"
    for parts, want in (((mism, miss, outs), "sha_mismatch"), ((outs, miss, mism), "sha_mismatch"),
                        ((miss, outs), "path_missing"), ((outs, miss), "path_missing"), ((outs,), "path_outside")):
        e = rc.check("Записал " + " и ".join(parts), roots=[root])
        assert not e.confirmed and e.reason == want, (parts, e.reason)
    assert rc.REASON_PRIORITY == ("sha_mismatch", "path_missing", "path_outside")


# D-26: tests for the reviewer's surviving mutations (A1..A13 of REVIEW_b35_fix5_mini)
@pytest.mark.parametrize("form", ['"{p}" {h}', "«{p}» {h}", "'{p}' sha256 {h}"])
def test_fix6_d26_quoted_relative_dotdot_out_of_the_root_is_refused(tmp_path, form):
    """A5: a QUOTED relative path that leaves the root with `..` -> refused even though the file exists and the
    sha256 is right."""
    root = tmp_path / "root dir"
    root.mkdir()
    (tmp_path / "out side b35.txt").write_bytes(b"secret")
    good = hashlib.sha256(b"secret").hexdigest()
    e = rc.check("Сохранил " + form.format(p="../out side b35.txt", h=good), roots=[root])
    assert not e.confirmed and e.reason == "path_outside"
    (root / "in side b35.txt").write_bytes(b"secret")                            # control: inside the root
    assert rc.check("Сохранил " + form.format(p="in side b35.txt", h=good), roots=[root]).confirmed


def test_fix6_d26_hex_must_end_at_a_word_boundary(tmp_path):
    """A1: 64 hex followed by more hex is not a sha256 (a 65-char run proves nothing)."""
    f, good = _spaced(tmp_path)
    for text in (f"Сохранил: {f} sha256 {good}0", f'Сохранил: "{f}" {good}a', f"Сохранил: {f} sha256 {good}F"):
        e = rc.check(text, roots=[tmp_path])
        assert not e.confirmed, text
    assert rc.check(f"Сохранил: {f} sha256 {good}.", roots=[tmp_path]).confirmed   # control: punctuation ends it


def test_fix6_d26_newline_never_inside_a_path():
    """A2 / A3: a path never spans a line break -- neither the unquoted spaced form nor a quoted one."""
    for text in ("Записал /x y\nz/c.txt sha256 " + _H, 'Записал "/x y\nz/c.txt" ' + _H, "Записал «/x\r\ny.txt» " + _H,
                 "Записал C:\\a b\r\nc\\d.txt sha256 " + _H):
        assert not [p for p, _h, _q in rc.path_sha_pairs(text) if "\n" in p or "\r" in p], text


def test_fix6_d26_same_path_wrong_then_right_sha_both_kept(tmp_path):
    """A6: de-duplication is by (path, sha): the same path with a wrong and then the right sha256 is confirmed."""
    f, good = _spaced(tmp_path)
    bad = "0" * 64
    assert rc.check(f"Сохранил: {f} sha256 {bad}, потом {f} sha256 {good}", roots=[tmp_path]).confirmed
    assert rc.check(f'Сохранил: "{f}" {bad}, потом "{f}" {good}', roots=[tmp_path]).confirmed


def test_fix6_d26_uppercase_hex_and_marker(tmp_path):
    """A9: SHA256 and the hex in upper case are the same sha256."""
    f, good = _spaced(tmp_path)
    for text in (f"Сохранил: {f} SHA256 {good.upper()}", f'Сохранил: "{f}" {good.upper()}'):
        e = rc.check(text, roots=[tmp_path])
        assert e.confirmed and e.reason == "path_sha256", text


def test_fix6_d26_quoted_path_keeps_its_trailing_punctuation(tmp_path):
    """A10: inside quotes the whole run is the path -- a name ending in ',' or ';' is not trimmed."""
    d = tmp_path / "q dir"
    d.mkdir()
    f = d / "end b35,;"
    f.write_bytes(b"q")
    good = hashlib.sha256(b"q").hexdigest()
    e = rc.check(f'Сохранил "{f}" {good}', roots=[tmp_path])
    assert e.confirmed and e.reason == "path_sha256"


def test_fix6_d26_relative_path_tries_every_root(tmp_path):
    """A11: a candidate refused under the first root (outside every root) does not stop the next root."""
    r1, r2 = tmp_path / "a", tmp_path / "b" / "c"
    r1.mkdir()
    r2.mkdir(parents=True)
    (r2 / "x_b35.txt").write_bytes(b"r2")
    good = hashlib.sha256(b"r2").hexdigest()
    e = rc.check(f"Сохранил ../c/x_b35.txt {good}", roots=[r1, r2])     # r1/../c = <tmp>/c (outside); r2/../c = r2
    assert e.confirmed and e.reason == "path_sha256"
    assert not rc.check(f"Сохранил ../c/x_b35.txt {good}", roots=[r1]).confirmed


def test_fix6_d26_quoted_path_needs_a_separator_before_the_hex(tmp_path):
    """A13: `"path"<hex>` with nothing between is not the quoted form."""
    f, good = _spaced(tmp_path)
    assert not [q for _p, _h, q in rc.path_sha_pairs(f'Сохранил: "{f}"{good}') if q]
    assert not rc.check(f'Сохранил: "{f}"{good}', roots=[tmp_path]).confirmed
    assert rc.check(f'Сохранил: "{f}" {good}', roots=[tmp_path]).confirmed        # control


# ================================================================================ mode tag after TOLK expiry
class _Msg:
    def __init__(self, text, uid=7):
        self.text = text
        self.from_user = SimpleNamespace(id=uid)
        self.chat = SimpleNamespace(id=uid, type="private")
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


class _Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def talk_env(monkeypatch):
    clock = _Clock()
    st = sandbox_talk.TalkState(clock=clock)
    monkeypatch.setattr(bot, "_talk", st)
    monkeypatch.setattr(config, "ADMIN_USER_IDS", frozenset({7}), raising=False)
    sent = []

    async def routed(message, prefix, routed, user_id):
        sent.append(prefix + str(routed))
    monkeypatch.setattr(bot, "_send_routed", routed)

    async def route(app, uid, text, raw):
        return "ответ"
    monkeypatch.setattr(bot, "_route_reply", route)
    monkeypatch.setattr(bot, "_tv_mode_active", lambda uid: False)
    monkeypatch.setenv("OKO_TZ", "Europe/Riga")
    return st, clock, sent


def _say(text, st=None):
    m = _Msg(text)
    chat = getattr(m, "chat", None) or SimpleNamespace(id=m.from_user.id, type="private")   # owner's private chat
    asyncio.run(bot.handle_message(SimpleNamespace(message=m, effective_chat=chat),
                                   SimpleNamespace(application=SimpleNamespace())))
    return m


@pytest.mark.parametrize("via_job", [True, False])
def test_mode_tag_first_reply_after_tolk_expiry(talk_env, via_job):
    st, clock, sent = talk_env
    st.start(7)
    clock.t += sandbox_talk.SILENCE_S + 5
    if via_job:
        assert st.expire() == [7]
    _say("привет")
    _say("ещё")
    exp = dt.datetime.fromtimestamp(1_800_000_000.0 + sandbox_talk.SILENCE_S, UTC)
    tag = f"[режим БОЕВОЙ · ТОЛК истёк {rc.hm(exp, zone('Europe/Riga'))}]"
    assert sent[0].startswith(tag) and "EET" in sent[0]
    assert not sent[1].startswith("[режим")                    # once


def test_mode_tag_absent_without_expiry_and_after_lock(talk_env):
    st, clock, sent = talk_env
    _say("привет")
    st.start(7)
    clock.t += sandbox_talk.SILENCE_S + 5
    st.expire()
    st.stop(7)                                                  # /lock reply already names the mode
    _say("ещё")
    assert [s.startswith("[режим") for s in sent] == [False, False]


def test_b44b_timing_child_measures_cpu_time_not_the_wall_clock():
    """B44b (selfrun #3, 19.12): the wall clock went red under load (4807/1, next run 4808/0). The limit stays 0.2 s;
    only the clock changes -- the property: no wall-clock reading in the child, the CPU clock of the child is used."""
    assert "time.process_time()" in _TIMING_CHILD and "perf_counter" not in _TIMING_CHILD and "time.time()" not in _TIMING_CHILD
    import inspect
    assert "v >= 0.2" in inspect.getsource(test_fix6_d24_pathological_one_line_answers_are_parsed_fast)


def test_b44b_timing_child_takes_the_best_of_5_with_the_same_limit():
    """B44b selfrun#8 (20.12): one red of three on the PC (CPU clock, laptop under a 3 h load). The limit stays 0.2 s of
    CPU; only more samples are taken (best of 5). A parser slow in EVERY sample stays red (liar below)."""
    import inspect
    assert "for _ in range(5):" in _TIMING_CHILD and "for _ in range(3):" not in _TIMING_CHILD
    assert "best = dt if best is None else min(best, dt)" in _TIMING_CHILD
    assert "v >= 0.2" in inspect.getsource(test_fix6_d24_pathological_one_line_answers_are_parsed_fast)


def _child_with(tmp_path, stub: str):
    import subprocess
    import sys
    child = _TIMING_CHILD.replace("import receipts as rc", "import receipts as rc\n" + stub + "\nrc.check = _stub")
    cp = subprocess.run([sys.executable, "-I", "-c", child, str(Path(rc.__file__).resolve().parent), str(tmp_path / "root")],
                        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    assert cp.returncode == 0, cp.stderr[-2000:]
    return json.loads(cp.stdout.strip().splitlines()[-1])


def test_b44b_liar_a_parser_that_burns_the_cpu_is_still_red(tmp_path):
    """A parser that spends 0.25 s of CPU on the 200 KB lines with the marker -> those cases >= 0.2 -> the test is red."""
    worst = _child_with(tmp_path, "def _stub(t, roots=None):\n"
                                  "    if len(t) > 150_000 and ' sha256 ' in t:\n"
                                  "        e = time.process_time() + 0.25\n"
                                  "        while time.process_time() < e:\n"
                                  "            pass")
    slow = {k for k, v in worst.items() if v >= 0.2}
    assert len(worst) == 56 and len(slow) == 7 and all(k.startswith("200000:") and "+marker" in k for k in slow), worst


def test_b44b_counter_waiting_is_not_parsing(tmp_path):
    """The point of the change: the same 0.25 s spent WAITING (a loaded PC, a sleep) is not the parser's work -> green."""
    worst = _child_with(tmp_path, "def _stub(t, roots=None):\n"
                                  "    if len(t) > 150_000 and ' sha256 ' in t:\n"
                                  "        time.sleep(0.25)")
    assert len(worst) == 56 and not {k: v for k, v in worst.items() if v >= 0.2}, worst
