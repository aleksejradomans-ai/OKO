import glob
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

import config
import logger as oko_logger
from src.path_guard import SecurityAccessViolation, guard_path
from src.staging_repository import StagingRepository
from src.staging_manager import StagingManager

logger = oko_logger.get_logger("run_system")

OKO_RAG_DIR = Path(__file__).resolve().parent.parent / "oko_rag"

BACKUP_DIR = str(config.BASE_DIR / "backups")

MAX_BACKUPS_PER_FILE = int(os.getenv("MAX_BACKUPS_PER_FILE", "50"))

DEBOUNCE_SECONDS = config.DEBOUNCE_SECONDS

WATCHED_EXTENSIONS = {".txt", ".py", ".js", ".sql", ".pdf", ".docx", ".xlsx"}  # docx/xlsx: 28.10, office_text


class KnowledgeHandler(FileSystemEventHandler):
    def __init__(self, staging_manager):
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()
        self.staging_manager = staging_manager

    def on_created(self, event):
        self.on_modified(event)

    def on_modified(self, event):
        if event.is_directory:
            return
        _, ext = os.path.splitext(event.src_path)
        if ext.lower() not in WATCHED_EXTENSIONS:
            return
        path = event.src_path
        with self._lock:
            existing = self._timers.get(path)
            if existing:
                existing.cancel()
            timer = threading.Timer(DEBOUNCE_SECONDS, self._run_indexer, args=[path])
            self._timers[path] = timer
            timer.start()

    def _backup_file(self, path: str) -> None:
        watch_dir = str(config.BASE_DIR / "knowledge")
        try:
            guard_path(path, allowed_root=watch_dir)
        except SecurityAccessViolation as e:
            logger.critical("Backup отказан — путь вне разрешённой зоны: %s | %s", path, e)
            return

        os.makedirs(BACKUP_DIR, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = os.path.basename(path)
        backup_path = os.path.join(BACKUP_DIR, f"{name}.{timestamp}.bak")
        try:
            shutil.copy2(path, backup_path)
            logger.info("Backup created: %s", backup_path)
            self._cleanup_old_backups(name)
        except OSError as e:
            logger.error("Backup failed for %s: %s", path, e)

    def _cleanup_old_backups(self, original_name: str) -> None:
        pattern = os.path.join(BACKUP_DIR, f"{glob.escape(original_name)}.*.bak")
        backups = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
        old_backups = backups[MAX_BACKUPS_PER_FILE:]
        for old in old_backups:
            try:
                os.remove(old)
            except OSError as e:
                logger.warning("Could not remove old backup %s: %s", old, e)
        if old_backups:
            logger.info("Removed %d old backups", len(old_backups))

    def _run_indexer(self, path: str) -> None:
        with self._lock:
            self._timers.pop(path, None)

        self._backup_file(path)

        try:
            task_uuid = self.staging_manager.move_to_staging(path)
            if task_uuid is None:                # B27: байт-в-байт дубль -- пропуск без задачи и без ошибки
                logger.info("Duplicate skipped (not staged): %s", os.path.basename(path))
            else:
                logger.info("Staged for approval: %s -> uuid=%s", path, task_uuid)
        except Exception as e:
            logger.error("Failed to move %s to staging: %s", path, e)


class OkoRagDocumentsHandler(FileSystemEventHandler):
    def __init__(self, target_dir: Path):
        self.target_dir = target_dir

    def _maybe_relocate(self, src_path: str) -> None:
        _, ext = os.path.splitext(src_path)
        if ext.lower() not in WATCHED_EXTENSIONS:
            return
        src = Path(src_path)
        if not src.exists():
            return
        dest = self.target_dir / src.name
        try:
            shutil.copy2(src, dest)
            src.unlink()
            logger.info(
                "oko_rag/documents: перенесён в основной input_dir: %s -> %s",
                src, dest,
            )
        except OSError as e:
            logger.error(
                "Не удалось перенести %s из oko_rag/documents в input_dir: %s",
                src, e,
            )

    def on_created(self, event):
        if event.is_directory:
            return
        self._maybe_relocate(event.src_path)

    def on_modified(self, event):
        if event.is_directory:
            return
        self._maybe_relocate(event.src_path)


def _schedule_existing(handler: "KnowledgeHandler", watch_path: Path) -> int:
    """STARTUP_SCAN: файлы WATCHED_EXTENSIONS в корне watch_path -> handler.on_created (как событие watchdog).
    Повторное событие того же пути в окне debounce заменяет таймер -- файл ставится в staging один раз."""
    n = 0
    for p in sorted(watch_path.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix.lower() in WATCHED_EXTENSIONS:
            handler.on_created(_StartupEvent(str(p)))
            n += 1
    return n


class _StartupEvent:
    """Минимальное событие для KnowledgeHandler.on_created (атрибуты как у watchdog FileCreatedEvent)."""
    is_directory = False

    def __init__(self, src_path: str) -> None:
        self.src_path = src_path


BOT_WATCH_EVERY_S = 5     # B35-LED: alert <= freshness timeout + 5 s after the last bot heartbeat
OUTBOX_EVERY_S = 15       # B42 S0b: divides HEARTBEAT_INTERVAL_S (30), so the tick counter reaches it


def _bot_heartbeat_watch():
    """B35 part 7 (addendum1 sec 5): the heartbeat-lost alert must not depend on the bot process. OkoWatcher reads
    data/bot.heartbeat age and pushes lost / restored via tools/notify.py (owner only). Failure -> no watcher, logged."""
    try:
        import beacon
        repo = Path(__file__).resolve().parent.parent
        return beacon.HeartbeatWatch(config.BASE_DIR / "bot.heartbeat", beacon.notify_sender(repo / ".env"),
                                     fresh_s=float(config.WATCHDOG_HEARTBEAT_TIMEOUT_SEC))
    except Exception as e:  # noqa: BLE001 -- the file watcher keeps working without the beacon
        logger.warning("[BEACON] bot heartbeat watch not started: %s", type(e).__name__)
        return None


def _watch_tick(watch) -> None:
    if watch is None:
        return
    try:
        watch.tick()
    except Exception as e:  # noqa: BLE001
        logger.warning("[BEACON] bot heartbeat watch tick failed: %s", type(e).__name__)


def _outbox_watch():
    """B42 S0b: owner notifications requested by a file in <data>/notify_outbox, sent by THIS process (no token
    outside the PC); same sender as the heartbeat alert (tools/notify.py). Failure -> no outbox, logged."""
    try:
        import beacon
        import notify_outbox
        repo = Path(__file__).resolve().parent.parent
        return notify_outbox.OutboxWatch(config.BASE_DIR, beacon.notify_sender(repo / ".env"))
    except Exception as e:  # noqa: BLE001 -- the file watcher keeps working without the outbox
        logger.warning("[OUTBOX] not started: %s", type(e).__name__)
        return None


def _outbox_tick(box) -> None:
    if box is None:
        return
    box.tick()     # OutboxWatch.tick never raises (bad requests -> rejected/, sender errors -> failed/)


def main():
    oko_logger.setup_logging()

    pid_file = config.BASE_DIR / "run_system.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")

    watch_path = config.BASE_DIR / "knowledge"
    watch_path.mkdir(parents=True, exist_ok=True)

    # ИСПРАВЛЕНО (см. историю решений — миграция pending_tasks в SQL,
    # синхронизация bot.py/run_system.py на StagingRepository): раньше
    # Registry.pending_tasks был JSON-словарём с read-merge-write гонкой
    # между двумя независимыми процессами — воспроизведённый lost update
    # при конкурентной записи. StagingRepository использует SQLite-
    # транзакции через тот же db.get_connection() (WAL), что и остальной
    # проект. setup_database() идемпотентна и обязательна здесь: NSSM
    # запускает bot.py и run_system.py как два независимых процесса без
    # гарантированного порядка старта — если run_system.py стартует
    # первым, первый же repo.add_task() без предварительного
    # setup_database() упадёт с sqlite3.OperationalError: no such table.
    staging_repo = StagingRepository()
    staging_repo.setup_database()
    staging_manager = StagingManager(
        staging_repo,
        staging_dir=config.STAGING_DIR,
        input_dir=watch_path,
    )

    event_handler = KnowledgeHandler(staging_manager)
    observer = Observer()
    observer.schedule(event_handler, str(watch_path), recursive=False)
    observer.start()
    # STARTUP_SCAN (17.11): watchdog сообщает только о НОВЫХ событиях. Файл, положенный в knowledge\, пока
    # наблюдатель не работал (служба остановлена / упала / перезапуск), события не даёт и остаётся в корне
    # навсегда -- ни staging, ни approve, ни archived. Стартовый проход ставит такие файлы в ту же очередь
    # (тот же debounce, backup, guard_path и HITL-approve); archived\ и rejected\ не трогает (не рекурсивно).
    n_startup = _schedule_existing(event_handler, watch_path)
    logger.info("Startup scan: %d existing file(s) in %s scheduled for staging", n_startup, watch_path)

    oko_rag_docs_dir = OKO_RAG_DIR / "documents"
    oko_rag_docs_dir.mkdir(parents=True, exist_ok=True)

    oko_rag_handler = OkoRagDocumentsHandler(target_dir=watch_path)
    oko_rag_observer = Observer()
    oko_rag_observer.schedule(oko_rag_handler, str(oko_rag_docs_dir), recursive=False)
    oko_rag_observer.start()

    heartbeat_file = config.BASE_DIR / "run_system.heartbeat"
    HEARTBEAT_INTERVAL_S = 30
    tick = 0
    bot_watch = _bot_heartbeat_watch()      # B35-LED: heartbeat of the BOT watched from OUTSIDE the bot
    outbox = _outbox_watch()                # B42 S0b: file requests -> owner notification
    try:
        while True:
            time.sleep(1)
            tick += 1
            if tick % BOT_WATCH_EVERY_S == 0:
                _watch_tick(bot_watch)
            if tick % OUTBOX_EVERY_S == 0:
                _outbox_tick(outbox)
            if tick >= HEARTBEAT_INTERVAL_S:
                heartbeat_file.touch()
                tick = 0
    except KeyboardInterrupt:
        observer.stop()
        oko_rag_observer.stop()
    observer.join()
    oko_rag_observer.join()


if __name__ == "__main__":
    main()
