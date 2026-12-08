"""Проводка сводок Garmin в bot.py (29.10.2026), статическая проверка: 08:00 и 21:00 с поясом, сеть в потоке,
только при токенах, /garmin только для админа."""
import ast
from pathlib import Path

SRC = (Path(__file__).resolve().parent / "bot.py").read_text(encoding="utf-8-sig")
TREE = ast.parse(SRC)


def _src(name):
    node = next(n for n in ast.walk(TREE) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == name)
    return ast.get_source_segment(SRC, node)


def test_schedule_8_and_21_with_zone_only_with_tokens():
    # B35 part 8 (addendum3 sec 2): 08:00 stays run_daily with the zone; the 21:00 evening summary moved to the
    # shared disk-marker helper (daily_check_job -> daily_report.run_due("garmin_evening")), still only with tokens.
    main = _src("main")
    i = main.index("if garmin_report.enabled():")
    block = main[i:i + 500]
    # B35 fix2 D-09: both summaries take the zone from ONE rule (bot.garmin_zone = receipts.operator_zone); behaviour
    # test of the equality: src/test_b35_zones.py::test_fix2_d09_garmin_morning_and_evening_same_zone_rule
    assert "_gz = garmin_zone()" in block
    assert 'app.job_queue.run_daily(garmin_job, time=_dt.time(8, 0, tzinfo=_gz.tz), data="morning"' in block
    job = _src("daily_check_job")
    assert "if garmin_report.enabled():" in job and 'run_due("garmin_evening"' in job
    assert "zone=garmin_zone()" in job[job.index('run_due("garmin_evening"'):]


def test_job_threads_and_broadcasts():
    body = _src("garmin_job")
    assert "asyncio.to_thread(garmin_report.run, kind)" in body and "_broadcast_to_admins(context, text)" in body
    assert "except Exception" in body


def test_command_admin_only():
    body = _src("handle_garmin")
    assert body.index("config.ADMIN_USER_IDS") < body.index("garmin_report.run")
    assert 'CommandHandler("garmin", handle_garmin)' in SRC
