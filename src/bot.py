"""
bot.py — интерфейсный I/O-слой системы.
Отвечает за транспорт сообщений Telegram, ведение сессий пользователей в SQLite,
первичную фильтрацию ввода и передачу запроса в изолированное ядро AgentGovernor.
"""

import hashlib
import re
import logging
import sqlite3
import asyncio
import os
import time
from pathlib import Path
from typing import Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

import config
import db
import logger as oko_logger
# GUARDRAILS_REMOVED (17.10): guardrails.py / RealityPrivacyDispatcher выведены
# в карантин -- их результат не использовался, входной фильтр -- DataHygieneFilter.
from src.data_hygiene import DataHygieneFilter, build_notice
from src.memory_core import MemoryCore, Envelope
from src.registry import Registry
from src.governor import AgentGovernor, DISCUSS_NUM_CTX
from src.monitor import ComplianceEvent, ComplianceMonitor
from src.staging_manager import StagingManager
from src.staging_repository import StagingRepository
import knowledge_indexer
import sleep_digest
import layout_fix
import tv_bot_handler
import device_watch
import net_context
import doc_print
import doc_intake
import stt
import tv_nav
import garmin_report
import camera_watcher   # CAMERA_WATCHER (03.11): кадр экрана ТВ с камеры по /cam
import capabilities      # CAPS_CATALOG (30.10): каталог функций для мозга
import proof_registry
import router            # ROUTER (этап B, 01.11): общий маршрутизатор текста и голоса
import bind_layer        # R2c (11.11, решение 13:1x): связки Оператора поверх штатных правил
import event_log         # EVENTS (этап C, 01.11): события модулей -> факты для мозга
import rating_log        # RATING (12.11): #так/#нетак -- оценки Оператора, мимо модели и памяти
import game_mode         # GAME_MODE v2 (02.11): в игре бот живёт, мозг спит
import amb_music         # AMB_MUSIC (04.11): подсветка под музыку своим цветом, пульт /amb
import shell_channel     # SHELL_S1 (10.11): канал desktop для Oko Shell -- те же обработчики, что у Telegram
import kpp_bot           # B35 part 5: KPP courier (card / press / word / text console); src/kpp.py decides
import beacon            # B35 part 7: activity beacon (jobs counter + push); UX only
import daily_report      # B35 part 8: "Отчёт за сутки" (addendum2 R1-R7) + shared misfire helper (Garmin evening)
import ollama_probe      # B35 part 8: fast /api/ps check (report + TOLK "model not loaded")
import receipts          # B35 part 6: one receipt builder, B35-TIME, B35-ANTI-ECHO, signed journal lines
import sandbox_talk      # B18 (18.11): режим ТОЛК -- спарринг без привода, мимо маршрутизатора (B36 E-1: НЕ мимо судьи)
sandbox_talk.ZONE = receipts.operator_zone().tz   # B35-TIME: OKO_TZ, else home/road topology, else UTC; never guessed
sandbox_talk.MODEL_LOADED = ollama_probe.model_loaded   # B35 part 8 (review Q5): TOLK "model not loaded" without 180 s
import shell_voice       # B18 (18.11): голос окна -- временная запись -> общий STT -> удаление файла
import role_guard        # ROLE_R1 (10.11): проверки роли в коде -- ложная память, первое лицо, флаги
import host_only         # (15.11, этап 1d): Host-Only -- хозяин по id из .env (OKO_HOST_USER_ID), fail-closed
import layer_events      # B31 (21.11): счётчик слоёв L0..L7 -- только коды, без текста; телеметрия fail-open

# --- Унификация RAG-контура с console_chat.py (устранение Split Brain) ---
# knowledge_indexer.py (импортирован строкой выше) уже добавляет oko_rag/ в
# sys.path и пишет одобренный через Telegram контент в ChromaDB, если
# RAG_SYNC_AVAILABLE. До этой правки bot.py всё равно читал контекст только
# через _query_knowledge_db (SQL word-match по knowledge_base.db) — то есть
# писалось в оба хранилища, а читалось только из одного, независимо от
# того, что видел console_chat.py через retriever.build_context. См.
# докстринг retrieve_context() ниже для истории этого решения.
try:
    from retriever import build_context as _rag_build_context
    RAG_RETRIEVAL_AVAILABLE = True
except ImportError as e:
    oko_logger.get_logger("bot").warning(
        "retriever (oko_rag) недоступен (%s) — retrieve_context() "
        "откатывается на устаревший SQL word-match поиск по "
        "knowledge_base.db вместо семантического поиска через ChromaDB.", e
    )
    RAG_RETRIEVAL_AVAILABLE = False

logger = oko_logger.get_logger("bot")

# httpx пишет на уровне INFO полный URL каждого запроса, а у Telegram Bot
# API токен входит в сам путь (/bot<TOKEN>/getUpdates). Без этого ограничения
# токен оседает в логе при каждом опросе (раз в ~10 с) и утекает вместе с
# любым фрагментом лога, который кто-то покажет или отправит. Ошибки
# (WARNING и выше) по-прежнему пишутся.
# apscheduler: 2 строки INFO на каждый запуск job (staging каждые 10 с -> ~17 тыс. строк/сутки)
# топили реальные события в логе; пропуски и сбои job он пишет WARNING/ERROR -- они остаются.
for _noisy_logger in ("httpx", "httpcore", "apscheduler"):
    logging.getLogger(_noisy_logger).setLevel(logging.WARNING)

HISTORY_LIMIT = 10  # последних сообщений (5 пар вопрос-ответ)
LOOP_GUARD_WINDOW = 10  # P1: сколько последних событий сверять
# P1_LOG: начало шаблона отказа identity (AEBF398B: «Не распознал запрос. Сформулируй
# задачу.»), в нижнем регистре после нормализации. Только для флага tpl в логе.
P1_TEMPLATE_PREFIX = ("не распознал запрос", "не распознано")   # ROLE 10.11: безличный шаблон; старый -- в истории
P1_NOTE = "(P1: повтор ответа — обмен не сохранён в память)"
COLLECTOR_TEXT = "Режим сбора (OKO_COLLECTOR): в память и базу не записано."
# D_GUARD (этап D, 01.11): модель заявила выполнение, которого не было (бот команду не распознал).
D_NOTE = ("⚠️ Модель написала «{word}», но бот это НЕ выполнял — команда не распознана. "
          "Ответ не сохранён в память. Скажи иначе, например «подсветка музыка» или «громкость плюс 5».")
# D1 (02.11, решение Оператора): выдуманная команда/путь API -> ответ скрыт целиком, только пометка.
D1_NOTE = ("⚠️ Ответ скрыт: модель выдумала команду «{cmd}» — такой у бота нет. "
           "Ответ не показан и не сохранён в память.\n"
           "Подсветка и звук ТВ — фразой без /tv: «подсветка музыка», «громкость плюс 5». "
           "Подсказка: «как сделать подсветку», «как убавить громкость». Список функций: «что умеешь».")
# ROLE C7 (10.11): мозг заявил запись в память -- записи не было (у мозга её нет).
MEM_NOTE = ("⚠️ Не сохранено: модель написала «{word}», но запись в память не делалась. "
            "Запоминать по просьбе Око пока не умеет. Ответ не сохранён в историю.")
MAX_MSG_LEN = 4000

# Тематические ярлыки для PDF/документов, выбираемые вручную кнопкой в
# Telegram — не путать с classify_content() в knowledge_indexer.py, тот
# определяет технические категории (biometric_log/troubleshooting/etc.).
# Категория из этого словаря имеет приоритет над classify_content(), если
# была выбрана (см. историю решений — Развилка 1, post-hoc выбор).
CATEGORY_LABELS = {
    "cognitive": "Когнитивистика",
    "system0": "Система 0",
    "general": "Общее",
    "other": "Другое",
}

# --- /discuss: режим полнотекстового обсуждения одного документа ---
# (см. историю решений — отдельная фича от staging/HITL-пайплайна выше).
#
# discussion_sessions — state живёт ЗДЕСЬ, не в governor.py (см. историю
# решений, Развилка Г: Governor остаётся stateless-исполнительным ядром,
# bot.py — единственный владелец per-user состояния, тем же паттерном,
# что уже применён для _notified_uuids ниже). In-memory, per-process:
# сброс при рестарте бота — приемлемый UX (пользователь просто заново
# вызывает /discuss <filename>), не критичная потеря данных.
discussion_sessions: dict[int, str] = {}

# --- B18 (решение Оператора 18.11 13:39): тумблер БОЕВОЙ / ТОЛК ---
# Состояние ТОЛЬКО в памяти процесса: старт и рестарт = БОЕВОЙ (fail-closed). Развилка -- в начале handle_message,
# ДО оценок, раскладки, режима ТВ, печати и маршрутизатора; ветка ТОЛК вызывает только sandbox_talk (модель -- через
# клиент мозга с его семафором GPU) и не трогает ТВ, лампы, связки, g6.db, секреты и шлюз сети.
_talk = sandbox_talk.TalkState()
TALK_JOURNAL = config.BASE_DIR / "sandbox_talk" / "sessions.jsonl"


def _talk_keyboard(active: bool) -> ReplyKeyboardMarkup:
    """Одна кнопка -- переход в другой режим."""
    return ReplyKeyboardMarkup([[KeyboardButton(sandbox_talk.BTN_LOCK if active else sandbox_talk.BTN_TALK),
                                 KeyboardButton(daily_report.BTN_REPORT)]],      # B35 part 8: R1 button
                               resize_keyboard=True)

# DISCUSS_RESERVED_TOKENS — бюджет на всё, что добавляется к тексту
# документа внутри промпта: identity_text (system), XML-обёртка
# <knowledge_base>/<user_input> из _build_user_prompt, сам вопрос
# пользователя, и место под ответ модели. 1500 — консервативный запас
# (см. историю решений, Развилка Б): лучше отклонить документ, который
# на грани лимита, чем узнать про переполнение уже после LLM-вызова.
DISCUSS_RESERVED_TOKENS = 1500

# CHARS_PER_TOKEN_ESTIMATE — эвристика для быстрой, дешёвой (без LLM-вызова)
# оценки числа токенов по длине текста. 2.5, не общепринятые для английского
# ~4 — потому что корпус документов (когнитивистика, "Система 0") в
# основном на русском, а кириллица токенизируется менее эффективно, чем
# латиница у большинства токенизаторов (см. историю решений, Развилка Б:
# консервативная оценка — лучше ложно отклонить документ, который на самом
# деле поместился бы, чем ложно принять и получить обрезанный/деградировавший
# ответ от Ollama).
CHARS_PER_TOKEN_ESTIMATE = 2.5


def _estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN_ESTIMATE)


# KNOWLEDGE_BUDGET (01.11): справка RAG режется по остатку окна модели. Всплеск
# [CTX] fill=0.842 (21:33:19) -- один фрагмент RAG 2530 симв. поверх пола ~0.61;
# retriever режет только по max_chars=3000 и по границе чанка, окно не учитывает.
# Порядок частей промпта не меняется; режется только справка, с хвоста.
KNOWLEDGE_GEN_RESERVE_TOKENS = int(os.getenv("OKO_KNOWLEDGE_GEN_RESERVE", "1024"))
PROMPT_OVERHEAD_CHARS = 700   # XML-обвязка _build_user_prompt + заголовки payload
KNOWLEDGE_MIN_CHARS = 300     # меньше -- обрывок без смысла, справка не включается
KNOWLEDGE_CUT_MARK = "\n[…справка обрезана по размеру окна модели]"
KNOWLEDGE_NO_ROOM = "Справка не включена: окно модели занято историей и фактами."


def _system_chars(governor) -> int:
    """Длина system prompt основного контура. Нет метода (мок в тестах) -- 0."""
    fn = getattr(governor, "system_prompt_chars", None)
    try:
        return int(fn()) if callable(fn) else 0
    except Exception:
        return 0


def _knowledge_budget(system_chars: int, history: str, facts: str, user_input: str) -> int:
    """Сколько символов справки помещается: (nctx - резерв генерации) * симв/токен
    минус остальные части промпта. nctx -- config.OKO_RUNTIME_NUM_CTX (то же
    значение, по которому считается fill в [CTX])."""
    nctx = int(getattr(config, "OKO_RUNTIME_NUM_CTX", 4096))
    usable = (nctx - KNOWLEDGE_GEN_RESERVE_TOKENS) * CHARS_PER_TOKEN_ESTIMATE
    used = (system_chars + len(history or "") + len(facts or "")
            + len(user_input or "") + PROMPT_OVERHEAD_CHARS)
    return max(0, int(usable - used))


def _fit_knowledge(knowledge: str, budget: int) -> str:
    """Справка в бюджет: без изменений, если влезает; иначе голова (ближайший чанк
    идёт первым) по последнему переводу строки + пометка. Бюджет < KNOWLEDGE_MIN_CHARS --
    честная строка «не включена» вместо обрывка."""
    if len(knowledge) <= budget:
        return knowledge
    if budget < KNOWLEDGE_MIN_CHARS:
        return KNOWLEDGE_NO_ROOM
    head = knowledge[: budget - len(KNOWLEDGE_CUT_MARK)]
    nl = head.rfind("\n")
    if nl >= len(head) // 2:
        head = head[:nl]
    return head.rstrip() + KNOWLEDGE_CUT_MARK


def _fetch_document_content(filename: str) -> Optional[str]:
    """Читает полный текст документа из SQLite knowledge.content по имени
    файла (см. историю решений: process_single() уже пишет туда полный
    текст для любого approved файла — PDF через load_document(), текстовые
    файлы как раньше — отдельного хранилища для /discuss заводить не
    пришлось).

    filename не имеет UNIQUE-ограничения в схеме (только content_hash) —
    если один и тот же filename переиндексировался несколько раз с разным
    содержимым, берём самую свежую запись (ORDER BY timestamp DESC).
    Возвращает None, если файл с таким именем не найден вообще.
    """
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT content FROM knowledge WHERE filename = ? "
            "ORDER BY timestamp DESC LIMIT 1",
            (filename,),
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def _category_keyboard(task_uuid: str) -> InlineKeyboardMarkup:
    """Единая клавиатура категория+Approve/Reject в одном сообщении
    (см. историю решений, Развилка 1: post-hoc выбор, не отдельный шаг
    до/после Approve). Нажатие категории не убирает Approve/Reject —
    оно дописывает category в pending_tasks[uuid] и перерисовывает то же
    сообщение той же клавиатурой (см. handle_staging_callback), кнопки
    Approve/Reject остаются активны для последующего нажатия.
    """
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🧠 Когнитивистика", callback_data=f"cat_cognitive_{task_uuid}"),
            InlineKeyboardButton("0️⃣ Система 0", callback_data=f"cat_system0_{task_uuid}"),
        ],
        [
            InlineKeyboardButton("📁 Общее", callback_data=f"cat_general_{task_uuid}"),
            InlineKeyboardButton("❓ Другое", callback_data=f"cat_other_{task_uuid}"),
        ],
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"approve_{task_uuid}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject_{task_uuid}"),
        ],
    ])




class SystemZero:
    """
    Единый фильтр вывода модели.
    Вычищает вежливый шум (парафин) строго из готового ответа ядра.
    """
    def __init__(self):
        self.name = "Око"
        self.boilerplate_patterns = [
            r"(?i)As an AI language model.*",
            r"(?i)I apologize.*",
            r"(?i)It is important to remember.*",
            r"(?i)I am here to help you.*",
            r"(?i)However.*",
            r"(?i)\bпожалуйста\b",
            r"(?i)\bрад помочь\b",
            r"(?i)\bизвините\b",
            r"(?i)\bне могли бы\b",
        ]

    def clean_output(self, raw_text: str) -> str:
        if not raw_text:
            return "[ERR: EMPTY]"
        cleaned = raw_text
        for pattern in self.boilerplate_patterns:
            cleaned = re.sub(pattern, "", cleaned, flags=re.MULTILINE)
        cleaned = re.sub(r'\n\s*\n', '\n', cleaned)
        cleaned = re.sub(r' {2,}', ' ', cleaned)
        return cleaned.strip()

    def format_final(self, text: str) -> str:
        return f"[{self.name}]: {text}"


core = SystemZero()


def _query_knowledge_db(query: str, limit: int = 5) -> str:
    """Выполняет полнотекстовый поиск по словам в локальной базе знаний.

    ВАЖНО: встроенная функция SQLite LOWER() обрабатывает ТОЛЬКО ASCII —
    LOWER('Пульс') возвращает 'Пульс' без изменений, не 'пульс'. Это не
    то же самое ограничение, что у LIKE/NOCASE (тот хотя бы документирован
    как ASCII-only) — здесь поведение менее очевидно и было подтверждено
    отдельным тестом после того, как первая попытка фикса (LOWER(content)
    LIKE ?) тоже не сработала на кириллице.

    Решение: регистронезависимое сравнение выполняется в Python после
    выборки, не в SQL. Это означает чтение всей таблицы knowledge в
    память на каждый запрос — приемлемо для локальной однопользовательской
    базы знаний разумного размера, но НЕ масштабируется на большую базу.
    Если объём вырастет — нужен SQLite FTS5 (с юникод-токенизатором) или
    отдельная lowercase-колонка с индексом, не патч этой функции.

    Матчинг — word-boundary regex (\\b), не substring (см. историю решений,
    диагностика 16.07.2026 на фразе "purple hexagon lighthouse protocol
    seven"): старая substring-проверка (`w in content.lower()`) ловила
    короткие слова вроде "про" как подстроку внутри десятков нерелевантных
    слов ("проект", "проверка" и т.п.), засоряя full_context_payload
    нерелевантными документами. На реальном тесте это приводило к тому,
    что модель отвечала "информация отсутствует", хотя искомый факт
    физически присутствовал в контексте — просто был погребён под шумом
    из 4 нерелевантных совпадений при limit=5. \\b работает корректно и на
    кириллице: Python re по умолчанию Unicode-aware для \\w (ASCII-флаг
    не используется), граница слова определяется правильно для не-ASCII
    букв тоже.
    """
    if not config.DB_PATH.exists():
        return "База знаний пуста (knowledge_base.db не найдена)."

    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    if not words:
        return "Запрос слишком короткий для поиска."

    try:
        conn = db.get_connection()
        try:
            cursor = conn.execute(
                "SELECT content, timestamp FROM knowledge ORDER BY timestamp DESC"
            )
            all_rows = cursor.fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.error(f"Knowledge DB query error: {e}")
        return "База знаний временно недоступна."

    # Паттерны компилируются один раз для всех строк, не заново на каждую
    # запись в цикле ниже — дешевле при большом количестве строк в knowledge.
    # re.IGNORECASE вместо ручного .lower() на content — слова уже в
    # нижнем регистре (query.lower() выше), контент матчится по флагу,
    # не через явное приведение регистра каждой строки.
    patterns = [re.compile(r"\b" + re.escape(w) + r"\b", re.IGNORECASE) for w in words]

    matched = [
        content for content, _ts in all_rows
        if any(p.search(content) for p in patterns)
    ][:limit]

    if not matched:
        return "Релевантный контекст не найден."
    return "\n---\n".join(matched)


def _query_rag_context(query: str) -> str:
    """Семантический поиск через retriever.build_context (ChromaDB).

    build_context сам по себе синхронный и блокирующий: get_embedding()
    делает requests.post к Ollama, collection.query() — дисковый I/O
    ChromaDB. Вызывается только из retrieve_context() через
    asyncio.to_thread — так же, как раньше был обёрнут _query_knowledge_db.
    """
    context, _hits = _rag_build_context(query, exclude=getattr(config, "OKO_RAG_BRAIN_EXCLUDE", ()))  # R2 (02.11)
    if not context:
        return "Релевантный контекст не найден."
    return context


async def retrieve_context(query: str) -> str:
    """Асинхронная обёртка над поиском контекста в базе знаний.

    ИЗМЕНЕНО (устранение Split Brain, см. историю решений): раньше здесь
    безусловно вызывался _query_knowledge_db — SQL word-match поиск,
    независимый от ChromaDB-контура, которым уже пользовался
    console_chat.py через retriever.build_context. knowledge_indexer.py
    писал одобренный через Telegram контент в оба хранилища, но читался
    отсюда только SQLite — семантический поиск был структурно недоступен
    боту, хотя данные для него уже лежали в ChromaDB.

    RAG_RETRIEVAL_AVAILABLE — фолбэк на случай, если oko_rag/ недоступен в
    окружении (см. try/except при импорте retriever выше, тот же паттерн,
    что RAG_SYNC_AVAILABLE в knowledge_indexer.py): деградация на старый
    SQL-поиск явная и залогированная при старте процесса, не молчаливая.
    """
    # RAG_OUTAGE_FIX: embeddings go to Ollama (requests.post). When Ollama is down
    # this is a transport failure (requests exceptions are OSError subclasses):
    # YELLOW (WARNING, not counted by process_watchdog), the request continues
    # with an empty context and the governor reports LLM_UNAVAILABLE itself.
    # Non-I/O errors (bugs) still propagate and stay RED.
    try:
        if RAG_RETRIEVAL_AVAILABLE:
            return await asyncio.to_thread(_query_rag_context, query)
        return await asyncio.to_thread(_query_knowledge_db, query)
    except OSError as e:
        logger.warning(
            "[RAG_UNAVAILABLE] retrieval skipped, transport failure (%s): %s",
            type(e).__name__, str(e)[:200],
        )
        return "Релевантный контекст не найден."


class _NullIndex:
    """Заглушка до подключения ChromaIndex (F2). События копятся в журнале;
    после подключения индекса — MemoryCore.rebuild_index().
    B26: is_null -- явный признак заглушки: MemoryCore не дренирует очередь при записи,
    счётчик «ждут индексации» (inventory: pending_index) показывает правду."""
    is_null = True

    def upsert(self, event_id, subject_id, text): pass
    def delete_subject(self, subject_id): pass
    def search(self, subject_id, query, k): return []


_memory = None


def _get_memory() -> MemoryCore:
    """Ядро памяти: ключ — локальный subject_id, не Telegram user_id."""
    global _memory
    if _memory is None:
        hygiene = DataHygieneFilter()

        def _sanitize(t):
            r = hygiene.dispatch(t)
            return r.sanitized_text, [i.category for i in r.incidents]

        _memory = MemoryCore(config.MEMORY_DB_PATH, _NullIndex(), _sanitize,
                             backup_dir=config.MEMORY_BACKUP_DIR)
    return _memory


def _fetch_history(user_id: int, limit: int) -> list:
    """История из ядра памяти (порядок по event_id). M7.3: только текущая
    эпоха (/newepoch); без эпохи — как раньше. P1 loop guard использует ту же
    границу (см. _save_exchange)."""
    core = _get_memory()
    sid = core.resolve("telegram", str(user_id))
    return core.history(sid, limit, since_ts=core.epoch_start(sid))


def _save_exchange(user_id: int, user_text: str, assistant_text: str) -> bool:
    """Пара реплик одной транзакцией в журнал ядра. Слой B внутри.

    P1 (петля самоповтора): если ответ дословно совпадает с одним из последних
    ответов, а вопрос другой — это признак, что модель воспроизводит историю/RAG,
    а не отвечает. Такой обмен НЕ пишется: иначе он увеличивает вес паттерна
    в следующей истории (положительная обратная связь через память).

    P1_NOTE (26.10): возвращает False, если обмен НЕ записан (P1), иначе True --
    вызывающий код сообщает Оператору, что вопрос не попал в историю.
    P1_LOG (26.10): строка P1 самодостаточна для замера (без пары с Response routed):
    tpl=1 -- ответ начинается с шаблона отказа identity, len -- длина
    нормализованного ответа, back -- на сколько событий назад совпадение."""
    layer_events.record("L6", "input", "MEM_WRITE")   # B31 L6: каждая попытка записи обмена в память
    try:
        return _save_exchange_core(user_id, user_text, assistant_text)
    except Exception:
        layer_events.record("L6", "fail", "MEM_WRITE_FAIL")
        raise


def _save_exchange_core(user_id: int, user_text: str, assistant_text: str) -> bool:
    core = _get_memory()
    sid = core.resolve("telegram", str(user_id))
    norm = lambda t: " ".join(router.strip_tag(t).split()).lower()   # B36 fix4 (P1-TAG): без метки NO_EXEC_TAG
    a_norm = norm(assistant_text)
    if len(a_norm) >= 40:
        # M7.3: окно P1 — только текущая эпоха. Ответы до /newepoch модель не
        # видит, обратной связи через память нет; без границы P1 блокировал
        # запись повторяющихся коротких ответов и эпоха не наполнялась (12:01:06).
        recent = core.history(sid, LOOP_GUARD_WINDOW, since_ts=core.epoch_start(sid))
        for i, (role, content) in enumerate(recent):
            if role == "assistant" and norm(content) == a_norm:
                prev_q = recent[i - 1][1] if i > 0 and recent[i - 1][0] == "user" else None
                if prev_q is None or norm(prev_q) != norm(user_text):
                    # Префикс строки не менять: по нему P1 ищут hud_state/sleep_digest/замер.
                    logger.warning(
                        "P1 loop guard: repeated answer not persisted (user=%s) tpl=%d len=%d back=%d",
                        user_id, int(a_norm.startswith(P1_TEMPLATE_PREFIX)), len(a_norm),
                        len(recent) - i,
                    )
                    layer_events.record("L6", "catch", "P1_LOOP")
                    return False
    core.record_exchange(
        Envelope("telegram", str(user_id), user_text), user_text, assistant_text, subject_id=sid
    )
    return True


def _anti_echo(text: str) -> "receipts.Echo":
    """B35-ANTI-ECHO: a finished-action claim is confirmed only by a known receipt id (signed journal next to
    consent.db) or by a path + sha256 matching the file now (repo or data dir); otherwise unconfirmed."""
    import consent as _cs
    jr = receipts.journal_for(_cs.default_db())
    return receipts.check(text, rids=lambda: receipts.known_rids(jr),
                          roots=(Path(__file__).resolve().parent.parent, config.BASE_DIR))


def _with_p1_note(response: str, persisted) -> str:
    """P1_NOTE: пометка в НАЧАЛЕ ответа (конец может обрезаться MAX_MSG_LEN),
    только при явном False. None (заглушка в тестах/старый контракт) -- без пометки."""
    return f"{P1_NOTE}\n{response}" if persisted is False else response


def _sha16(text) -> str:
    """Отпечаток текста для логов (первые 16 hex sha256): текст ответа в рабочий лог не пишется."""
    return hashlib.sha256(str(text or "").encode("utf-8", "replace")).hexdigest()[:16]


def _log_text(text) -> str:
    """Текст для рабочего лога: длина и sha16; сам текст -- только при флаге диагностики OKO_DIAG_LOG_TEXT=1
    (с пометкой флага в строке)."""
    s = str(text or "").strip()
    if config.DIAG_LOG_TEXT:
        return f"[OKO_DIAG_LOG_TEXT=1] {s[:40]!r}"
    return f"len={len(s)} sha16={_sha16(s)}"


def _is_error_marker(response) -> bool:
    """Ответ ядра — служебный маркер сбоя ([ERR: LLM_UNAVAILABLE],
    [ERR: SYSTEM_DEGRADED], ...), а не реплика ассистента. Такие маркеры
    нельзя писать в историю диалога: _fetch_history вернёт их в следующий
    промпт как 'ASSISTANT: [ERR: ...]', и модель начнёт воспринимать
    системные сбои как часть разговора."""
    return isinstance(response, str) and response.lstrip().startswith("[ERR:")


_ERR_TEXT = {
    "LLM_UNAVAILABLE": "Модель не ответила за отведённое время или недоступна. "
                       "Запрос не сохранён в память. Помогает более короткий запрос или повтор через минуту.",
    "SYSTEM_DEGRADED": "Предохранитель открыт: среди последних проверенных ответов слишком много нарушений, поэтому запросы временно не отправляются модели. Повторите через минуту.",
    "HALT_CONDITION": "Ответ модели заблокирован проверкой (логическое противоречие).",
    "RETRY_LIMIT_EXCEEDED": "Не удалось получить корректный ответ после нескольких попыток.",
    "RECOVERY_FAILED": "Сбой при попытке восстановления ответа.",
    # JUDGE_FAIL_CLOSED
    "JUDGE_UNPARSEABLE": "Проверка не дала понятного вердикта, поэтому ответ не показан. "
                         "Попробуйте переформулировать запрос.",
    "COMPLIANCE_UNRESOLVED": "Ответ нарушал правила и не был исправлен (коррекция не помогла; "
                             "в режиме /discuss она не применяется), поэтому не показан.",
    "JUDGE_ERROR": "Проверка ответа не состоялась: проверяющий дал сбой, повтор не помог. "
                   "Непроверенный ответ не показан. Повторите запрос.",
    "JUDGE_TOO_LONG": "Ответ получился слишком длинным для проверки, даже по частям, поэтому не показан "
                      "(обрезанным он не отдаётся). Попросите ответ короче или разбейте вопрос на части.",
}


def _explain_error(response: str) -> str:
    """Служебный маркер [ERR: X] -> код + понятное объяснение. Код сохраняется
    для диагностики, объяснение - для Оператора. Остальной текст не трогается."""
    # MARKER_LINE_ONLY: объясняем только последнюю непустую строку, если она --
    # ровно известный маркер. Цитаты маркера внутри текста не трогаем.
    if not isinstance(response, str) or not response:
        return response
    lines = response.split("\n")
    idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if idx is None:
        return response
    m = re.fullmatch(r"\[ERR: (\w+)\]", lines[idx].strip())
    if not m or m.group(1) not in _ERR_TEXT:
        return response
    lines[idx] = f"{m.group(0)} {_ERR_TEXT[m.group(1)]}"
    return "\n".join(lines)


def _transport_note(governor, response) -> str:
    """TRANSPORT_GATE: при открытом предохранителе связи -- сколько ждать
    следующей автоматической проверки Ollama. Пусто, если ответ не
    [ERR: LLM_UNAVAILABLE] или предохранитель закрыт."""
    if not (isinstance(response, str) and response.strip() == "[ERR: LLM_UNAVAILABLE]"):
        return ""
    try:
        seconds = float(governor.transport_retry_in())
    except Exception:
        return ""
    if seconds <= 0:
        return ""
    return f" Модель недоступна (служба Ollama не отвечает), автоповтор связи через ~{seconds:.0f} с."


def _explain_for_user(governor, response) -> str:
    """GATE_TEXT_FIX: при открытом предохранителе связи стандартное пояснение
    LLM_UNAVAILABLE ("короткий запрос или повтор через минуту") неверно --
    длина запроса ни на что не влияет. Тогда только маркер + _transport_note."""
    note = _transport_note(governor, response)
    out = response.strip() + note if note else _explain_error(response)
    judge = _judge_note(governor)
    return f"{out}\n{judge}" if judge and isinstance(out, str) else out


def _judge_note(governor) -> str:
    """Одноразовое сообщение о судье («сбоит N раз подряд — ответы блокируются» / «снова работает»):
    отдельной строкой в конце ближайшего ответа. Нет метода / не строка -> пусто."""
    try:
        note = governor.pop_judge_notice()
    except Exception:  # noqa: BLE001
        return ""
    return note if isinstance(note, str) else ""


def _with_notice(response: str, incidents) -> str:
    """Уведомление слоя B в начале ответа (конец может обрезаться)."""
    notice = build_notice(list(incidents or []))
    return f"{notice}\n{response}" if notice else response


def _log_depth(user_id: int) -> None:
    """[DEPTH] (этап 1 рубежа погружения): глубина/длительность текущей сессии
    субъекта — одна INFO-строка без user_id и текста. Только чтение memory.db.
    Сбой наблюдателя не ломает ответ (WARNING, не ERROR -> не считается watchdog)."""
    try:
        core = _get_memory()
        sid = core.resolve("telegram", str(user_id))
        pause = float(getattr(config, "OKO_DEPTH_PAUSE_S", 2400))
        engaged_gap = float(getattr(config, "OKO_ENGAGED_GAP_S", 300))
        st = core.session_stats(sid, pause, since_ts=core.epoch_start(sid),
                                pause_within_epoch=True, engaged_gap_s=engaged_gap)
        logger.info("[DEPTH] turns=%d active_s=%.1f span_s=%.1f pause_s=%.0f engaged_s=%.1f gap_s=%.0f",
                    st["turns"], st["active_s"], st["span_s"], pause, st["engaged_s"], engaged_gap)
    except Exception as e:
        logger.warning("[DEPTH] fail=%s %s", type(e).__name__, e)


# R7 (02.11): сбой /force_brain в игре -- человеческий текст вместо служебного кода.
FORCE_FAIL_MARKERS = ("[ERR: LLM_TIMEOUT]", "[ERR: LLM_UNAVAILABLE]")
FORCE_FAIL_TEXT = ("⏱ Модель не успела ответить: видеокарта занята игрой. "
                   "Попробуй ещё раз или после игры.")


async def process_logic(
    user_input: str,
    user_id: int,
    governor: AgentGovernor,
    dispatcher,
    input_monitor: ComplianceMonitor,
) -> Optional[str]:
    """Реализует основной контур обработки: фильтрация, сбор данных, вызов ядра.

    input_monitor — отдельное скользящее окно от governor.monitor: то
    отслеживает качество ОТВЕТОВ модели, это — качество ВХОДНОГО трафика
    (как часто dispatcher блокирует запросы). Разные окна — разные вопросы:
    "пользователи шлют мусор" не равно "модель генерирует плохие ответы".
    Записываем VIOLATION/PASS на КАЖДЫЙ вызов dispatch(), не только на
    блокировку — без PASS-событий окно показывало бы error_rate=1.0 всегда,
    т.к. в него попадали бы только случаи блокировки.
    """
    if game_mode.brain_asleep(config):   # GAME_MODE v2 (02.11): до истории/RAG/LLM, обмен не пишется
        logger.info("[GAME_MODE] brain=sleep user=%s", user_id)
        return game_mode.SLEEP_TEXT
    if role_guard.self_question(user_input):   # (контур B, решение 14.11 п.3): до истории/RAG/LLM, обмен не пишется
        if host_only.is_host(user_id, config):   # Host-Only -- шаблон снят, дальше -- общий путь со всеми сторожами
            logger.info("[HOST_ONLY] open user=%s — self template off, output guards on", user_id)
        else:
            logger.info("[HISTORY_SKIPPED] [ROLE] self_question user=%s — code answer, model not called", user_id)
            return role_guard.SELF_TEXT
    layer_events.record("L3", "input", "INPUT_FILTER")   # B31 L3: каждая проверка входа фильтром
    result = await asyncio.to_thread(dispatcher.dispatch, user_input)
    if not result.is_allowed:
        layer_events.record("L3", "catch", "INPUT_BLOCKED")
        critical = next((i for i in result.incidents if i.level == "CRITICAL"), None)
        category = critical.category if critical else "UNKNOWN"
        logger.warning(f"Blocked input from user {user_id}: category={category}")
        # input_blocked_count — отдельный счётчик от compliance_violations.
        # Семантика различна: это блокировка НА ВХОДЕ (диспетчер отфильтровал
        # запрос до того, как он попал в LLM) — нормальная работа фильтра,
        # не признак деградации модели. compliance_violations остаётся
        # сигналом о том, что модель сгенерировала плохой ОТВЕТ — это
        # требует внимания к промпту/модели, а не к входному трафику.
        # Смешивание этих двух метрик в одном счётчике лишило бы алертинг
        # диагностической ценности — не было бы способа отличить "пользователи
        # шлют мусор, фильтр работает штатно" от "модель пробивает фильтры".
        governor.registry.increment_state("input_blocked_count")
        input_monitor.record_event(ComplianceEvent.VIOLATION)
        return f"[BLOCKED: {category}]"

    input_monitor.record_event(ComplianceEvent.PASS)
    sanitized_input = result.sanitized_text
    dev_turn = _device_turn(user_id, sanitized_input)   # B36 fix4/fix5 J2-MEM: ход устройства (и отметка цепочки)

    # R7=F1 (02.11): /force_brain в игре -- малая модель и короткий промпт: без истории и RAG (факты дома остаются).
    forced = game_mode.brain_mode(config) == game_mode.FORCE
    if forced:
        history_list, knowledge = [], ""
    else:
        history_list = await asyncio.to_thread(_fetch_history, user_id, HISTORY_LIMIT)
        knowledge = await retrieve_context(sanitized_input)
    logger.info(f"user={user_id} history_layers={len(history_list)} knowledge_len={len(knowledge)}")

    formatted_history = "(начало диалога)" if not history_list else "\n".join(
        f"{role.upper()}: {content}" for role, content in history_list
    )

    facts = _home_facts()               # EVENTS (этап C): факты дома -- в канале справочных данных
    # KNOWLEDGE_BUDGET (01.11): справка по остатку окна; knowledge_len выше -- длина ДО обрезки.
    sys_chars = _system_chars(governor)
    budget = _knowledge_budget(sys_chars, formatted_history, facts, sanitized_input)
    fitted = _fit_knowledge(knowledge, budget)
    # PROMPT_PARTS (02.11): размеры частей промпта на КАЖДЫЙ запрос. [KNOWLEDGE_CUT]
    # пишется только при обрезке -- по нему одному петлю «история съедает справку»
    # не измерить. Без user_id и текста; kn -- длина справки до->после бюджета.
    logger.info("[PROMPT_PARTS] sys=%d hist=%d layers=%d facts=%d q=%d budget=%d kn=%d->%d",
                sys_chars, len(formatted_history), len(history_list), len(facts or ""),
                len(sanitized_input), budget, len(knowledge), len(fitted))
    if fitted != knowledge:
        logger.info("[KNOWLEDGE_CUT] user=%s len=%d->%d budget=%d",
                    user_id, len(knowledge), len(fitted), budget)
        knowledge = fitted

    # Экранирование внутренних XML-тегов (knowledge_base/user_input) происходит
    # внутри governor._build_user_prompt — bot.py передаёт сырой текст,
    # не занимается санитизацией промпта самостоятельно.
    full_context_payload = (
        f"История диалога:\n{formatted_history}\n\n"
        f"Дополнительные справочные данные:\n{knowledge}"
    )
    if facts:
        full_context_payload += f"\n\n{facts}"

    try:
        raw_response = await governor.execute_request(
            user_input=sanitized_input,
            user_id=user_id,
            context=full_context_payload,
        )
    except Exception as e:
        logger.error(f"Governor execution failure for user={user_id}: {e}")
        return None

    if forced and isinstance(raw_response, str) and raw_response.strip() in FORCE_FAIL_MARKERS:
        logger.warning("[HISTORY_SKIPPED] [GAME_MODE] force=fail %s user=%s — exchange not persisted",
                       raw_response.strip(), user_id)
        return FORCE_FAIL_TEXT

    _device_offer_mark(user_id, raw_response)   # B36 fix5 J2-OFFER: «Поставить подсветку на 10?» -> «давай»
    persisted = None  # P1_NOTE: False -> пометка Оператору; None -> без пометки
    if _is_error_marker(raw_response):
        # Сбой ядра — пользователь увидит маркер, но обмен в историю не
        # пишем (ни запрос, ни маркер): пара без настоящего ответа только
        # зашумила бы контекст следующих запросов.
        logger.warning("[HISTORY_SKIPPED] Core returned %s for user=%s — exchange not persisted",
                       _log_text(raw_response), user_id)
    else:
        raw_response, fix = role_guard.normalize_answer(raw_response)   # R2a хвост (11.11): P1 кодом, срез советов
        if fix:
            layer_events.record("L2", "catch", "ROLE")
            logger.info("[ROLE] fix=%s user=%s", fix, user_id)
        raw_response, hfix = role_guard.health_cut(sanitized_input, raw_response)   # цифры здоровья не толкуем
        if hfix:
            layer_events.record("L2", "catch", "ROLE")
            logger.info("[ROLE] fix=%s user=%s", hfix, user_id)
        raw_response, sfix = role_guard.stamp_cut(raw_response)   # метки [PASS дата] ставит только код
        if sfix:
            layer_events.record("L2", "catch", "ROLE")
            logger.warning("[ROLE] fix=%s user=%s", sfix, user_id)
        api = router.fake_api(raw_response)   # D1 (02.11): выдуманная команда/путь API -- и на вопрос
        if api:
            layer_events.record("L2", "catch", "D_GUARD")
            logger.warning("[HISTORY_SKIPPED] [D_GUARD] fake_api user=%s cmd=%s — answer hidden, exchange not persisted",
                           user_id, api)
            return _with_notice(D1_NOTE.format(cmd=api), getattr(result, "incidents", None))
        fake = router.fake_done(sanitized_input, raw_response)   # D_GUARD (этап D)
        if not fake and dev_turn:                     # B36 fix3/fix4 J2-CTX: продолжение просьбы к устройству
            fake = router.fake_done(sanitized_input, raw_response, device_context=True)
        if fake:
            layer_events.record("L2", "catch", "D_GUARD")
            logger.warning("[HISTORY_SKIPPED] [D_GUARD] fake_done user=%s word=%s — exchange not persisted", user_id, fake)
            note = D_NOTE.format(word=fake)
            return f"{note}\n{_with_notice(raw_response, getattr(result, 'incidents', None))}"
        mem = role_guard.false_memory(sanitized_input, raw_response)   # ROLE C7 (10.11)
        if mem:
            layer_events.record("L2", "catch", "HISTORY_SKIPPED")
            logger.warning("[HISTORY_SKIPPED] [ROLE] false_memory user=%s word=%s — exchange not persisted", user_id, mem)
            return f"{MEM_NOTE.format(word=mem)}\n{_with_notice(raw_response, getattr(result, 'incidents', None))}"
        echo = _anti_echo(raw_response)   # B35-ANTI-ECHO: "сделано / сохранил / записал / запустил" без доказательства
        if not echo.confirmed:
            layer_events.record("L2", "catch", "HISTORY_SKIPPED")
            logger.warning("[HISTORY_SKIPPED] [ANTI_ECHO] user=%s word=%s reason=%s — exchange not persisted",
                           user_id, echo.claim, echo.reason)
            return receipts.tag(_with_notice(raw_response, getattr(result, "incidents", None)), echo)
        flags = role_guard.observe(sanitized_input, raw_response)   # ROLE C6/C8/C9/C10/echo: журнал
        for kind, detail in flags:
            logger.info("[ROLE] flag=%s user=%s detail=%s", kind, user_id, detail)
        snap = router.state_snapshot(sanitized_input, raw_response)   # RZ2 (03.11): показать, не писать
        if snap:
            layer_events.record("L2", "catch", "HISTORY_SKIPPED")
            logger.info("[HISTORY_SKIPPED] [STATE_SNAPSHOT] user=%s sig=%s — answer shown, exchange not persisted",
                        user_id, snap)
        elif role_guard.keep_out_of_history(flags):   # ROLE C10: первое лицо не тянется через историю
            layer_events.record("L2", "catch", "HISTORY_SKIPPED")
            logger.info("[HISTORY_SKIPPED] [ROLE] self user=%s — answer shown, exchange not persisted", user_id)
        elif forced:   # R7: ответ малой модели без истории -- в историю не пишется
            logger.info("[HISTORY_SKIPPED] [GAME_MODE] force user=%s — exchange not persisted", user_id)
        else:
            # B36 fix3 (J-2): ход мозга исполнителя не вызывал -- утверждение о сделанном пишется только с меткой
            if dev_turn:   # B36 fix4 J2-MEM: ход устройства, исполнителя не было -- ответ мозга в память только с меткой
                persisted = await asyncio.to_thread(_save_exchange, user_id, sanitized_input,
                                                    router.NO_EXEC_TAG + raw_response)
            else:
                persisted = await asyncio.to_thread(_save_exchange, user_id, sanitized_input, raw_response)
            await asyncio.to_thread(_log_depth, user_id)
    return _with_p1_note(_with_notice(raw_response, getattr(result, "incidents", None)), persisted)


async def process_discuss_logic(
    user_input: str,
    user_id: int,
    governor: AgentGovernor,
    dispatcher,
    input_monitor: ComplianceMonitor,
) -> Optional[str]:
    """Аналог process_logic для активного режима /discuss (см. историю
    решений — Развилка В/Г).

    Дисптчер входного трафика применяется как обычно — защита от prompt
    injection в самом вопросе пользователя не зависит от решения не гонять
    output через compliance-judge (это Развилка В, про ВЫХОД, не про вход);
    dispatcher.dispatch() не LLM-вызов, а быстрая эвристическая проверка,
    так что не противоречит цели снизить latency в discuss-режиме.

    НЕ вызывает _fetch_history/retrieve_context (History Bypass, см.
    историю решений) — единственный источник контекста здесь: полный текст
    активного документа + текущий вопрос. История чата только зашумляла бы
    и без того ограниченный DISCUSS_NUM_CTX, вытесняя из контекста часть
    самого документа.
    """
    if game_mode.brain_asleep(config):   # GAME_MODE v2 (02.11): до истории/RAG/LLM, обмен не пишется
        logger.info("[GAME_MODE] brain=sleep user=%s", user_id)
        return game_mode.SLEEP_TEXT
    if role_guard.self_question(user_input):   # (контур B, решение 14.11 п.3): до истории/RAG/LLM, обмен не пишется
        # в /discuss Host-Only НЕ открывается -- у этого пути нет сторожей ответа (stamp_cut, fake_*), решение п.11
        logger.info("[HISTORY_SKIPPED] [ROLE] self_question user=%s — code answer, model not called", user_id)
        return role_guard.SELF_TEXT
    layer_events.record("L3", "input", "INPUT_FILTER")
    result = await asyncio.to_thread(dispatcher.dispatch, user_input)
    if not result.is_allowed:
        critical = next((i for i in result.incidents if i.level == "CRITICAL"), None)
        category = critical.category if critical else "UNKNOWN"
        layer_events.record("L3", "catch", "INPUT_BLOCKED")
        logger.warning(f"Blocked input (discuss mode) from user {user_id}: category={category}")
        governor.registry.increment_state("input_blocked_count")
        input_monitor.record_event(ComplianceEvent.VIOLATION)
        return f"[BLOCKED: {category}]"

    input_monitor.record_event(ComplianceEvent.PASS)
    sanitized_input = result.sanitized_text
    dev_turn = _device_turn(user_id, sanitized_input)   # B36 fix5 J2-DISCUSS: то же правило, что в обычном режиме

    filename = discussion_sessions.get(user_id)
    if filename is None:
        # Гонка: сессия могла быть сброшена (/enddiscuss, либо файл исчез —
        # см. ниже) между тем, как handle_message проверил discussion_sessions,
        # и этим вызовом. Маловероятно (single-threaded event loop, нет
        # await между проверкой и вызовом), но не должно падать необработанным.
        return "[ERR: DISCUSS_SESSION_LOST]"

    content = await asyncio.to_thread(_fetch_document_content, filename)
    if content is None:
        # Документ пропал из базы знаний (например, ручное вмешательство
        # в БД) — сбрасываем сессию, а не оставляем пользователя в режиме,
        # который больше не может ничего вернуть.
        discussion_sessions.pop(user_id, None)
        logger.warning(
            "Discuss session for user=%s referenced missing document: %s",
            user_id, filename,
        )
        return f"⚠️ Документ '{filename}' более недоступен в базе знаний. Режим обсуждения сброшен."

    try:
        raw_response = await governor.execute_discuss_request(
            user_input=sanitized_input,
            document_text=content,
            user_id=user_id,
        )
    except Exception as e:
        logger.error(f"Discuss execution failure for user={user_id}: {e}")
        return None

    # Сохраняем в общую историю sessions — не для использования внутри
    # discuss-режима (History Bypass, см. выше), а для непрерывности
    # обычного режима после /enddiscuss и для /status-подобной диагностики.
    # Префикс [/discuss:filename] в user_text — чтобы при последующем чтении
    # истории в обычном режиме было явно видно, что это был другой контур,
    # не обычный RAG-ответ.
    persisted = None
    echo = _anti_echo(raw_response) if isinstance(raw_response, str) else receipts.Echo()
    if _is_error_marker(raw_response):
        logger.warning("[HISTORY_SKIPPED] Discuss core returned %s for user=%s — exchange not persisted",
                       _log_text(raw_response), user_id)
    elif not echo.confirmed:   # B35-ANTI-ECHO: unconfirmed finished-action claim -> tagged, not a fact in memory
        layer_events.record("L2", "catch", "HISTORY_SKIPPED")
        logger.warning("[HISTORY_SKIPPED] [ANTI_ECHO] user=%s word=%s reason=%s — exchange not persisted",
                       user_id, echo.claim, echo.reason)
        return receipts.tag(_with_notice(raw_response, getattr(result, "incidents", None)), echo)
    else:
        _device_offer_mark(user_id, raw_response)
        persisted = await asyncio.to_thread(   # B36 fix5 J2-DISCUSS: ход устройства -- ответ мозга только с меткой
            _save_exchange, user_id, f"[/discuss:{filename}] {sanitized_input}",
            (router.NO_EXEC_TAG + raw_response) if dev_turn else raw_response
        )
    return _with_p1_note(_with_notice(raw_response, getattr(result, "incidents", None)), persisted)


# EVENTS (этап C, 01.11): события модулей -> журнал событий -> факты в контексте мозга.
def _event(src: str, text: str, kind: Optional[str] = None) -> None:
    event_log.record(src, text, kind)    # не бросает; до init -- no-op; kind -- (происхождение); B31 L7 -- внутри


def _home_facts() -> str:
    """Состояние техники (память детектора, без сети) + события за сутки. Пусто -- контекст прежний."""
    try:
        return event_log.facts_block(device_watch.state_text())
    except Exception as e:
        logger.warning("[EVENTS] facts failed: %s: %s", type(e).__name__, e)
        return ""


def _devices_answer() -> str:
    state = device_watch.state_text()
    last = event_log.recent(n=1, src="devices", within_s=7 * 86400)
    if not state:
        state = ("Данных о технике пока нет: облако SmartThings ещё не опрошено после запуска "
                 "или наблюдение выключено.")
    tail = f"\nПоследнее событие: {event_log.line(last[0])}" if last else ""
    return "🧺 " + state + tail


# ROUTER (этап B, 01.11): команда устройству / вопрос о себе -> модуль, мимо модели.
def _proof_record(app: Application, reg, fn: str, status: str) -> None:
    """Исход модуля -> реестр подтверждений (только смена статуса/дня) -> каталог в governor."""
    try:
        if router.should_record(reg.latest().get(fn), status, time.strftime("%Y-%m-%d")):
            reg.record(fn, status, src="router")
            app.bot_data["governor"].set_capabilities(capabilities.build_catalog(reg.latest()))
    except Exception as e:
        logger.warning("[PROOF] record failed fn=%s: %s: %s", fn, type(e).__name__, e)


# CTX_FOLLOW (03.11): предмет последней исполненной команды ТВ на пользователя -- в памяти процесса, TTL минуты.
# «sdelaj ewe», «vikljuci ee» после команды подсветки связываются с ней (router._follow_phrase). Текст не логируется.
TV_CTX_TTL_S = 600
# (12.11, расстояние контекста, «да» Оператора 21:47): исполнять продолжение -- <= 120 с И <= 1 сообщения
# между командой и продолжением; 120..300 с или 2..3 сообщения -- только переспрос («ask»); дальше -- контекста нет.
# Время -- от последней ИСПОЛНЕННОЙ команды (PASS/WARN); сообщения -- счётчик в процессе (текст не хранится).
CTX_AUTO_S, CTX_ASK_S, CTX_AUTO_U, CTX_ASK_U = 120.0, 300.0, 1, 3
_tv_ctx: dict = {}
_msg_seq: dict = {}


def _msg_tick(user_id: int) -> None:
    _msg_seq[user_id] = _msg_seq.get(user_id, 0) + 1


# B36 fix4/fix5 (J2-MEM): «ход устройства» -- детерминированно: этот ввод -- просьба к устройству (router.device_request),
# ИЛИ продолжение из закрытого списка (router.continuation: «давай», «ок», «ещё», «как вчера») не позже DEVICE_CTX_S после
# ПОСЛЕДНЕГО хода устройства (fix5 J2-CHAIN: просьба -> «давай» -> «ещё» -- каждый ход), предложения модели действия с
# устройством (fix5 J2-OFFER: «Поставить подсветку на 10?») или исполненной команды ТВ (CTX_FOLLOW). Ввод не по теме
# устройства (не просьба и не продолжение) цепочку обрывает. В памяти процесса -- только время, текст не хранится.
_dev_ctx: dict = {}
DEVICE_CTX_S = 120.0


def _device_turn(user_id: int, text: str) -> bool:
    now = time.monotonic()
    if router.device_request(text):
        turn = True
    elif router.continuation(text):
        last = _dev_ctx.get(user_id)
        c = _tv_ctx.get(user_id)                   # CTX_FOLLOW: исполненная команда ТВ -- тот же срок
        turn = (last is not None and now - last <= DEVICE_CTX_S) or (bool(c) and now - c[2] <= DEVICE_CTX_S)
    else:
        turn = False
    if turn:
        _dev_ctx[user_id] = now                    # цепочка: срок -- от последнего хода устройства
    else:
        _dev_ctx.pop(user_id, None)
    return turn


def _device_offer_mark(user_id: int, answer) -> None:
    """J2-OFFER: модель предложила действие с устройством -- продолжение в DEVICE_CTX_S -- ход устройства."""
    if isinstance(answer, str) and router.device_offer(answer):
        _dev_ctx[user_id] = time.monotonic()


def _tv_ctx_set(user_id: int, subject: Optional[str], phrase: str) -> None:
    if subject:
        _tv_ctx[user_id] = (subject, phrase, time.monotonic(), _msg_seq.get(user_id, 0))


def _tv_ctx_get(user_id: int) -> Optional[tuple]:
    c = _tv_ctx.get(user_id)
    if not c:
        return None
    dt = time.monotonic() - c[2]
    between = max(0, _msg_seq.get(user_id, 0) - (c[3] if len(c) > 3 else 0) - 1)   # сообщения МЕЖДУ, без текущего
    if dt <= CTX_AUTO_S and between <= CTX_AUTO_U:
        return (c[0], c[1])
    if dt <= CTX_ASK_S and between <= CTX_ASK_U and dt <= TV_CTX_TTL_S:
        return (c[0], c[1], "ask")
    return None


_HIST_COLOUR_RE = re.compile(r"цвет\s+([а-яё]+)\s*,\s*hue", re.I)


def history_colour(events: list) -> tuple:
    """(прошлый, текущий) цвет подсветки по журналу фактов -- только прочитанные с ТВ записи (verified).
    Прошлый = последний цвет, ОТЛИЧНЫЙ от текущего. Нет данных -> (None, текущий|None)."""
    seq = []
    for e in events or []:
        if e.get("src") != "tv" or e.get("kind") not in (None, "verified"):
            continue
        m = _HIST_COLOUR_RE.search(e.get("text") or "")
        if m:
            seq.append(m.group(1).lower().replace("ё", "е"))
    if not seq:
        return None, None
    cur = seq[-1]
    prev = next((c for c in reversed(seq[:-1]) if c != cur), None)
    return prev, cur


async def _route_reply(app: Application, user_id: int, text: str, raw: str) -> Optional[str]:
    """Ответ модуля или None (-> мозг). Текст пользователя в журнал не пишется."""
    layer_events.record("L1", "input", "ROUTE")   # B31 L1: каждое решение маршрута
    try:
        if host_only.is_host(user_id, config):   # Host-Only -- только по id отправителя, текст роли не играет
            hr = router.host_route(text, raw)
            if hr is not None:            # абстрактный вопрос хозяина -- в модель; правила ТВ, связки, приводы -- нет
                logger.info("[ROUTE] user=%s kind=%s reason=%s", user_id, hr.kind, hr.reason)
                return None
        # (16.11, решение Оператора 21:54): «+1», «−2», «+», «++» -- до маршрутизатора (router.py голый знак отдаёт
        # модели, а router здесь не меняется). Шаг последнего параметра сессии (≤ 60 с) -- штатное исполнение ТВ;
        # нет параметра / пауза > 60 с / потолок громкости 15 -- переспрос, ничего не исполняется. Не знак -- как было.
        sr = tv_bot_handler.sign_route(user_id, raw or text)
        if sr is not None:
            logger.info("[ROUTE] user=%s kind=%s reason=%s", user_id, sr[0], sr[1])
            if sr[0] != router.TV:
                return sr[2]
            answer, outcome = await _run_tv_route(app, user_id, router.Route(router.TV, sr[2], reason=sr[1]))
            if outcome in ("PASS", "WARN") and sr[3]:   # продолжение -- словами: «ещё 2» -> «яркость плюс 2»
                _tv_ctx_set(user_id, router.tv_subject(sr[1]), sr[3])
            return answer
        if game_mode.brain_asleep(config):   # GAME_MODE v2: только правила, без модели смысла (LLM)
            r = await asyncio.to_thread(router.route, text, raw, None, _tv_ctx_get(user_id))
        else:
            r = await asyncio.to_thread(router.route, text, raw, router.default_intent, _tv_ctx_get(user_id))
        logger.info("[ROUTE] user=%s kind=%s reason=%s", user_id, r.kind, r.reason)
        hit = await asyncio.to_thread(_bind_apply, user_id, r, text)   # R2c: связка снимает BRAIN / «❓ Уточни»
        if hit is not None:
            logger.info("[BIND] user=%s applied over=%s", user_id, r.reason)
            r = hit
        if r.kind == router.BRAIN:
            layer_events.record("L1", "input", "ROUTE_MISS")   # B31 L1: ни одно правило не взяло -> мозг (вне e_k, Q1)
            return None
        reg = app.bot_data.get("proof_registry")
        if r.kind == router.SELF:
            answer = capabilities.human_text(reg.latest() if reg is not None else None)
            await asyncio.to_thread(_save_exchange, user_id, text, answer)
            return answer
        if r.kind == router.HINT:         # R1 (02.11): подсказка фраз ТВ, без модели и без истории
            return r.text
        if r.kind == router.CLARIFY:      # CLARIFY (03.11): неясно, к какой технике -- переспросить, без модели и истории
            if r.reason == "mem:request":     # R2c: «запомни: X — Y» -- разбор кодом, связка только после VERIFIED
                return await _bind_request(app, user_id, text)
            buttons = await asyncio.to_thread(_bind_clarify_buttons, user_id, r, text)
            return bind_layer.Reply(r.text, buttons) if buttons else r.text
        if r.kind == router.HISTORY:      # «верни прошлый цвет» -- цвет из журнала фактов, исполнение штатным правилом
            prev, cur = history_colour(event_log.recent(n=200, within_s=30 * 86400, src="tv"))
            if not prev:
                return "Не знаю, какой цвет был до этого: в журнале нет прочитанной с телевизора смены цвета. Ничего не отправлено."
            r = router.Route(router.TV, f"подсветка {prev}",
                             note=f"Понял как «подсветка {prev}» (по журналу: был до «{cur}»). ", reason="history:amb_colour")
            answer, outcome = await _run_tv_route(app, user_id, r)
            return answer
        if r.kind == router.TVSTATE:      # TV_STATE (03.11): последнее известное из журнала событий, без модели и истории
            return router.tv_state_text(event_log.recent(n=200, within_s=30 * 86400, src="tv"))
        if r.kind == router.DEVICES:      # EVENTS (этап C)
            return _devices_answer()
        if r.kind == router.TV:
            answer, outcome = await _run_tv_route(app, user_id, r)
            buttons = await asyncio.to_thread(_bind_after_tv, user_id, text, r, answer, outcome)
            return bind_layer.Reply(answer, buttons) if buttons else answer
        answer, outcome = await asyncio.to_thread(router.run_garmin, r, garmin_report.run)
        logger.info("[ROUTE] user=%s fn=%s outcome=%s", user_id, "garmin", outcome)
        if outcome:                       # EVENTS (этап C): исполненное -- факт для мозга
            _event("garmin", answer)
        if outcome and reg is not None:
            await asyncio.to_thread(_proof_record, app, reg, "garmin", outcome)
        return answer
    except Exception as e:
        layer_events.record("L1", "fail", "ROUTE_ERROR")
        logger.warning("[ROUTE] failed, fallback to brain: %s: %s", type(e).__name__, e)
        return None


async def _run_tv_route(app: Application, user_id: int, r) -> tuple:
    """Штатное исполнение команды ТВ (handle со всеми подтверждениями) + CTX_FOLLOW, события, реестр доказательств."""
    answer, outcome = await asyncio.to_thread(
        router.run_tv, user_id, r, tv_bot_handler.handle, tv_bot_handler.make_factory())
    logger.info("[ROUTE] user=%s fn=%s outcome=%s", user_id, "tv", outcome)
    if outcome in ("PASS", "WARN"):       # CTX_FOLLOW: предмет исполненной команды -- для продолжения
        _tv_ctx_set(user_id, router.tv_subject(r.reason), r.text)
    if outcome:                           # EVENTS (этап C): исполненное -- факт для мозга
        _event("tv", answer, router.tv_kind(answer, outcome))     # verified / blind / warn / fail
    reg = app.bot_data.get("proof_registry")
    if outcome and reg is not None:
        await asyncio.to_thread(_proof_record, app, reg, "tv", outcome)
    return answer, outcome


# --- R2c BIND_LAYER (11.11): сбой памяти связок не ломает маршрут -- правила работают как до R2c ---------------
def _bind_apply(user_id: int, r, text: str):
    layer_events.record("L6", "input", "BIND")   # B31 L6: каждое обращение к памяти связок
    try:
        return bind_layer.LAYER.apply_route(user_id, r, text)
    except Exception as e:
        layer_events.record("L6", "fail", "BIND_FAIL")
        logger.warning("[BIND] apply failed: %s: %s", type(e).__name__, e)
        return None


def _bind_clarify_buttons(user_id: int, r, text: str):
    layer_events.record("L6", "input", "BIND")
    try:
        return bind_layer.LAYER.clarify_buttons(user_id, r, text)
    except Exception as e:
        layer_events.record("L6", "fail", "BIND_FAIL")
        logger.warning("[BIND] buttons failed: %s: %s", type(e).__name__, e)
        return None


def _bind_after_tv(user_id: int, text: str, r, answer: str, outcome):
    layer_events.record("L6", "input", "BIND")
    try:
        return bind_layer.LAYER.after_tv(user_id, text, r, answer, outcome)
    except Exception as e:
        layer_events.record("L6", "fail", "BIND_FAIL")
        logger.warning("[BIND] record failed: %s: %s", type(e).__name__, e)
        return None


async def _bind_request(app: Application, user_id: int, text: str):
    """«запомни: X — Y»: Y -- штатная команда без подтверждения, X не занят правилами; Y исполняется; связка -- при VERIFIED."""
    try:
        parsed = await asyncio.to_thread(bind_layer.LAYER.parse_bind, text)
    except Exception as e:
        logger.warning("[BIND] parse failed: %s: %s", type(e).__name__, e)
        return router.MEM_TEXT
    if parsed[0] == "error":
        logger.info("[BIND] user=%s request refused", user_id)
        return parsed[1]
    _, x, key, cmd = parsed
    answer, outcome = await _run_tv_route(app, user_id, router.Route(router.TV, cmd, reason="bind_new"))
    layer_events.record("L6", "input", "BIND")
    try:
        rep = await asyncio.to_thread(bind_layer.LAYER.bind_after_run, user_id, x, key, cmd, answer, outcome)
    except Exception as e:
        layer_events.record("L6", "fail", "BIND_FAIL")
        logger.warning("[BIND] save failed: %s: %s", type(e).__name__, e)
        return f"{answer}\n{bind_layer.T_MEM_DOWN}"           # F10: команда исполнена, не сохранилась память
    logger.info("[BIND] user=%s request outcome=%s buttons=%s", user_id, outcome, bool(rep.buttons))
    return rep if rep.buttons else rep.text


def _bind_keyboard(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


async def _send_routed(message, prefix: str, routed, user_id) -> None:
    """Ответ модуля: строка или bind_layer.Reply (текст + кнопки)."""
    if isinstance(routed, bind_layer.Reply):
        markup = _bind_keyboard(routed.buttons) if routed.buttons else None
        await _reply_with_retry(message, prefix + routed.text, user_id, reply_markup=markup)
    else:
        await _reply_with_retry(message, prefix + routed, user_id)


async def _handle_bind_choice(query, data: str, app: Application) -> None:
    """Кнопки R2c: bnd:c:<id>:<i> вариант «❓ Уточни»; bnd:r:<cid> запомнить; bnd:e|k:<rid> заменить/оставить; bnd:x:<cid> не то."""
    user_id = query.from_user.id
    parts = data.split(":")
    layer = bind_layer.LAYER
    try:
        if parts[1] == "c" and len(parts) == 4:
            picked = await asyncio.to_thread(layer.take_option, user_id, parts[2], int(parts[3]))
            if picked is None:
                await _answer_callback_safely(query, bind_layer.T_EXPIRED)
                return
            key, cmd, phrase = picked
            await _answer_callback_safely(query, cmd)
            answer, outcome = await _run_tv_route(app, user_id, router.Route(router.TV, cmd, reason="bind_choice"))
            try:                              # F09: сбой памяти не прячет ответ исполненной команды
                buttons = await asyncio.to_thread(layer.option_reply, user_id, key, cmd, answer, outcome, phrase)
            except Exception as e:
                logger.warning("[BIND] option record failed: %s: %s", type(e).__name__, e)
                buttons = None
            rep = bind_layer.Reply(answer, buttons)
        elif parts[1] == "r" and len(parts) == 3:
            await _answer_callback_safely(query, bind_layer.B_REMEMBER)
            rep = await asyncio.to_thread(layer.remember, parts[2], "", None, user_id)
        elif parts[1] in ("e", "k") and len(parts) == 3:
            await _answer_callback_safely(query, bind_layer.B_REPLACE if parts[1] == "e" else bind_layer.B_KEEP)
            rep = await asyncio.to_thread(layer.answer_evict, parts[2], parts[1] == "e", user_id)
        elif parts[1] == "x" and len(parts) == 3:
            await _answer_callback_safely(query, bind_layer.B_REJECT)
            rep = await asyncio.to_thread(layer.reject, parts[2], user_id)
        else:
            await _answer_callback_safely(query, bind_layer.T_EXPIRED)
            return
    except Exception as e:
        logger.warning("[BIND] callback failed: %s: %s", type(e).__name__, e)
        await _answer_callback_safely(query, bind_layer.T_EXPIRED)
        return
    logger.info("[BIND] user=%s button=%s buttons_out=%s", user_id, parts[1], bool(rep.buttons))
    markup = _bind_keyboard(rep.buttons) if rep.buttons else None
    if query.message is not None:
        if markup is not None:
            await query.message.reply_text(rep.text, reply_markup=markup)
        else:
            await query.message.reply_text(rep.text)


# RATING (12.11): последний ответ бота на пользователя -- цель оценки #так/#нетак.
# (src, event_id): src = brain | route | tv; event_id -- номер ответа модели в memory.db, если он записан в историю.
_last_reply: dict = {}
_ratings: Optional[rating_log.RatingLog] = None


def _last_assistant_id(user_id: int) -> Optional[int]:
    """Номер последнего ответа модели этого пользователя в истории (memory.db) или None."""
    core = _get_memory()
    sid = core.resolve("telegram", str(user_id))
    c = core._conn()
    try:
        row = c.execute("SELECT MAX(event_id) FROM events WHERE subject_id=? AND role='assistant'", (sid,)).fetchone()
    finally:
        c.close()
    return row[0] if row and row[0] is not None else None


def _safe_last_id(user_id: int) -> Optional[int]:
    try:
        return _last_assistant_id(user_id)
    except Exception as e:                      # сбой чтения памяти не ломает ответ
        logger.warning("[RATING] last id failed: %s", type(e).__name__)
        return None


def _note_reply(user_id: int, src: str, event_id: Optional[int] = None) -> None:
    _last_reply[user_id] = (src, event_id)


def _record_rating(user_id: int, verdict: str, comment: str) -> str:
    """Запись оценки. Текст оценки в журнал бота НЕ пишется (только длина)."""
    global _ratings
    if config.COLLECTOR:                        # COLLECTOR (13.11): режим сбора -- журнал оценок не растёт
        logger.info("[COLLECTOR] rating skipped user=%s verdict=%s", user_id, verdict)
        return COLLECTOR_TEXT
    target = _last_reply.get(user_id)
    if target is None:                          # после перезапуска -- последний записанный ответ модели
        eid = _safe_last_id(user_id)
        if eid is None:
            logger.info("[RATING] user=%s verdict=%s no_answer", user_id, verdict)
            return rating_log.T_NO_ANSWER
        target = ("brain", eid)
    try:
        if _ratings is None:
            _ratings = rating_log.RatingLog(config.BASE_DIR / "ratings.jsonl")
        rec = _ratings.record(verdict, comment, target[0], target[1])
    except Exception as e:
        logger.warning("[RATING] write failed: %s: %s", type(e).__name__, e)
        return "Журнал оценок недоступен: оценка не записана."
    logger.info("[RATING] user=%s verdict=%s n=%d src=%s event=%s comment_len=%d",
                user_id, verdict, rec["n"], target[0], target[1], len(comment))
    return rating_log.T_SAVED


async def _brain_answer(app: Application, user_id: int, text: str, reserve: int = 0) -> str:
    """Хвост handle_message для голоса: мозг (или /discuss) -> текст ответа."""
    governor: AgentGovernor = app.bot_data["governor"]
    dispatcher = app.bot_data["dispatcher"]
    input_monitor: ComplianceMonitor = app.bot_data["input_monitor"]
    id0 = await asyncio.to_thread(_safe_last_id, user_id)
    if user_id in discussion_sessions:
        raw_response = await process_discuss_logic(text, user_id, governor, dispatcher, input_monitor)
    else:
        raw_response = await process_logic(text, user_id, governor, dispatcher, input_monitor)
    id1 = await asyncio.to_thread(_safe_last_id, user_id)
    _note_reply(user_id, "brain", id1 if id1 != id0 else None)   # RATING: None -- ответ не записан в историю
    if raw_response is None:
        return "[ERR: SYSTEM_FAULT]"
    clean = core.clean_output(_explain_for_user(governor, raw_response))
    return core.format_final(clean[:max(200, MAX_MSG_LEN - len(core.name) - 4 - reserve)])



def _owner_chat_ok(update, user_id) -> bool:
    """B35 fix (addendum2 sec 3.2, review Q5 02.12 12:09): an admin command / message is served ONLY when it comes from
    the admin's own private chat: from_user.id in ADMIN_USER_IDS AND chat.type == private AND chat.id == from_user.id.
    Group / supergroup / channel (or no chat at all) -> False = silence: no answer, no side effect, no log of ids.
    The caller keeps its own stranger branch first (stranger behaviour unchanged)."""
    if type(user_id) is not int or user_id not in config.ADMIN_USER_IDS:
        return False
    chat = getattr(update, "effective_chat", None)
    if chat is None:
        return False
    return getattr(chat, "type", None) == "private" and getattr(chat, "id", None) == user_id


def _chat_private_self(update, user_id) -> bool:
    """B35 fix: the chat is the sender's own private chat (any sender). Used where a stranger gets a refusal text
    (/consent): the refusal stays in private, group / channel -> silence."""
    chat = getattr(update, "effective_chat", None)
    return (type(user_id) is int and chat is not None and getattr(chat, "type", None) == "private"
            and getattr(chat, "id", None) == user_id)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Маршрутизатор апдейтов Telegram. Ветвление в /discuss-режим
    (см. историю решений, Развилка Г): если user_id есть в
    discussion_sessions — весь текст, полученный от пользователя, идёт
    через process_discuss_logic/execute_discuss_request вместо обычного
    process_logic/execute_request. Проверка discussion_sessions здесь,
    а не внутри process_logic — единая точка принятия решения о маршруте,
    не размазанная по нескольким функциям.
    """
    if not update.message or not update.message.text:
        return
    t0_ms = time.monotonic()               # B35 part 8: elapsed_ms in the "Response routed" line

    text = update.message.text.strip()
    user_id = update.message.from_user.id
    # ADMIN_ALLOWLIST_CHAT: fail-closed, как /status и staging-кнопки.
    # Посторонний не получает ни ответа, ни доступа к LLM, RAG, памяти и
    # мониторам. Текст сообщения в лог не пишется (только id и длина).
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized message ignored: user_id=%s len=%d", user_id, len(text))
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    logger.info(f"Processing message from {user_id}: len={len(text)}")
    layer_events.record("L0", "input", "TEXT")   # B31 L0: каждое входящее сообщение
    _msg_tick(user_id)                    # счётчик сообщений для расстояния контекста (текст не хранится)

    # B35 part 6: the first reply after a TOLK expiry carries the current mode (BOEVOJ / TOLK) -- once.
    talk_on = _talk.active(user_id)            # may expire lazily here (30 min of silence)
    mode_note = _mode_note(user_id, talk_on)
    # B18: тумблер БОЕВОЙ / ТОЛК -- ДО оценок, раскладки, режима ТВ, печати и маршрутизатора.
    if text == sandbox_talk.BTN_TALK:
        await handle_talk(update, context)
        return
    if text == sandbox_talk.BTN_LOCK:
        await handle_lock(update, context)
        return
    if talk_on:
        await _talk_turn(update, context, user_id, text)
        return

    # RATING (12.11): #так/#нетак -- до раскладки, /tv, маршрутизатора, модели и памяти; в историю не идёт.
    rated = rating_log.parse(text)
    if rated is not None:
        await update.message.reply_text(mode_note + await asyncio.to_thread(_record_rating, user_id, *rated))
        return

    # LAYOUT_FIX (24.10): текст не в той раскладке ("ghbdtn", "зкшмуе") исправляется
    # до фильтра, памяти и модели; пользователь видит, как бот понял. Текст в лог не пишется.
    layout_note = ""
    fix = layout_fix.normalize(text)
    if fix.kind:
        logger.info("[LAYOUT_FIX] kind=%s words=%d len=%d", fix.kind, fix.words_fixed, len(text))
        text = fix.text
        layout_note = f"(понял как: «{fix.text[:80]}»)\n"

    # TV_MODE (28.10): в режиме телевизора текст идёт телевизору (команды «/…» сюда не попадают).
    if _tv_mode_active(user_id):
        raw_text = update.message.text.strip()   # исходный текст: layout_fix портит латиницу команд («vverh»)
        if _tv_exit_word(tv_nav.canonical(raw_text)):
            _tv_mode.pop(user_id, None)
            await update.message.reply_text(mode_note + "📺 Режим телевизора выключен.")
            return
        _tv_mode[user_id] = time.time() + TV_MODE_S
        await update.message.reply_text(mode_note + await _tv_answer(user_id, raw_text))
        _note_reply(user_id, "tv")
        return

    # PRINT_FOLLOWUP (28.10): «печать» отдельным сообщением -> последний присланный документ (не в модель).
    want_print, print_pages = doc_print.wants_print(text)
    if want_print:
        last = _last_document.get(user_id)
        if last and time.time() - last[1] <= PRINT_FOLLOWUP_S:
            await _print_uploaded(update, last[0], print_pages)
        else:
            await update.message.reply_text(
                mode_note + "🖨 Нет документа для печати за последние 10 минут. Пришли файл с подписью «печать» "
                "или сначала файл, потом «печать»."
            )
        return

    # ROUTER (этап B): не в /discuss -- там текст относится к документу.
    if user_id not in discussion_sessions:
        routed = await _route_reply(context.application, user_id, text, update.message.text.strip())
        if routed is not None:
            await _send_routed(update.message, mode_note + layout_note, routed, user_id)
            _note_reply(user_id, "route")
            return

    governor: AgentGovernor = context.application.bot_data["governor"]
    dispatcher = context.application.bot_data["dispatcher"]
    input_monitor: ComplianceMonitor = context.application.bot_data["input_monitor"]

    id0 = await asyncio.to_thread(_safe_last_id, user_id)
    if user_id in discussion_sessions:
        raw_response = await process_discuss_logic(
            text, user_id, governor, dispatcher, input_monitor
        )
    else:
        raw_response = await process_logic(text, user_id, governor, dispatcher, input_monitor)
    id1 = await asyncio.to_thread(_safe_last_id, user_id)
    _note_reply(user_id, "brain", id1 if id1 != id0 else None)   # RATING: None -- ответ не записан в историю

    if raw_response is None:
        await update.message.reply_text(mode_note + "[ERR: SYSTEM_FAULT]")
        return

    clean_response = mode_note + layout_note + core.clean_output(_explain_for_user(governor, raw_response))
    final_response = core.format_final(clean_response[:MAX_MSG_LEN - len(core.name) - 4])
    logger.info("Response routed to %s: len=%d sha16=%s elapsed_ms=%d", user_id, len(final_response),
                _sha16(final_response), int((time.monotonic() - t0_ms) * 1000))

    await _reply_with_retry(update.message, final_response, user_id)


# TG_SEND_RETRY (25.10): к моменту отправки ответ уже сгенерирован и записан в память
# (_save_exchange). Разовый сбой сети Telegram (httpx.ConnectError 17:07:56) терял ответ:
# история модели расходилась с тем, что видел Оператор, а строка шла ERROR (красная).
# Транспорт -> до 2 повторов, WARNING [TG_TRANSPORT] (M5b). TimedOut НЕ повторяется:
# сообщение могло уже дойти (дубль хуже потери). Не транспорт (BadRequest) -> ERROR.
SEND_RETRY_DELAYS_S = (2.0, 5.0)


def _mode_note(user_id: int, talk_on: bool) -> str:
    """B35 part 6: "[режим БОЕВОЙ · ТОЛК истёк HH:MM <zone>]" once after a TOLK expiry (job or lazy), else ""."""
    import datetime as _dt
    at = _talk.pop_expired(user_id)
    if at is None:
        return ""
    try:
        when = receipts.hm(_dt.datetime.fromtimestamp(at, _dt.timezone.utc), receipts.operator_zone())
    except (receipts.ReceiptError, OverflowError, OSError, ValueError):
        when = "время неизвестно"
    return f"[режим {'ТОЛК' if talk_on else 'БОЕВОЙ'} · ТОЛК истёк {when}]\n"


# B45 (Operator Q5=[1] 21.12): a reply built by tool code (the /consent card lists EVERY open line of a block) can be
# longer than one Telegram message (4096). Before B45 it went out in one reply_text -> Telegram refused it, the card
# with the package code never arrived and the block could not be signed. Invariant: such a reply is sent as parts of
# at most MAX_MSG_LEN characters, split on line breaks, every part labelled; the concatenation of the bodies is the
# whole text (nothing cut, nothing reordered).
PART_LABEL = "(часть {i}/{n})\n"
PART_LABEL_MAX = len(PART_LABEL.format(i=999, n=999))


def split_reply(text: str, limit: int = MAX_MSG_LEN) -> list:
    """-> parts, each <= limit with its label; one part (no label) when the text fits."""
    if len(text) <= limit:
        return [text]
    room = limit - PART_LABEL_MAX
    bodies, cur = [], ""
    for line in text.split("\n"):
        piece = line + "\n"
        while len(piece) > room:                       # a single line longer than a part: cut it hard
            if cur:
                bodies.append(cur)
                cur = ""
            bodies.append(piece[:room])
            piece = piece[room:]
        if len(cur) + len(piece) > room:
            bodies.append(cur)
            cur = ""
        cur += piece
    if cur:
        bodies.append(cur)
    bodies[-1] = bodies[-1][:-1]                       # the last "\n" was added by the loop, not by the text
    n = len(bodies)
    return [PART_LABEL.format(i=i + 1, n=n) + b for i, b in enumerate(bodies)]


PARTS_BROKEN = "Ответ доставлен не полностью: частей {sent} из {n}. Не подписывайте по нему, запросите карточку заново."


async def reply_in_parts(message, text: str) -> int:
    """Send text as split_reply parts, in order, each with the transport retry. -> number of parts delivered.
    B45b (audit B45-5): the package code stands in the first part, so a broken delivery must never look complete:
    the first part that is not delivered stops the sending and the owner is told not to sign."""
    parts, user_id = split_reply(text), getattr(getattr(message, "from_user", None), "id", None)   # id: log only
    for i, part in enumerate(parts):
        if not await _reply_with_retry(message, part, user_id):
            logger.warning("[PARTS] delivery broken sent=%d of=%d", i, len(parts))
            await _reply_with_retry(message, PARTS_BROKEN.format(sent=i, n=len(parts)), user_id)
            return i
    return len(parts)


async def _reply_with_retry(message, text: str, user_id, reply_markup=None) -> bool:
    from telegram.error import TimedOut
    for attempt in range(len(SEND_RETRY_DELAYS_S) + 1):
        try:
            if reply_markup is not None:      # R2c: кнопки связок
                await message.reply_text(text, reply_markup=reply_markup)
            else:
                await message.reply_text(text)
            if attempt:
                logger.info("[TG_TRANSPORT] send ok after retry=%d user=%s", attempt, user_id)
            return True
        except Exception as e:
            if not _is_tg_transport_error(e):
                logger.error("Telegram send error for user=%s: %s", user_id, e)
                return False
            if isinstance(e, TimedOut) or attempt >= len(SEND_RETRY_DELAYS_S):
                logger.warning("[TG_TRANSPORT] send fail final attempts=%d user=%s err=%s",
                               attempt + 1, user_id, type(e).__name__)
                return False
            logger.warning("[TG_TRANSPORT] send fail attempt=%d user=%s err=%s retry_in_s=%.0f",
                           attempt + 1, user_id, type(e).__name__, SEND_RETRY_DELAYS_S[attempt])
            await asyncio.sleep(SEND_RETRY_DELAYS_S[attempt])
    return False


async def handle_talk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/talk -- режим ТОЛК (B18). Только админ (fail-closed)."""
    if not update.message or not update.message.from_user:
        return
    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /talk attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    _talk.start(user_id)
    logger.info("[TALK] on user=%s", user_id)
    await update.message.reply_text(sandbox_talk.T_ON, reply_markup=_talk_keyboard(True))


async def handle_lock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/lock -- режим БОЕВОЙ (B18). Только админ."""
    if not update.message or not update.message.from_user:
        return
    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /lock attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    _talk.stop(user_id)
    logger.info("[TALK] off user=%s", user_id)
    await update.message.reply_text(sandbox_talk.T_OFF, reply_markup=_talk_keyboard(False))


def _is_relayed(message) -> bool:
    """B35-TALK (addendum1 sec 6 p.1): a Telegram forward / quote / external reply is relayed DATA, never a command.
    Real Telegram objects only (a test double without them is not relayed)."""
    from telegram import MessageOrigin, TextQuote, ExternalReplyInfo
    return (isinstance(getattr(message, "forward_origin", None), MessageOrigin)
            or isinstance(getattr(message, "quote", None), TextQuote)
            or isinstance(getattr(message, "external_reply", None), ExternalReplyInfo)
            or getattr(message, "is_automatic_forward", None) is True)


def _talk_judge(governor: AgentGovernor):
    """B36 E-1 (AUDITOR_EVOLUTION_CHECK 02.12: через ТОЛК прошёл медицинский совет; README обещает проверку каждого
    ответа): ответ МОДЕЛИ в ТОЛК проходит те же проверки, что в обычном режиме -- role_guard (метка [PASS], толкование
    показателей здоровья) и судья governor в режиме «только блокировка» (как /discuss). Не PASS / сбой -> не выдаётся."""
    async def judge(user_text: str, body: str) -> tuple:
        b, _ = role_guard.stamp_cut(body)
        b, _ = role_guard.health_cut(user_text, b)
        checked = await governor._judge_block_only(b, where="talk")
        return (b, True) if checked is b else (checked, False)
    return judge


async def _talk_turn(update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int, text: str) -> None:
    """Ход ТОЛК: проверка входа (эвристика, не модель) -> sandbox_talk.answer (модель; B36 E-1: ответ модели -- через
    role_guard и судью, _talk_judge; запись корпуса -- ДО модели и судьи).
    B35-TALK-CORPUS: answer() writes the phrase to sessions.jsonl FIRST; a blocked phrase leaves a corpus mark
    without its text (the hygiene filter blocked it), a failed mark is said aloud."""
    dispatcher = context.application.bot_data["dispatcher"]
    governor: AgentGovernor = context.application.bot_data["governor"]
    channel = "window" if getattr(update.message, "_sink", None) is not None else "telegram"
    kind = "voice" if getattr(update.message, "via_voice", False) is True else "text"     # B18d: голос окна
    result = await asyncio.to_thread(dispatcher.dispatch, text)
    if not result.is_allowed:
        critical = next((i for i in result.incidents if i.level == "CRITICAL"), None)
        cat = critical.category if critical else 'UNKNOWN'
        try:
            sandbox_talk.corpus_in(TALK_JOURNAL, {"phase": "blocked", "at_utc": sandbox_talk.utc_iso(),
                                                  "user": sandbox_talk.uid_hash(user_id), "channel": channel,
                                                  "kind": kind, "len": len(text), "text": "", "blocked": str(cat)})
            note = ""
        except sandbox_talk.CorpusWriteError:
            note = f"\n{sandbox_talk.T_NOT_SAVED}"
        await update.message.reply_text(f"{sandbox_talk.MARKER}\n[BLOCKED: {cat}]{note}")
        return
    extra = {"relayed": True} if _is_relayed(update.message) else {}       # B35-TALK: forward / quote = data
    reply = await sandbox_talk.answer(_talk, user_id, result.sanitized_text, governor._call_llm_with_timeout,
                                      journal=TALK_JOURNAL, channel=channel, kind=kind, judge=_talk_judge(governor),
                                      **extra)
    await _reply_with_retry(update.message, reply[:MAX_MSG_LEN], user_id)


async def talk_expiry_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Автосброс ТОЛК -> БОЕВОЙ после 30 мин тишины (раз в минуту)."""
    for uid in _talk.expire():
        logger.info("[TALK] expired user=%s", uid)
        try:
            await context.bot.send_message(chat_id=uid, text=sandbox_talk.T_EXPIRED, reply_markup=_talk_keyboard(False))
        except Exception as e:
            logger.warning("[TALK] expiry notice failed: %s", type(e).__name__)


async def _shell_audio(path: str) -> str:
    """Голос окна (B18): проверка пути -> общий STT (cpu/int8) -> файл удаляется всегда. Ошибка -> ValueError."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(shell_voice.transcribe_and_delete, path, stt.transcribe),
                                      timeout=STT_TIMEOUT_S)
    except shell_voice.VoiceRejected:
        raise
    except stt.SttUnavailable as e:
        raise ValueError(f"распознавание недоступно: {e}") from e
    except asyncio.TimeoutError as e:
        raise ValueError("распознавание не успело") from e


async def handle_discuss(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /discuss <filename> — включает режим полнотекстового
    обсуждения документа (см. историю решений, Развилка Г).

    Проверяет размер документа ПЕРЕД включением режима (Развилка Б,
    комбинация "дешёвая эвристика + жёсткий отказ") — не пытается
    отправить заведомо слишком большой документ в LLM и не обрезает его
    автоматически (обрезка уничтожает структуру статьи, см. историю
    решений). Закрыта для не-админов тем же принципом fail-closed, что
    /status и staging-callback'и — это управляющая команда, не обычный чат.
    """
    if not update.message or not update.message.from_user:
        return

    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /discuss attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    if not context.args:
        await update.message.reply_text(
            "Использование: /discuss <filename>\n"
            "Имя файла — как оно записано в базе знаний (после Approve)."
        )
        return

    filename = " ".join(context.args).strip()

    content = await asyncio.to_thread(_fetch_document_content, filename)
    if content is None:
        await update.message.reply_text(
            f"⚠️ Документ '{filename}' не найден в базе знаний. "
            f"Проверьте точное имя файла (после /approve в Telegram)."
        )
        return

    estimated_tokens = _estimate_tokens(content)
    budget = DISCUSS_NUM_CTX - DISCUSS_RESERVED_TOKENS
    if estimated_tokens > budget:
        await update.message.reply_text(
            f"⚠️ Документ слишком объёмный для /discuss "
            f"(~{estimated_tokens} токенов, лимит ~{budget}). "
            f"Требуется суммаризация или разбивка на части — это отдельная, "
            f"пока не реализованная функциональность."
        )
        return

    discussion_sessions[user_id] = filename
    await update.message.reply_text(
        f"📖 Режим обсуждения включён: {filename} (~{estimated_tokens} токенов).\n"
        f"Задавайте вопросы по документу — обычные сообщения теперь идут "
        f"в этот контур. История предыдущего диалога не учитывается, "
        f"только текст документа и текущий вопрос.\n"
        f"/enddiscuss — выйти из режима."
    )


async def handle_enddiscuss(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /enddiscuss — выключает режим /discuss, возвращает
    пользователя к обычному RAG-режиму (см. историю решений, Развилка Г).
    """
    if not update.message or not update.message.from_user:
        return

    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    filename = discussion_sessions.pop(user_id, None)
    if filename:
        await update.message.reply_text(f"📖 Режим обсуждения завершён: {filename}")
    else:
        await update.message.reply_text("Режим обсуждения не был активен.")


# TV_MODE (28.10): «/tv» включает режим, в нём текст и голос идут телевизору без префикса.
TV_MODE_S = 300
TV_MODE_EXIT = {"хватит", "выйти", "выход", "закончили", "конец", "выключи режим", "режим выключи"}
TV_MODE_ON = (
    "📺 Режим телевизора включён. «хватит» — выйти; 5 минут без команд — выключится сам.\n"
    "Пиши или говори: «вниз три», «вправо вправо ок», «назад», «домой».\n"
    "Запомнить пункт: «запомни настройки домой вниз два ок» → потом «открой настройки».\n"
    "«что помнишь» — список, «забудь настройки» — удалить. Экран видишь ты: бот пишет «отправил», не «сделал»."
)
_tv_mode: dict[int, float] = {}


def _tv_mode_active(user_id: int) -> bool:
    deadline = _tv_mode.get(user_id)
    if deadline is None:
        return False
    if time.time() > deadline:
        _tv_mode.pop(user_id, None)
        return False
    return True


def _tv_exit_word(text: str) -> bool:
    return re.sub(r"[^\w\s]", "", (text or "").lower()).strip() in TV_MODE_EXIT


class _Proved(str):
    """B36 J-1: ответ контура ТВ + структурный исход исполнителя этого вызова (tv_commands.exec_summary)."""
    proof = None


def proved(answer: str, proof) -> "_Proved":
    out = _Proved(answer)
    out.proof = proof
    return out


def _tv_handle_proved(user_id: int, text: str, factory) -> "_Proved":
    """B36 J-1: tv_bot_handler.handle в ЭТОМ потоке + исход исполнителя (отметки сверки, исключения), не текст."""
    tv_bot_handler.tv_commands.exec_reset()
    try:
        answer = tv_bot_handler.handle(user_id, text, factory)
    finally:
        proof = tv_bot_handler.tv_commands.exec_summary()
    return proved(answer, proof)


def _tv_mode_event(answer: str) -> None:
    """(12.11, «единый журнал первым»): режим /tv пишет исполненное в журнал фактов так же, как
    обычный (_run_tv_route) -- иначе после работы в /tv факты и «в каком режиме ТВ» устаревают (живой 17:12–17:16).
    B36 J-1: исход -- router.proved_outcome (PASS только при структурном исходе исполнителя, иначе claimed)."""
    try:
        outcome = router.proved_outcome(answer, getattr(answer, "proof", None))
        if outcome:
            _event("tv", answer, router.tv_kind(answer, outcome))
    except Exception as e:                                   # журнал не должен ронять ответ
        logger.warning("[TV] event failed: %s", type(e).__name__)


async def _tv_answer(user_id: int, text: str) -> str:
    try:
        answer = await asyncio.to_thread(_tv_handle_proved, user_id, text, tv_bot_handler.make_factory())   # B36 J-1
    except Exception:
        logger.exception("[TV] обработчик упал")
        return "Сбой контура управления телевизором, подробности в журнале."
    _tv_mode_event(answer)
    return answer


VOICE_DL_ATTEMPTS = 3


async def _download_voice(voice, path) -> None:
    """Голосовое из Telegram на диск. Повтор — только на транспортных сбоях (NetworkError/TimedOut)."""
    last = None
    for attempt in range(VOICE_DL_ATTEMPTS):
        try:
            tg_file = await voice.get_file(read_timeout=30, connect_timeout=20)
            await tg_file.download_to_drive(custom_path=str(path), read_timeout=60, connect_timeout=20)
            if attempt:
                logger.info("[VOICE] скачано после повтора %d", attempt)
            return
        except Exception as e:
            if not _is_tg_transport_error(e):
                raise
            last = e
            logger.warning("[VOICE] транспорт Telegram, попытка %d: %s: %s", attempt + 1, type(e).__name__, e)
            if attempt + 1 < VOICE_DL_ATTEMPTS:
                await asyncio.sleep(2.0 * (attempt + 1))
    raise last


# 30.10: предел ожидания распознавания. Бот обрабатывает сообщения по очереди — зависшее распознавание
# (13:52, снимок py-spy: поток в stt._probe) молча останавливало ВСЕ ответы. Поток не убить, бот — работает.
STT_TIMEOUT_S = float(os.getenv("OKO_STT_TIMEOUT_S", "60"))


async def _stt_warmup(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Загрузка модели распознавания заранее (первая загрузка может качать модель из сети)."""
    try:
        _, dev = await asyncio.to_thread(stt.load)
        logger.info("[STT] прогрев: модель готова (%s)", dev)
    except Exception as e:
        logger.warning("[STT] прогрев не удался: %s: %s", type(e).__name__, e)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Голосовое -> текст (stt, локально) -> в режиме ТВ на телевизор. Текст в журнал не пишется."""
    msg = update.message
    if not msg or not msg.voice or not msg.from_user:
        return
    user_id = msg.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    if _talk.active(user_id):              # B18: в ТОЛК голосовые Telegram не скачиваются и не распознаются
        await msg.reply_text(sandbox_talk.T_TG_VOICE)
        return
    layer_events.record("L0", "input", "VOICE")   # B31 L0: каждое голосовое
    vdir = config.BASE_DIR / "voice_tmp"
    vdir.mkdir(parents=True, exist_ok=True)
    path = vdir / f"{msg.voice.file_unique_id}.ogg"
    try:
        await _download_voice(msg.voice, path)
    except Exception as e:
        path.unlink(missing_ok=True)
        layer_events.record("L0", "fail", "VOICE_DL_FAIL")
        logger.warning("[VOICE] не скачано: %s: %s", type(e).__name__, e)
        await msg.reply_text(f"🎙 Не скачал голосовое из Telegram ({type(e).__name__}) — сбой связи, "
                             f"не распознавания. Повтори.")
        return
    try:
        text = await asyncio.wait_for(asyncio.to_thread(stt.transcribe, path), timeout=STT_TIMEOUT_S)
    except TimeoutError:
        layer_events.record("L0", "fail", "STT_TIMEOUT")
        logger.error("[VOICE] распознавание не уложилось в %.0f с — прервано, бот продолжает работу", STT_TIMEOUT_S)
        await msg.reply_text("🎙 Распознавание зависло и прервано — бот работает дальше. Повтори голосовое; "
                             "если повторится — перезапусти службу.")
        return
    except stt.SttUnavailable as e:
        layer_events.record("L0", "fail", "STT_FAIL")
        await msg.reply_text(f"🎙 Распознавание речи недоступно: {e}")
        return
    except Exception as e:
        layer_events.record("L0", "fail", "STT_FAIL")
        logger.exception("[VOICE] сбой распознавания")
        await msg.reply_text(f"🎙 Не получилось распознать: {type(e).__name__}")
        return
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:  # после таймаута файл ещё открыт зависшим потоком распознавания
            pass
    logger.info("[VOICE] user=%s символов=%d режим_тв=%s", user_id, len(text), _tv_mode_active(user_id))
    if not text:
        await msg.reply_text("🎙 Не расслышал. Повтори чуть громче или ближе к микрофону.")
        return
    if _tv_mode_active(user_id):
        if _tv_exit_word(text):
            _tv_mode.pop(user_id, None)
            await msg.reply_text(f"🎙 понял: «{text}»\n📺 Режим телевизора выключен.")
            return
        _tv_mode[user_id] = time.time() + TV_MODE_S
        answer = await _tv_answer(user_id, text)
        await msg.reply_text(f"🎙 понял: «{text}»\n{answer}")
        return
    # ROUTER (этап B, 01.11): голос вне /tv -- тот же маршрут, что текст; не узнано -> мозг.
    heard = f"🎙 понял: «{text}»\n"
    if user_id not in discussion_sessions:
        routed = await _route_reply(context.application, user_id, text, text)
        if routed is not None:
            await _send_routed(msg, heard, routed, user_id)
            _note_reply(user_id, "route")         # RATING (12.11)
            return
    answer = await _brain_answer(context.application, user_id, text, reserve=len(heard))
    await _reply_with_retry(msg, heard + answer, user_id)


def _amb_keyboard(rows) -> InlineKeyboardMarkup:
    """AMB_MUSIC: (подпись, callback_data) из amb_music.panel -> кнопки Telegram (модуль telegram не знает)."""
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


async def handle_amb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/amb -- пульт подсветки под музыку (AMB_MUSIC, 04.11): ползунки R/G/B кнопками, статика/переход, старт/стоп.
    «/amb стоп», «/amb старт». Только админ, отказ молчаливый (как /tv). Файлы пульта и ожидание моста -- в потоке."""
    if not update.message or not update.message.from_user:
        return
    if update.message.from_user.id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, update.message.from_user.id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    arg = " ".join(context.args).strip().lower() if context.args else ""
    note = ""
    try:
        if arg in ("стоп", "stop", "выкл", "выключи"):
            note = await asyncio.to_thread(amb_music.stop) or "🎵 Не работала."
        elif arg in ("старт", "start", "вкл", "включи"):
            note = await asyncio.to_thread(amb_music.start, {})
        text, rows = await asyncio.to_thread(amb_music.panel_now)
    except Exception:
        logger.exception("[AMB] /amb упал")
        await update.message.reply_text("Сбой пульта подсветки, подробности в журнале.")
        return
    await update.message.reply_text((note + "\n\n" if note else "") + text, reply_markup=_amb_keyboard(rows))


async def _handle_amb_choice(query, data: str) -> None:
    """Кнопка пульта: ответ на нажатие сразу (ожидание старта моста до 8 с), потом правка сообщения."""
    await _answer_callback_safely(query)
    try:
        note = await asyncio.to_thread(amb_music.on_button, data)
        text, rows = await asyncio.to_thread(amb_music.panel_now)
    except Exception:
        logger.exception("[AMB] кнопка %s", data)
        return
    await _edit_message_safely(query, (note + "\n\n" if note else "") + text, reply_markup=_amb_keyboard(rows))


async def handle_tv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Команда /tv — управление телевизором Philips (JointSpace API v6).

    Префикс обязателен, и это решение, а не удобство: разбор команд
    телевизора НЕ подключён к общему потоку сообщений. Иначе любой вопрос не
    про телевизор получал бы отказ разбора вместо ответа Ока, неадмин получал
    бы отказ доступа на любую свою реплику, а висящее ожидание подтверждения
    перехватывало бы следующую фразу Оператора, чем бы она ни была.

    Проверка прав — молчаливым возвратом, как в /enddiscuss и /newepoch:
    посторонний не должен узнавать о существовании команды. Внутри
    tv_bot_handler права проверяются повторно — на случай вызова не отсюда.

    asyncio.to_thread обязателен. tv_bot_handler.handle делает синхронные
    HTTPS-запросы с таймаутом 5 с; в событийном цикле это заблокировало бы
    ВСЕХ остальных пользователей на время ответа телевизора.
    """
    if not update.message or not update.message.from_user:
        return

    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    payload = " ".join(context.args) if context.args else ""
    if _tv_exit_word(tv_nav.canonical(payload)):
        _tv_mode.pop(user_id, None)
        await update.message.reply_text("📺 Режим телевизора выключен.")
        return
    if not payload:
        _tv_mode[user_id] = time.time() + TV_MODE_S
        await update.message.reply_text(TV_MODE_ON)
        return
    try:
        answer = await asyncio.to_thread(
            _tv_handle_proved,                               # B36 J-1: + структурный исход исполнителя
            user_id,
            payload,
            tv_bot_handler.make_factory(),
        )
    except Exception:
        # Контур телевизора не должен ронять бота. Текст пользователю без
        # подробностей, подробности — в журнал.
        logger.exception("[TV] обработчик /tv упал")
        answer = "Сбой контура управления телевизором, подробности в журнале."
    else:
        _tv_mode_event(answer)                               # /tv <команда> -- тоже в журнал фактов

    await update.message.reply_text(answer)


async def _broadcast_to_admins(
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    reply_markup=None,
) -> None:
    """Рассылает сообщение всем ID из config.ADMIN_USER_IDS. Использует
    context.bot — атрибут Application, не модуль bot.py (имя совпадает
    с именем этого файла, что создавало путаницу в черновике API).
    Отправка best-effort: сбой доставки одному админу не должен прервать
    рассылку остальным.

    reply_markup опционален — общая функция используется и для текстовых
    алертов о деградации (без клавиатуры), и для staging-уведомлений
    (с InlineKeyboardMarkup Approve/Reject/категория). Раньше это были бы
    две похожие функции рассылки с одинаковой логикой обхода
    ADMIN_USER_IDS — извлечено в одну, специализированные обёртки
    (_send_admin_alert) сохранены для мест, которым не нужна клавиатура.
    """
    if not config.ADMIN_USER_IDS:
        logger.warning("Broadcast triggered but ADMIN_USER_IDS is empty — no Telegram recipients.")
        return
    for admin_id in config.ADMIN_USER_IDS:
        try:
            await context.bot.send_message(chat_id=admin_id, text=text, reply_markup=reply_markup)
        except Exception as e:
            logger.error(f"Failed to deliver message to admin_id={admin_id}: {e}")


async def _send_admin_alert(context: ContextTypes.DEFAULT_TYPE, message: str) -> None:
    """Обёртка над _broadcast_to_admins специально для алертов деградации —
    сохраняет префикс ⚠️ [ALERT], не подходящий для других типов сообщений
    (например, staging-уведомлений, у которых другой тон и есть кнопки).
    """
    await _broadcast_to_admins(context, f"⚠️ [ALERT] {message}")


async def alert_checker_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Периодическая проверка деградации через JobQueue — pull-модель.
    Governor и input_monitor не знают о Telegram и не инициируют отправку
    сами; bot.py опрашивает их метрики и решает, нужен ли алерт. Это
    сохраняет AgentGovernor чистым от I/O-зависимостей.

    Раздельные пороги для входа (input_monitor — качество фильтрации
    запросов) и выхода (governor.monitor — качество ответов модели):
    рост одного без другого диагностически означает разное (см. docstring
    process_logic). last_alert_state_* в Registry защищает от спама —
    алерт шлётся только на переходе NORMAL -> ALARM, не на каждый цикл
    опроса, пока степень деградации остаётся стабильно высокой.
    """
    governor: AgentGovernor = context.application.bot_data["governor"]
    input_monitor: ComplianceMonitor = context.application.bot_data["input_monitor"]
    registry = governor.registry

    await _check_and_alert(
        context,
        monitor=governor.monitor,
        state_key="last_alert_state_compliance",
        registry=registry,
        label="Compliance (качество ответов модели)",
    )
    await _check_and_alert(
        context,
        monitor=input_monitor,
        state_key="last_alert_state_input",
        registry=registry,
        label="Input filtering (подозрение на атаку/спам)",
    )


async def _check_and_alert(
    context: ContextTypes.DEFAULT_TYPE,
    monitor: ComplianceMonitor,
    state_key: str,
    registry: Registry,
    label: str,
) -> None:
    """Общая логика для одного монитора. Вынесена отдельно, чтобы не
    дублировать проверку sample_size/threshold/state-transition дважды
    (для compliance и для input) с риском разойтись в деталях.
    """
    sample_size = monitor.get_sample_size()
    if sample_size < config.ALERT_MIN_SAMPLE_SIZE:
        # Недостаточно данных, чтобы доверять error_rate — НЕ трогаем
        # текущее last_alert_state. get_error_rate() при пустом/почти
        # пустом окне вернёт 0.0 (см. monitor.py), что выглядело бы как
        # "всё хорошо", хотя на самом деле это просто "пока нет данных",
        # не подтверждённое здоровье. Молчим, не сбрасываем и не алертим.
        return

    error_rate = monitor.get_error_rate()
    previous_state = registry.get_state(state_key, "NORMAL")

    if error_rate > config.ALERT_ERROR_THRESHOLD:
        # WARNING, не CRITICAL: эта строка повторяется каждый цикл опроса,
        # пока тревога держится, а process_watchdog считает любые строки
        # ERROR/CRITICAL в логе и при превышении лимита шлёт SIGTERM
        # процессу. Деградация КАЧЕСТВА ответов (или всплеск блокировок
        # входа) — не отказ инфраструктуры, перезапуск её не лечит и
        # обнулил бы окно монитора. Настоящие обрывы связи с Ollama по-
        # прежнему пишутся на уровне ERROR в governor._route_to_llm.
        logger.warning(
            "%s: error_rate=%.1f%% exceeds threshold=%.1f%% (sample_size=%d)",
            label, error_rate * 100, config.ALERT_ERROR_THRESHOLD * 100, sample_size,
        )
        if previous_state == "NORMAL":
            registry.update_state(state_key, "ALARM")
            await _send_admin_alert(
                context,
                f"{label}: error_rate {error_rate:.1%} превышает порог "
                f"{config.ALERT_ERROR_THRESHOLD:.1%} (окно={sample_size} событий)",
            )
        # Если previous_state уже ALARM — не повторяем отправку, это и есть
        # защита от спама при стабильно высокой деградации.
    else:
        if previous_state == "ALARM":
            logger.info("%s: error_rate вернулся в норму (%.1f%%)", label, error_rate * 100)
            registry.update_state(state_key, "NORMAL")
            await _send_admin_alert(context, f"{label}: восстановлено, error_rate={error_rate:.1%}")


async def handle_memory(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Детерминированный ответ на «что ты обо мне хранишь» - из memory.db, без LLM.
    Аудит 06.10: модель на этот вопрос уверенно отвечала «личные данные не
    хранятся», хотя журнал хранит всю переписку."""
    if update.message is None or update.effective_user is None:
        return
    # ADMIN_GATE (25.10): fail-closed, как /discuss и обычный чат. Без проверки
    # посторонний получал сводку и resolve() создавал ему subject в memory.db.
    if update.effective_user.id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /memory attempt from user_id=%s", update.effective_user.id)
        return
    if not _owner_chat_ok(update, update.effective_user.id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    from datetime import datetime as _dt
    core = _get_memory()
    inv = core.inventory(core.resolve("telegram", str(update.effective_user.id)))
    f = lambda t: _dt.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "-"
    ttl = globals().get("MEMORY_TTL_DAYS")
    lines = [
        "ПАМЯТЬ (прямо из memory.db, без участия модели)",
        f"записей: {inv['events']} - ваши вопросы и ответы Око, после маскирования ключей и паролей",
        f"период: {f(inv['first_ts'])} - {f(inv['last_ts'])}",
        f"каналы: {', '.join(ch for ch, _ in inv['aliases']) or '-'}",
        f"производных ярлыков и выводов о вас: {inv['derived_labels']}",
        f"срок хранения: {f'{ttl:g} дн.' if ttl else 'не ограничен'}",
        "также: снапшоты базы (копии журнала), логи службы (без текста сообщений)",
        "удаление: /forget" if "handle_forget" in globals() else "удаление: команда /forget ещё не подключена",
    ]
    await update.message.reply_text("\n".join(lines))


def _retry_in_text(governor) -> str:
    try:
        return f"{float(governor.transport_retry_in()):.0f}"
    except Exception:
        return "-"


def _is_tg_transport_error(err) -> bool:
    """TG_TRANSPORT (M5b): сетевой сбой связи с Telegram (NetworkError/TimedOut,
    напр. getaddrinfo failed). BadRequest в PTB -- тоже подкласс NetworkError,
    но это содержательный отказ API (Query is too old, Message is not
    modified) -- НЕ транспорт. InvalidToken/Forbidden -- не NetworkError и
    остаются красными (решение Оператора 4)."""
    from telegram.error import NetworkError
    return isinstance(err, NetworkError) and not isinstance(err, BadRequest)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Без обработчика исключение в команде терялось молча (аудит 06.10: /status
    падал на каждом вызове, Оператор не получал ответа вообще)."""
    if _is_tg_transport_error(context.error):
        # Жёлтый: связь с Telegram пропала/таймаут; ответить всё равно нечем.
        logger.warning("[TG_TRANSPORT] %s: %s", type(context.error).__name__, context.error)
        return
    logger.error("Unhandled exception in handler: %r", context.error, exc_info=context.error)
    msg = update.effective_message if isinstance(update, Update) else None
    if msg is not None:
        try:
            await msg.reply_text("[ERR: INTERNAL] Внутренняя ошибка обработчика, подробности в логе службы.")
        except Exception:
            pass


TELEMETRY_TAIL_BYTES = 256 * 1024


def _telemetry_status_text() -> str:
    """HUD v2 для /status: последние [CTX] main / [DEPTH] / [EPOCH] / P1 / [VECTOR_S] из хвоста
    лога — тот же разбор, что у HUD (hud_state). Только чтение, текста сообщений нет."""
    if config.OKO_LOG_FILE is None:
        return "лог не задан (OKO_LOG_FILE) -> телеметрии нет"
    try:
        import hud_state
        w = hud_state.LogWatcher(config.OKO_LOG_FILE, start_tail=TELEMETRY_TAIL_BYTES)
        if not w.poll():
            return "лог не найден"
        snap = hud_state.telemetry_snapshot(w, time.time())
        return "\n".join(text for text, _ in hud_state.telemetry_rows(snap))
    except Exception as e:
        return f"ошибка чтения лога ({type(e).__name__})"


def _talk_mode_text(user_id: int) -> str:
    if not _talk.active(user_id):
        return "БОЕВОЙ (ДОМ)"
    left = _talk.left_s(user_id) or 0
    return f"ТОЛК · СПАРРИНГ · READ-ONLY, автосброс через {int(left // 60)} мин"


SIGMA_MISSING_STATUS = "Σ: модуль не загружен, боевой режим = HALT"


def _sigma_status_line() -> str:
    """B33 v2 C7 (claim_check п.5): /status называет боевой Σ без модуля шлюза первой строкой; иначе -- пусто."""
    try:
        return SIGMA_MISSING_STATUS + "\n\n" if tv_bot_handler.sigma_module_missing_live() else ""
    except Exception:  # noqa: BLE001 - строка отчёта не роняет /status
        return ""


async def handle_consent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """B34 attempt 3 (Operator Q1 / Q7): host-only `/consent` -- Telegram command routed before the model. The bot
    shows the exact allow line (src/consent_bot.py); the live handler (src/consent_handler.py) writes the journal entry and the seal only
    after the key fingerprint was confirmed here. The desktop window has no route to this command (not in its
    handler map) and the handler refuses any channel but Telegram."""
    if not update.message or not update.message.from_user:
        return
    user_id = update.message.from_user.id
    if getattr(update.message, "channel", "telegram") == "telegram" and not _chat_private_self(update, user_id):
        return                                     # B35 fix: /consent only in the sender's own private chat; group -> silence
    import consent as _cs
    import consent_bot as _ch
    import secrets_paths as _sp
    chan = getattr(update.message, "channel", "telegram")
    try:
        answer = await asyncio.to_thread(
            _ch.telegram_command, list(context.args or []), is_host=host_only.is_host(user_id, config),
            channel=chan, secret_path=_sp.secrets_dir() / "consent_ed25519", db=_cs.default_db(),
            pending_dir=Path(config.BASE_DIR) / "consent_pending", questions_dir=Path(config.BASE_DIR) / "consent_pending")
    except Exception as e:  # noqa: BLE001 -- the command never takes the bot down; nothing is sealed on an error
        logger.warning("[CONSENT] failed: %s", type(e).__name__)
        answer = "Сбой команды согласий, ничего не подписано (подробности в журнале)."
    await reply_in_parts(update.message, answer)     # B45: the card of a big block is longer than one message


async def handle_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Админ-команда /status — снимок здоровья системы без чтения логов.
    Закрыта по умолчанию: без ADMIN_USER_IDS в .env команда не отвечает
    никому, а не отвечает всем — намеренный fail-closed выбор, т.к. в
    отчёте есть last_error и счётчики, не предназначенные для рядовых
    пользователей.
    """
    if not update.message or not update.message.from_user:
        return

    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /status attempt from user_id=%s", user_id)
        return  # не подтверждаем и не отрицаем существование команды
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    governor: AgentGovernor = context.application.bot_data["governor"]
    input_monitor: ComplianceMonitor = context.application.bot_data["input_monitor"]
    state = governor.registry.get_status()["state"]

    discuss_line = (
        f"active_discuss: {discussion_sessions[user_id]}"
        if user_id in discussion_sessions
        else "active_discuss: none"
    )

    sleep_text = await asyncio.to_thread(_sleep_status_text)
    telemetry_text = await asyncio.to_thread(_telemetry_status_text)

    report = (
        f"{_sigma_status_line()}"
        "KERNEL STATUS\n"
        f"status: {state['status']}\n"
        f"current_task: {state['current_task']}\n"
        f"last_error: {state['last_error']}\n"
        f"{discuss_line}\n"
        "\n"
        "COMPLIANCE (cumulative, since boot)\n"
        f"total_requests: {state['total_requests']}\n"
        f"compliance_violations: {state['compliance_violations']}\n"
        f"compliance_check_failures: {state['compliance_check_failures']}\n"
        f"last_compliance_status: {state['last_compliance_status']}\n"
        f"input_blocked_count: {state['input_blocked_count']}\n"
        "\n"
        f"OUTPUT QUALITY (sliding window, last {governor.monitor.window_size} checked)\n"
        f"sample_size: {governor.monitor.get_sample_size()}\n"
        f"error_rate: {governor.monitor.get_error_rate():.2%}\n"
        f"unchecked_rate: {governor.monitor.get_unchecked_rate():.2%}\n"
        f"alert_state: {state['last_alert_state_compliance']}\n"
        "\n"
        "CIRCUIT BREAKER (CLOSED=норма, OPEN=отказ, HALF_OPEN=проба восстановления)\n"
        f"state: {getattr(governor, 'breaker_state', 'не подключён к governor')}\n"
        "\n"
        "TRANSPORT GATE (связь с Ollama; OPEN=запросы не отправляются)\n"
        f"state: {getattr(governor, 'transport_gate_state', 'не подключён к governor')}\n"
        f"retry_in_s: {_retry_in_text(governor)}\n"
        "\n"
        "SLEEP (M7: сводка лога + дрейф; только наблюдение, порогов нет)\n"
        f"{sleep_text}\n"
        "\n"
        f"TELEMETRY (хвост лога {TELEMETRY_TAIL_BYTES // 1024} КБ; рубеж этап 1 — наблюдение)\n"
        f"{telemetry_text}\n"
        "\n"
        "DEGRADATION MARKERS\n"
        f"transport_failures: {state.get('transport_failures', 0)}\n"
        f"stagnation_breaks: {state.get('stagnation_breaks', 0)}\n"
        f"last_stagnation_reason: {state.get('last_stagnation_reason')}\n"
        "\n"
        f"MODE (B18): {_talk_mode_text(update.message.from_user.id)}\n"
        "\n"
        f"INPUT FILTERING (sliding window, last {input_monitor.window_size} checked)\n"
        f"sample_size: {input_monitor.get_sample_size()}\n"
        f"error_rate: {input_monitor.get_error_rate():.2%}\n"
        f"alert_state: {state['last_alert_state_input']}\n"
    )
    await update.message.reply_text(report)


# Состояние модуля, не bot_data — это чисто внутренняя дедупликация
# уведомлений о pending_tasks, не разделяемое состояние между компонентами
# системы (см. историю решений). При рестарте процесса очищается, что
# намеренно: сброс при рестарте — приемлемый UX (см. историю решений),
# не баг, который нужно переживать через персистентность.
_notified_uuids: set[str] = set()


async def staging_monitor_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Периодический опрос StagingRepository для HITL-уведомлений.

    ИЗМЕНЕНО (см. историю решений — миграция pending_tasks в SQL):
    раньше это был Registry.pending_tasks, JSON-файл с read-merge-write
    гонкой между процессами (bot.py / run_system.py), дававшей
    воспроизведённый lost update при конкурентной записи. StagingRepository
    делает то же самое через SQLite-транзакции — get_all_tasks() всегда
    читает актуальное состояние с диска через db.get_connection(), явный
    refresh_state()-подобный шаг больше не нужен: SQL уже единый источник
    правды между процессами, не требующий ручного перечитывания.

    Дедупликация "уже уведомили об этом uuid" по-прежнему живёт в
    _notified_uuids, не в самой репозитории — то же разделение
    ответственности, что было с Registry.

    Клавиатура для новой задачи включает и категорию, и Approve/Reject
    в ОДНОМ сообщении (см. историю решений — Развилка 1, post-hoc выбор
    категории вместо отдельного шага до/после Approve).
    """
    staging_manager: StagingManager = context.application.bot_data["staging_manager"]
    pending = staging_manager.repo.get_all_tasks()

    current_uuids = set(pending.keys())

    # Новые задачи, о которых ещё не уведомляли
    new_uuids = current_uuids - _notified_uuids
    for task_uuid in new_uuids:
        task = pending[task_uuid]
        filename = Path(task["original_path"]).name if "original_path" in task else task_uuid
        keyboard = _category_keyboard(task_uuid)
        await _broadcast_to_admins(
            context,
            f"📄 Новый файл ждёт подтверждения:\n{filename}\nUUID: {task_uuid}\n"
            f"Категория: не выбрана",
            reply_markup=keyboard,
        )
        _notified_uuids.add(task_uuid)

    # Задачи, которые исчезли из pending_tasks (approve/reject произошёл
    # где-то ещё, например через /approve как текстовую команду, не только
    # через callback-кнопку) — убираем из кэша, иначе он растёт бесконечно.
    stale_uuids = _notified_uuids - current_uuids
    _notified_uuids.difference_update(stale_uuids)


def _index_approved_file_in_thread(file_path: Path, override_category: str | None) -> str:
    """Выполняется внутри asyncio.to_thread из handle_staging_callback.

    Собственный sqlite3.Connection обязателен — connection-объекты SQLite
    не переносимы между потоками (тот же паттерн, что уже используется в
    _fetch_history/_save_exchange/_fetch_document_content в этом файле).
    conn.close() в finally гарантирует отсутствие утечки соединения даже
    при исключении внутри process_single.
    """
    if config.COLLECTOR:                        # COLLECTOR (13.11): в индексы/базу знаний -- ничего
        logger.info("[COLLECTOR] index skipped file=%s", Path(file_path).name)
        return COLLECTOR_TEXT
    conn = db.get_connection()
    try:
        return knowledge_indexer.process_single(
            file_path, conn, override_category=override_category
        )
    finally:
        conn.close()


async def _answer_callback_safely(query, *args, **kwargs) -> None:
    """CALLBACK_ANSWER_EARLY: Telegram принимает answer() только ~15 с после
    нажатия. Просроченный запрос (бот был занят или перезапускался) не должен
    отменять approve/reject: только WARNING в лог.
    CALLBACK_EDGE_GUARD: аргументы (текст, show_alert) пробрасываются как есть."""
    try:
        await query.answer(*args, **kwargs)
    except BadRequest as e:
        logger.warning("Callback answer failed (query expired?): %s", e)


async def _edit_message_safely(query, text: str, **kwargs) -> None:
    """CALLBACK_EDGE_GUARD: повторный клик по той же кнопке даёт тот же текст ->
    BadRequest "Message is not modified" -> раньше необработанное исключение,
    [ERROR] в логе и [ERR: INTERNAL] оператору. Сообщение уже в нужном
    состоянии: DEBUG. Прочие BadRequest (сообщение удалено/слишком старое) --
    WARNING: действие (approve/reject/запись) уже выполнено, падать нельзя."""
    try:
        await query.edit_message_text(text, **kwargs)
    except BadRequest as e:
        if "not modified" in str(e).lower():
            logger.debug("Callback message unchanged (repeat click): %s", e)
        else:
            logger.warning("Callback message edit failed: %s", e)


class _IndexingFailed(Exception):
    """M3_INGEST_GUARD: сбой ИНДЕКСАЦИИ после успешного approve. Отдельный тип,
    чтобы ValueError из индексации (UnicodeDecodeError, UnreadableDocumentError
    -- оба подклассы ValueError) не попадал в ветку "SECURITY: hash mismatch",
    а KeyError -- в ветку "task not found"."""

    def __init__(self, path: Path, cause: BaseException) -> None:
        super().__init__(f"{path.name}: {cause}")
        self.path = path
        self.cause = cause


# Статусы process_single, при которых документ НЕ проиндексирован, а
# перемещён в archived/rejected (см. knowledge_indexer._reject_document).
_REJECTED_STATUSES = frozenset({"empty", "unreadable"})


async def handle_staging_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрабатывает нажатия на inline-кнопках из staging_monitor_job:
    выбор категории (post-hoc, см. историю решений — Развилка 1),
    Approve и Reject. callback_data форматов "cat_<key>_<uuid>",
    "approve_<uuid>", "reject_<uuid>" — все три формата зафиксированы
    здесь и в staging_monitor_job/_category_keyboard, должны оставаться
    синхронными при изменении.
    """
    query = update.callback_query
    if query is None or query.from_user is None:
        return

    user_id = query.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized staging callback attempt from user_id=%s", user_id)
        await _answer_callback_safely(query, "Not authorized.", show_alert=True)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    data = query.data or ""
    governor: AgentGovernor = context.application.bot_data["governor"]
    if data.startswith("doc_"):        # 28.10: выбор судьбы документа (doc_intake)
        await _handle_doc_choice(query, data)
        return
    if data.startswith("amb:"):        # AMB_MUSIC (04.11): ползунки подсветки под музыку
        await _handle_amb_choice(query, data)
        return
    if data.startswith("bnd:"):        # R2c (11.11): связки -- варианты «❓ Уточни», запомнить, заменить, не то
        await _handle_bind_choice(query, data, context.application)
        return
    staging_manager: StagingManager = context.application.bot_data["staging_manager"]

    # --- Выбор категории (ИЗМЕНЕНО — миграция pending_tasks в SQL): не
    # читаем и не переписываем весь словарь задач, точечный UPDATE по
    # uuid через StagingRepository.update_category — тот же lost-update
    # риск, что раньше существовал в Registry.update_state("pending_tasks",
    # весь_словарь), для этого поля больше структурно невозможен: SQL
    # UPDATE ... WHERE uuid = ? не может задеть чужую запись. ---
    for cat_key, cat_label in CATEGORY_LABELS.items():
        prefix = f"cat_{cat_key}_"
        if not data.startswith(prefix):
            continue
        task_uuid = data[len(prefix):]

        task = staging_manager.repo.get_task(task_uuid)
        if task is None:
            await _answer_callback_safely(
                query, "Задача не найдена (уже обработана?).", show_alert=True
            )
            return

        staging_manager.repo.update_category(task_uuid, cat_label)

        # CALLBACK_EDGE_GUARD: ответ на нажатие ДО правки сообщения -- если
        # правка упадёт, кнопка у оператора не останется "крутиться".
        await _answer_callback_safely(query, f"Категория: {cat_label}")
        filename = Path(task["original_path"]).name if "original_path" in task else task_uuid
        await _edit_message_safely(
            query,
            f"📄 Новый файл ждёт подтверждения:\n{filename}\nUUID: {task_uuid}\n"
            f"Категория: {cat_label}",
            reply_markup=_category_keyboard(task_uuid),
        )
        return

    # --- Game watcher candidate approval (games.txt) ---
    # callback_data format: "game_add_<process_name>" / "game_ignore_<process_name>".
    # Added here, not as a separate CallbackQueryHandler, because the
    # existing handler is registered without a pattern filter in main()
    # (app.add_handler(CallbackQueryHandler(handle_staging_callback))) and
    # would intercept every callback query before a second handler could
    # see it. games.txt is read by game_watcher.ps1 (PowerShell, separate
    # NSSM service OkoGameWatcher) every poll cycle - no IPC needed beyond
    # the shared file, same pattern as .env being read by both bot.py and
    # game_watcher.ps1 already.
    if data.startswith("game_add_") or data.startswith("game_ignore_"):
        is_add = data.startswith("game_add_")
        prefix_len = len("game_add_") if is_add else len("game_ignore_")
        process_name = data[prefix_len:]

        # CALLBACK_EDGE_GUARD: ответ ДО записи/правки (было: после -- при сбое
        # edit_message_text answer() не вызывался вовсе).
        await _answer_callback_safely(query)

        if is_add:
            games_file = Path(config.BASE_DIR).parent / "games.txt"
            try:
                existing_lines = []
                if games_file.exists():
                    existing_lines = games_file.read_text(encoding="ascii").splitlines()
                already_present = any(
                    line.strip() == process_name for line in existing_lines
                    if line.strip() and not line.strip().startswith("#")
                )
                if already_present:
                    await _edit_message_safely(query, f"Already in games.txt: {process_name}")
                else:
                    with open(games_file, "a", encoding="ascii") as f:
                        f.write(f"{process_name}\n")
                    await _edit_message_safely(query, f"Added to games.txt: {process_name}")
            except Exception as e:
                logger.error("Failed to add %s to games.txt: %s", process_name, e)
                await _edit_message_safely(query, f"Error adding {process_name}: {e}")
        else:
            await _edit_message_safely(query, f"Ignored: {process_name}")

        return

    # --- Approve / Reject ---
    if data.startswith("approve_"):
        action, task_uuid = "approve", data[len("approve_"):]
    elif data.startswith("reject_"):
        action, task_uuid = "reject", data[len("reject_"):]
    else:
        await _answer_callback_safely(query, "Unknown action.")
        return

    # Ответ на нажатие ДО индексации (эмбеддинги/OCR идут десятки секунд).
    # Раньше answer() стоял в finally: после успешного approve -> BadRequest
    # "Query is too old" -> [ERR: INTERNAL] оператору.
    await _answer_callback_safely(query)

    try:
        if action == "approve":
            # Категория читается ДО staging_manager.approve() — тот удаляет
            # запись из pending_tasks; approve() ничего не знает про
            # категории и не обязан (см. историю решений, Развилка 1).
            task = staging_manager.repo.get_task(task_uuid)
            override_category = task.get("category") if task else None

            # ИСПРАВЛЕНО (см. историю решений — финальная сверка блока №2):
            # approve() делает staging_path.read_bytes() + hashlib.sha256()
            # синхронно — файловый I/O и CPU-bound хэширование прямо в
            # event loop потоке. Для типичных небольших файлов это
            # миллисекунды, но для крупных staged-файлов или файловой
            # системы под сетевой нагрузкой — потенциальный микро-фриз
            # event loop. Оборачиваем ради полноты асинхронности всего
            # handle_staging_callback, тем же принципом, что и
            # process_single ниже — обработчик Telegram-колбэков не должен
            # содержать НИ ОДНОГО блокирующего вызова, независимо от того,
            # насколько он "быстрый" в типичном случае.
            approved_path = await asyncio.to_thread(staging_manager.approve, task_uuid)

            # Раньше вызов был синхронным прямо в этом async-обработчике —
            # OCR/embedding/HTTP-запросы к Ollama внутри process_single
            # (до минуты на PDF с несколькими чанками) полностью подвешивали
            # Telegram-бота для ВСЕХ пользователей на время индексации одного
            # файла. asyncio.to_thread переносит блокирующую работу в отдельный
            # поток; собственный db.get_connection() внутри потока обязателен —
            # sqlite3.Connection не переносим между потоками (тот же паттерн,
            # что уже используется в _fetch_history/_save_exchange/
            # _fetch_document_content в этом же файле).
            # M3_INGEST_GUARD: исключение индексации заворачивается в
            # _IndexingFailed -- ветки KeyError/ValueError ниже относятся
            # ТОЛЬКО к approve() (нет задачи / hash mismatch).
            try:
                status = await asyncio.to_thread(
                    _index_approved_file_in_thread, approved_path, override_category
                )
            except Exception as e:
                raise _IndexingFailed(approved_path, e) from e

            if status == COLLECTOR_TEXT:      # COLLECTOR (13.11): не «indexed» -- честно
                await _edit_message_safely(query, f"⏸ {approved_path.name}: {COLLECTOR_TEXT}")
            elif status in _REJECTED_STATUSES:
                await _edit_message_safely(
                    query,
                    f"⛔ Not indexed: {approved_path.name} ({status}). "
                    f"Файл перемещён в archived/rejected, база знаний не изменена.",
                )
            else:
                cat_note = f", категория: {override_category}" if override_category else ""
                await _edit_message_safely(
                    query,
                    f"✅ Approved and indexed: {approved_path.name} ({status}{cat_note})",
                )
        else:
            # reject() делает staging_path.unlink() синхронно — тот же
            # принцип, что и для approve() выше: обёрнуто ради полноты,
            # не потому что unlink() сам по себе тяжёлая операция.
            await asyncio.to_thread(staging_manager.reject, task_uuid)
            await _edit_message_safely(query, f"❌ Rejected: uuid={task_uuid}")
    except _IndexingFailed as e:
        logger.error(
            "Indexing failed after approve for uuid=%s (%s): %r",
            task_uuid, e.path.name, e.cause,
        )
        await _edit_message_safely(
            query,
            f"⚠️ Indexing failed: {e.path.name}: {e.cause}\n"
            f"Файл остался в staging, задача снята.",
        )
    except KeyError:
        await _edit_message_safely(query, f"⚠️ Task {task_uuid} not found (already processed?)")
    except ValueError as e:
        # Hash mismatch — файл подменён во время ожидания (Вариант Б).
        await _edit_message_safely(query, f"🚨 SECURITY: {e}")
    except Exception as e:
        logger.error(f"Staging callback failed for uuid={task_uuid}: {e}")
        await _edit_message_safely(query, f"⚠️ Error processing {task_uuid}: {e}")
    finally:
        _notified_uuids.discard(task_uuid)


# PRINT_FOLLOWUP (28.10): последний документ админа -> (объект Document, время). Только память процесса:
# после перезапуска бота «печать» без свежего файла честно отвечает «нет документа».
PRINT_FOLLOWUP_S = 600
_last_document: dict[int, tuple] = {}


async def _download_to_incoming(update: Update, doc):
    """Файл из Telegram -> data/incoming/<id>__<имя> (не наблюдаемая папка). -> (id, путь) или None."""
    name = Path(doc.file_name or f"upload_{doc.file_unique_id}.pdf").name
    doc_id, dest = doc_intake.new_path(name)
    try:
        tg_file = await doc.get_file()
        await tg_file.download_to_drive(custom_path=str(dest))
    except Exception as e:
        logger.error("[DOC] download failed %s: %s", name, e)
        await update.message.reply_text(f"⚠️ Не удалось скачать файл: {e}")
        return None
    logger.info("[DOC] получен через Telegram: %s -> %s", name, dest)
    return doc_id, dest


_doc_busy: set = set()


async def _run_print(path: Path, pages, keep: bool):
    """Печать + судьба файла. -> (отчёт, ok). Неудачная печать файл НЕ трогает: можно повторить или удалить."""
    name = doc_intake.display_name(path)
    try:
        res = await asyncio.to_thread(doc_print.print_file, path, pages=pages, workdir=doc_intake.pages_dir(path))
    except Exception as e:  # сбой рендера/печати не должен ронять обработчик
        logger.error("[PRINT] %s: %s: %s", name, type(e).__name__, e)
        return f"⚠️ Печать {name} сорвалась: {type(e).__name__}: {e}\nФайл сохранён — выбери действие ещё раз.", False
    logger.info("[PRINT] %s ok=%s keep=%s | %s", name, res.ok, keep, res.text.replace("\n", " | "))
    if not res.ok:
        return res.text + "\nФайл сохранён — можно повторить печать или удалить.", False
    if keep and config.COLLECTOR:              # COLLECTOR (13.11): файл не уходит в базу знаний
        return res.text + f"\n{COLLECTOR_TEXT} Файл остался во входящих.", True
    if keep:
        dest = await asyncio.to_thread(doc_intake.to_knowledge, path)
        return res.text + f"\n📚 Файл отправлен в базу: {dest.name} — запрос категории придёт следом.", True
    await asyncio.to_thread(doc_intake.remove, path)
    return res.text + "\n🗑 Файл удалён (рабочий процесс, в базу не попал).", True


def _doc_keyboard(doc_id: str, dup) -> InlineKeyboardMarkup:
    acts = ["print", "drop"] if dup else ["print", "printkeep", "keep", "drop"]
    btns = [InlineKeyboardButton(doc_intake.ACTIONS[a], callback_data=f"doc_{a}_{doc_id}") for a in acts]
    return InlineKeyboardMarkup([btns[i:i + 2] for i in range(0, len(btns), 2)])


async def _print_uploaded(update: Update, doc, pages) -> None:
    """Подпись «печать» или «печать» следом: печать сразу, затем удаление (рабочий процесс)."""
    got = await _download_to_incoming(update, doc)
    if got is None:
        return
    doc_id, path = got
    await update.message.reply_text(f"🖨 Принял {doc_intake.display_name(path)}, печатаю…")
    text, ok = await _run_print(path, pages, keep=False)
    await update.message.reply_text(text, reply_markup=None if ok else _doc_keyboard(doc_id, None))


async def _offer_document(update: Update, doc) -> None:
    """Документ без команды: в incoming и кнопки выбора. Дубликат (тот же текст уже в базе) — без «в базу»."""
    await asyncio.to_thread(doc_intake.purge_old)
    got = await _download_to_incoming(update, doc)
    if got is None:
        return
    doc_id, path = got
    dup = await asyncio.to_thread(doc_intake.known_in_knowledge, path)
    note = "\n⚠️ Такой текст уже есть в базе знаний — сохранять повторно незачем." if dup else ""
    logger.info("[DOC] %s ждёт выбора (id=%s, дубликат=%s)", doc_intake.display_name(path), doc_id, dup)
    await update.message.reply_text(f"📄 {doc_intake.display_name(path)}\nЧто сделать?{note}",
                                    reply_markup=_doc_keyboard(doc_id, dup))


async def _handle_doc_choice(query, data: str) -> None:
    """Кнопки doc_<действие>_<id>. Состояние — файл в incoming: после перезапуска бота кнопки работают."""
    action, _, doc_id = data[len("doc_"):].rpartition("_")
    path = doc_intake.find(doc_id)
    if action not in doc_intake.ACTIONS or path is None:
        await _answer_callback_safely(query, "Файл уже обработан или удалён.", show_alert=True)
        await _edit_message_safely(query, "ℹ️ Этот файл уже обработан или удалён.")
        return
    if doc_id in _doc_busy:
        await _answer_callback_safely(query, "Уже выполняется…")
        return
    _doc_busy.add(doc_id)
    try:
        name = doc_intake.display_name(path)
        await _answer_callback_safely(query, doc_intake.ACTIONS[action])
        logger.info("[DOC] %s: выбор %s", name, action)
        if action == "drop":
            await asyncio.to_thread(doc_intake.remove, path)
            await _edit_message_safely(query, f"🗑 {name}: удалён, в базу не попал.")
            return
        if action == "keep" and config.COLLECTOR:   # COLLECTOR (13.11)
            await _edit_message_safely(query, f"{name}: {COLLECTOR_TEXT} Файл остался во входящих.")
            return
        if action == "keep":
            dest = await asyncio.to_thread(doc_intake.to_knowledge, path)
            await _edit_message_safely(query, f"📚 {name} -> база знаний ({dest.name}). "
                                              f"Запрос категории придёт следом.")
            return
        await _edit_message_safely(query, f"🖨 {name}: печатаю…")
        text, ok = await _run_print(path, None, keep=(action == "printkeep"))
        await _edit_message_safely(query, text, reply_markup=None if ok else _doc_keyboard(doc_id, None))
    finally:
        _doc_busy.discard(doc_id)


async def handle_pdf_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приём PDF из Telegram. Файл скачивается прямо в input_dir
    (config.BASE_DIR / "knowledge") — тот же путь, что наблюдает
    run_system.py/KnowledgeHandler. bot.py сам НЕ вызывает
    StagingManager.move_to_staging() напрямую: watcher уже debounce'ит,
    бэкапит и ставит файл в staging сам при обнаружении в input_dir —
    дублировать эту логику здесь означало бы второе место, которое
    должно было бы оставаться синхронным с run_system.py. Выбор категории
    происходит позже, post-hoc, через ту же клавиатуру staging_monitor_job
    (см. историю решений — Развилка 1), когда watcher поставит задачу
    в pending_tasks и bot.py её увидит.
    """
    if not update.message or not update.message.document:
        return

    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized PDF upload attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return

    doc = update.message.document
    _last_document[user_id] = (doc, time.time())
    want_print, print_pages = doc_print.wants_print(update.message.caption)
    if want_print:
        await _print_uploaded(update, doc, print_pages)
        return
    await _offer_document(update, doc)


async def handle_legacy_office(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Старые двоичные .doc/.xls: office_text их не читает. Честный отказ вместо молчания (28.10)."""
    if not update.message or not update.message.document:
        return
    if update.message.from_user.id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, update.message.from_user.id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    name = update.message.document.file_name or "файл"
    await update.message.reply_text(
        f"⚠️ {name}: старый формат Word/Excel (.doc/.xls) не читаю. "
        f"Пересохраните как .docx/.xlsx (Файл → Сохранить как) и пришлите снова."
    )


MEMORY_TTL_DAYS = float(os.getenv("OKO_MEMORY_TTL_DAYS", "0"))  # 0 = TTL выключен; по сроку удаляет только при явном значении


async def handle_forget(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """R1: /forget показывает, что будет удалено; /forget confirm удаляет.
    Удаляется вся память ЭТОГО пользователя: журнал, следы в файлах SQLite
    (WAL, свободные страницы), снапшоты. Необратимо, поэтому два шага."""
    if update.message is None or update.effective_user is None:
        return
    user_id = update.effective_user.id
    if user_id not in config.ADMIN_USER_IDS:  # ADMIN_GATE (25.10), см. handle_memory
        logger.warning("Unauthorized /forget attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    core = _get_memory()
    sid = core.resolve("telegram", str(user_id))
    telegram_note = ("Переписку в самом Telegram это не затрагивает: "
                     "её можно удалить только в приложении Telegram.")
    if not context.args or context.args[0].lower() != "confirm":
        n = core.inventory(sid)["events"]
        await update.message.reply_text(
            f"Будет удалено безвозвратно: {n} записей памяти, их копии в снапшотах "
            f"и следы в файлах базы.\n{telegram_note}\nПодтвердить: /forget confirm"
        )
        return
    n = await asyncio.to_thread(core.forget, sid)
    logger.warning("R1 /forget executed: user=%s events=%s", user_id, n)
    await update.message.reply_text(
        f"Удалено записей: {n}. Журнал, снапшоты и файлы базы очищены.\n{telegram_note}"
    )


def _new_epoch(user_id: int) -> tuple:
    """M7.3: граница эпохи для истории. Журнал, индекс, S и дрейф не трогаются."""
    core = _get_memory()
    sid = core.resolve("telegram", str(user_id))
    ts = core.new_epoch(sid)
    return ts, core.inventory(sid)["events"]


async def handle_newepoch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/newepoch (M7.3, R2): история диалога для модели начинается заново.
    Ничего не удаляет. RAG по эпохе не фильтруется (решение Оператора D3).
    Управляющая команда: fail-closed для не-админов, как /discuss."""
    if not update.message or not update.message.from_user:
        return
    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /newepoch attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    try:
        ts, n = await asyncio.to_thread(_new_epoch, user_id)
    except Exception as e:
        logger.error("[EPOCH] fail=%s %s", type(e).__name__, e)
        await update.message.reply_text("[ERR: EPOCH_FAULT] Эпоха не сменена, история прежняя.")
        return
    logger.info("[EPOCH] new ts=%.0f", ts)
    await update.message.reply_text(
        f"Новая эпоха с {time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))}. "
        f"История диалога для модели начинается заново.\n"
        f"Журнал не удалён ({n} записей), /memory и /forget работают как прежде. "
        f"Поиск по базе знаний (RAG) эпохой не ограничен."
    )


async def handle_force_brain(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/force_brain [минуты|off] (GAME_MODE v2, 02.11): аварийный клапан -- мозг в игре на время.
    Только админ (посторонний не может просадить FPS). Флаг brain_force.flag читает
    game_watcher.ps1: пока он действует, модель из памяти не выгружается."""
    if not update.message or not update.message.from_user:
        return
    user_id = update.message.from_user.id
    if user_id not in config.ADMIN_USER_IDS:
        logger.warning("Unauthorized /force_brain attempt from user_id=%s", user_id)
        return
    if not _owner_chat_ok(update, user_id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    arg = context.args[0].strip().lower() if context.args else ""
    now = time.time()
    if arg in ("off", "0", "стоп", "выкл"):
        removed = await asyncio.to_thread(game_mode.clear_force, config.OKO_GAME_FORCE_FLAG)
        logger.info("[GAME_MODE] force=off removed=%d", int(removed))
        await update.message.reply_text(
            "🧠 Принудительное пробуждение снято." if removed else "🧠 Принудительное пробуждение не было включено.")
        return
    if not game_mode.in_game(config, now):
        await update.message.reply_text("🧠 Игровой режим не активен — мозг и так работает.")
        return
    minutes = config.OKO_GAME_FORCE_MIN
    if arg:
        try:
            minutes = int(arg)
        except ValueError:
            await update.message.reply_text("Формат: /force_brain [минуты] или /force_brain off")
            return
    minutes = max(1, min(minutes, config.OKO_GAME_FORCE_MAX_MIN))
    until = now + minutes * 60
    try:
        await asyncio.to_thread(game_mode.write_force, config.OKO_GAME_FORCE_FLAG, until)
    except OSError as e:
        logger.warning("[GAME_MODE] force=fail %s: %s", type(e).__name__, e)
        await update.message.reply_text("⚠️ Мозг не включён: не удалось записать флаг.")
        return
    gpu = config.OKO_GAME_FORCE_NUM_GPU
    where = ("на видеокарте — FPS просядет" if gpu is None
             else "на процессоре — медленно" if gpu == 0 else "частично на видеокарте")
    logger.info("[GAME_MODE] force=on min=%d num_gpu=%s", minutes, "-" if gpu is None else gpu)
    await update.message.reply_text(
        f"🧠 Мозг включён до {time.strftime('%H:%M', time.localtime(until))} ({where}). "
        f"Досрочно: /force_brain off")


async def memory_ttl_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """R1: события старше MEMORY_TTL_DAYS удаляются с физическим стиранием."""
    if MEMORY_TTL_DAYS <= 0:
        return
    try:
        n = await asyncio.to_thread(_get_memory().apply_ttl, MEMORY_TTL_DAYS)
        if n:
            logger.info("R1 TTL: removed %d events older than %g days", n, MEMORY_TTL_DAYS)
    except Exception as e:
        logger.error("R1 TTL job failed: %s", e)


async def device_watch_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Техника дома -> Telegram (каркас 28.10). Pull-модель, как alert_checker_job: device_watch не знает
    о Telegram, возвращает готовые тексты событий (переходы состояний), отсюда они рассылаются админам.
    asyncio.to_thread обязателен: внутри блокирующий HTTP к облаку SmartThings."""
    try:
        events = await asyncio.to_thread(device_watch.poll_once)
    except Exception as e:  # сбой наблюдения не должен ронять JobQueue
        logger.error("[DEVICES] poll failed: %s: %s", type(e).__name__, e)
        return
    for text in events:
        logger.info("[DEVICES] event: %s", text)
        _event("devices", text)             # EVENTS (этап C)
        await _broadcast_to_admins(context, text)


async def net_context_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Смена сети ПК -> проверка ТВ/SmartThings/Garmin/принтера и одна сводка (29.10, вариант A).
    asyncio.to_thread обязателен: внутри route/arp, поиск ТВ, HTTP к облакам."""
    try:
        texts = await asyncio.to_thread(net_context.poll_once)
    except Exception as e:  # сбой проверки сети не должен ронять JobQueue
        logger.error("[NET] poll failed: %s: %s", type(e).__name__, e)
        return
    for text in texts:
        logger.info("[NET] summary: %s", text.splitlines()[0])
        _event("net", text)                 # EVENTS (этап C)
        await _broadcast_to_admins(context, text)


async def garmin_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Сводка Garmin по расписанию (08:00 утро, 21:00 вечер). Текст строит garmin_report, сеть — в потоке."""
    kind = context.job.data if context.job else "morning"
    try:
        text = await asyncio.to_thread(garmin_report.run, kind)
    except Exception as e:  # сбой сводки не должен ронять JobQueue
        logger.error("[GARMIN] сводка %s: %s: %s", kind, type(e).__name__, e)
        text = f"⚠️ Garmin: сводка не собрана ({type(e).__name__})."
    logger.info("[GARMIN] сводка %s отправлена, символов %d", kind, len(text))
    _event("garmin", text)                  # EVENTS (этап C)
    await _broadcast_to_admins(context, text)


async def handle_garmin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/garmin — сводка сейчас: до 15:00 утренняя, после — вечерняя. Только админ, молча для остальных."""
    if not update.message or not update.message.from_user:
        return
    if update.message.from_user.id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, update.message.from_user.id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    import datetime as _dt
    kind = "morning" if _dt.datetime.now(garmin_report.tz()).hour < 15 else "evening"
    await update.message.reply_text("⌚ Собираю данные Garmin…")
    try:
        text = await asyncio.to_thread(garmin_report.run, kind)
    except Exception as e:
        logger.error("[GARMIN] /garmin: %s: %s", type(e).__name__, e)
        text = f"⚠️ Garmin: сводка не собрана ({type(e).__name__})."
    await update.message.reply_text(text)


def _wol_again() -> None:
    """CAM_VERIFY (03.11 17:24): по кадру экран не засветился после «включи телевизор» -- пакет пробуждения ещё раз.
    B33 v2 C1: клиент -- только через sigma_live.tv_client (боевой Σ: повтора нет, строка WARNING)."""
    import sigma_live
    try:
        tv = sigma_live.tv_client("wol_again")
    except sigma_live.BypassRefused:
        return
    tv.wake()


def _calib_auto():
    """CALIB_AUTO (04.11): /cam calib auto -- бот гасит экран через меню ТВ, калибрует, возвращает экран.
    B33 v2 C1: клиент -- только через sigma_live.tv_client (боевой Σ: отказ текстом, 0 записей)."""
    import sigma_live
    try:
        tv = sigma_live.tv_client("calib_auto")
    except sigma_live.BypassRefused as e:
        return e.text, None
    return camera_watcher.calibrate_auto(tv)


def _cam_before_power_on() -> str:
    """SAFE-06 (04.11, идея Оператора): кадр ДО пробуждения -- ТВ ещё выключен, экран тёмный; snapshot() сам
    пересчитает углы, если камеру сдвинули. Строка -- только при пересчёте."""
    return camera_watcher.snapshot().note


async def handle_cam(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cam (03.11) — кадр экрана ТВ с камеры: вырезка экрана + признаки (вкл/выкл, цвет, изменение).
    /cam full — ещё и весь кадр. /cam calib — найти экран на кадре (ТВ выключен) и сохранить его углы. /cam calib auto — экран гасит бот через меню ТВ (04.11). Только админ, молча для остальных. В историю и контекст мозга не пишется."""
    if not update.message or not update.message.from_user:
        return
    if update.message.from_user.id not in config.ADMIN_USER_IDS:
        return
    if not _owner_chat_ok(update, update.message.from_user.id):   # B35 fix: owner only in his own private chat; group / channel -> silence
        return
    if not camera_watcher.enabled():
        await update.message.reply_text("📷 Камера не настроена: нет OKO_CAM_HOST / OKO_CAM_USER в .env.")
        return
    if context.args and context.args[0].lower() == "calib":     # 03.11: углы экрана по кадру (ТВ выключен)
        try:
            if len(context.args) > 1 and context.args[1].lower() == "auto":   # CALIB_AUTO (04.11): экран гасит бот
                await update.message.reply_text("⏳ Гашу экран через меню ТВ и калибрую камеру (~1.5 мин). "
                                                "Пульт не трогай.")
                text, path = await asyncio.to_thread(_calib_auto)
            else:
                text, path = await asyncio.to_thread(camera_watcher.calibrate)
        except Exception as e:
            logger.warning("[CAM] /cam calib: %s", type(e).__name__)
            await update.message.reply_text(f"📷 Калибровка не прошла: {e}")
            return
        if path is None:
            await update.message.reply_text(text)
        else:
            with open(path, "rb") as f:
                await update.message.reply_photo(f, caption=text)
        return
    try:
        shot = await asyncio.to_thread(camera_watcher.snapshot)
    except Exception as e:
        logger.warning("[CAM] /cam: %s", type(e).__name__)
        await update.message.reply_text(f"📷 Кадр не снят: {e}")
        return
    with open(shot.crop_path, "rb") as f:
        await update.message.reply_photo(f, caption=shot.text())
    if context.args and context.args[0].lower() == "full":
        with open(shot.frame_path, "rb") as f:
            await update.message.reply_photo(f, caption="📷 Весь кадр (два объектива).")


async def heartbeat_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обновляет mtime heartbeat-файла — единственное назначение этой
    функции. process_watchdog.py читает mtime этого файла и сравнивает с
    WATCHDOG_HEARTBEAT_TIMEOUT_SEC: если файл не обновлялся дольше
    таймаута, watchdog считает event loop зависшим (deadlock) и шлёт
    SIGTERM. Запись через Path.touch() — O(1) дисковая операция, не
    создаёт значимой нагрузки при интервале 30с.
    """
    heartbeat_file = config.BASE_DIR / "bot.heartbeat"
    heartbeat_file.touch()


# --- M7.1/M7.2 «сон» (SLEEP_CYCLE, 20.10) ---
# Простой = нет апдейтов от админов >= SLEEP_IDLE_S и TransportGate CLOSED;
# не чаще SLEEP_MIN_INTERVAL_S (время последней сводки берётся из ops.db,
# переживает рестарт). Без LLM и без записи в знания/память: читает лог
# (config.OKO_LOG_FILE) и пишет одну строку в ops.db. Сбой -> WARNING
# [SLEEP_FAIL] (не ERROR: наблюдение не должно краснить светофор).
# Состояние модуля, как _notified_uuids: при рестарте простой считается заново.
_sleep_state: dict = {"last_activity": time.time(), "last_attempt": None, "disabled_logged": False}


async def _touch_activity(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """group=-1: отмечает активность только админов (посторонний спам не
    должен откладывать сон). Не останавливает обработку в группе 0."""
    user = getattr(update, "effective_user", None)
    if user is not None and user.id in config.ADMIN_USER_IDS and _owner_chat_ok(update, user.id):   # B35 fix: not from a group
        _sleep_state["last_activity"] = time.time()


def _sleep_status_text() -> str:
    try:
        line = sleep_digest.status_line(config.OPS_DB_PATH)
    except Exception as e:
        line = f"SLEEP: ошибка чтения ops.db ({type(e).__name__})"
    idle_min = (time.time() - _sleep_state["last_activity"]) / 60.0
    log_src = "задан" if config.OKO_LOG_FILE else "НЕ ЗАДАН (OKO_LOG_FILE) -> сон выключен"
    return f"{line}\nidle_min: {idle_min:.0f}\nlog: {log_src}"


RAG_HYGIENE_TIMEOUT_S = 120.0
_RAG_KEYS = ("rows", "missing", "partial", "orphans", "orphan_chunks", "no_hash")


def _rag_hygiene_counts() -> Optional[dict]:
    """M7.4: dry-run скан rag_resync (только чтение SQLite + ChromaDB). None --
    oko_rag недоступен. Импорт ленивый: rag_resync нужен только во сне."""
    import rag_resync
    from contextlib import closing
    if not knowledge_indexer.RAG_SYNC_AVAILABLE:
        return None
    with closing(db.get_connection()) as conn:
        collection = knowledge_indexer.oko_rag_indexer.get_collection()
        return rag_resync.hygiene_counts(conn, collection)


async def _log_rag_hygiene() -> None:
    """[RAG_HYGIENE] перед сводкой сна -> попадает в ту же сводку. Только числа.
    Сбой/таймаут -> WARNING (наблюдение не краснит светофор) и сон идёт дальше."""
    if not getattr(config, "OKO_RAG_HYGIENE", True):
        return
    try:
        counts = await asyncio.wait_for(asyncio.to_thread(_rag_hygiene_counts),
                                        timeout=RAG_HYGIENE_TIMEOUT_S)
        if counts is None:
            logger.info("[RAG_HYGIENE] skip=unavailable")
            return
        values = [int(counts[k]) for k in _RAG_KEYS]
    except Exception as e:
        logger.warning("[RAG_HYGIENE] fail=%s", type(e).__name__)
        return
    logger.info("[RAG_HYGIENE] " + " ".join(f"{k}=%d" for k in _RAG_KEYS), *values)


async def sleep_cycle_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    if config.OKO_LOG_FILE is None:
        if not _sleep_state["disabled_logged"]:
            logger.info("[SLEEP] disabled: OKO_LOG_FILE not set")
            _sleep_state["disabled_logged"] = True
        return
    if game_mode.in_game(config):   # GAME_MODE v2: сон (RAG_HYGIENE: Chroma/диск) -- после игры
        logger.debug("[SLEEP] skip: game_mode")
        return
    governor = context.application.bot_data["governor"]
    try:
        db_last = await asyncio.to_thread(sleep_digest.last_sleep_ts, config.OPS_DB_PATH)
    except Exception as e:
        logger.warning("[SLEEP_FAIL] ops.db read: %s: %s", type(e).__name__, e)
        return
    marks = [t for t in (db_last, _sleep_state["last_attempt"]) if t is not None]
    ok, reason = sleep_digest.should_sleep(
        time.time(), _sleep_state["last_activity"], max(marks) if marks else None,
        getattr(governor, "transport_gate_state", "UNKNOWN"),
        config.SLEEP_IDLE_S, config.SLEEP_MIN_INTERVAL_S,
    )
    if not ok:
        logger.debug("[SLEEP] skip: %s", reason)
        return
    _sleep_state["last_attempt"] = time.time()  # до await: повторный тик не войдёт
    await _log_rag_hygiene()  # M7.4: до run_once -> строка войдёт в эту же сводку
    try:
        res = await asyncio.to_thread(
            sleep_digest.run_once, config.OKO_LOG_FILE, config.OPS_DB_PATH,
            baseline_since=getattr(config, "OKO_DRIFT_BASELINE_SINCE", None))
        if res.get("status") == "no_new_lines":
            logger.info("[SLEEP_DIGEST] no new log lines (rotated=%s)", res.get("rotated"))
    except Exception as e:
        logger.warning("[SLEEP_FAIL] %s: %s", type(e).__name__, e)


STARTUP_BACKOFF_CAP_S = 30.0


def _startup_delays(max_attempts: int, delay_s: float, cap_s: float = STARTUP_BACKOFF_CAP_S) -> list[float]:
    """STARTUP_BACKOFF (M5, 19.10): паузы МЕЖДУ попытками -- delay_s * 2**i,
    потолок cap_s. 6 попыток, 3 с -> 3, 6, 12, 24, 30 (~75 с ожидания):
    OllamaService (NSSM) после загрузки Windows поднимается не мгновенно,
    прежние 5 x 3 с (~12 с) не дожидались её и бот уходил в рестарт NSSM."""
    return [min(cap_s, delay_s * (2 ** i)) for i in range(max(0, max_attempts - 1))]


async def wait_for_model(governor: AgentGovernor, max_attempts: int = 6, delay_s: float = 3.0) -> None:
    """Ретраи поверх Registry.check_model_loaded (синхронный, single-shot).
    Оборачивается в asyncio.to_thread, чтобы не блокировать event loop на
    время urllib-запроса. Поднимает RuntimeError, если модель не готова
    после всех попыток — вызывающий код (post_init) решает, что делать
    дальше (обычно — не давать боту начать поллинг). Паузы -- нарастающие
    (_startup_delays)."""
    error_msg = "unknown error"
    delays = _startup_delays(max_attempts, delay_s)
    for attempt in range(1, max_attempts + 1):
        is_ok, error_msg = await asyncio.to_thread(
            governor.registry.check_model_loaded, timeout_s=2.0
        )
        if is_ok:
            logger.info("Ollama model check passed (attempt %d/%d).", attempt, max_attempts)
            return
        logger.warning(
            "Ollama not ready (attempt %d/%d): %s", attempt, max_attempts, error_msg
        )
        if attempt < max_attempts:
            await asyncio.sleep(delays[attempt - 1])

    raise RuntimeError(f"Ollama not ready after {max_attempts} attempts: {error_msg}")


def _caps_apply(app: Application) -> None:
    """CAPS_CATALOG (30.10, этап A): реестр подтверждений -> каталог функций -> governor.
    Реестр создаётся один раз (полный проход) и живёт в bot_data; дальше -- только
    refresh() (stat + дельта). В путь LLM-вызова диск не попадает: governor хранит
    готовую строку. Сбой -- WARNING, governor остаётся на чистом identity."""
    try:
        reg = app.bot_data.get("proof_registry")
        if reg is None:
            reg = proof_registry.ProofRegistry()
            app.bot_data["proof_registry"] = reg
        else:
            reg.refresh()
        app.bot_data["governor"].set_capabilities(capabilities.build_catalog(reg.latest()))
    except Exception as e:
        logger.warning("[CAPS] catalog not applied: %s: %s", type(e).__name__, e)


async def post_init(app: Application) -> None:
    """Запускает HTTP-клиент governor ПОСЛЕ того, как event loop поднят —
    httpx.AsyncClient привязан к loop в момент создания, поэтому это не
    может произойти в синхронном main() до app.run_polling()."""
    governor: AgentGovernor = app.bot_data["governor"]
    await wait_for_model(governor)
    await governor.start()
    logger.info("Governor lifecycle: started.")
    await asyncio.to_thread(_caps_apply, app)  # CAPS_CATALOG
    await asyncio.to_thread(event_log.init)    # EVENTS (этап C): хвост журнала событий
    logger.info("[HOST_ONLY] key=%s state=%s", host_only.HOST_KEY, host_only.state(config))   # без значения id
    if tv_bot_handler.sigma_module_missing_live():   # B33 H3.2: боевой Σ без модуля шлюза -- ERROR + служебный код
        from src.governor import report_sigma_module_missing
        report_sigma_module_missing()
    if config.COLLECTOR:
        logger.warning("[COLLECTOR] ON: память/связки/события -> временная копия %s; оценки и база знаний выключены",
                       config.COLLECTOR_DIR)
    try:   # SHELL_S1 (10.11): окно на ПК -> ТЕ ЖЕ обработчики Telegram (без второй ветки мимо судьи)
        app.bot_data["_shell"] = await shell_channel.start_from_config(app, config, {
            "text": handle_message, "tv": handle_tv, "status": handle_status, "touch": _touch_activity,
            "talk": handle_talk, "lock": handle_lock, "audio": _shell_audio})       # B18
    except Exception as e:
        logger.warning("[SHELL] not started: %s: %s", type(e).__name__, e)


async def post_shutdown(app: Application) -> None:
    governor: AgentGovernor = app.bot_data["governor"]
    _shell = app.bot_data.get("_shell")   # SHELL_S1
    if _shell is not None:
        await _shell.stop()
    await governor.shutdown()
    logger.info("Governor lifecycle: shutdown complete.")


# ---- B35 R1 (task_b35 sec 4, B33r R1): the bot never executes what was queued before this process started.
# Two layers: run_polling(drop_pending_updates=True) drops the Telegram queue at start; the date filter below (group -3,
# before _touch_activity in group -1 and every handler in group 0) stops any update whose date is before the start of
# this process, or that has no date. A button press is dated by its CARD message (a CallbackQuery has no date of its
# own): a press on a card sent before the start is dropped too (cards are sent again after a restart). Dropped updates
# get no answer at all (0 Telegram calls); the log line carries only the update kind (no text, no chat id).
_BOOT_UTC: dict = {"ts": None}
_STALE_MSG_KINDS = ("message", "edited_message", "channel_post", "edited_channel_post",
                    "business_message", "edited_business_message")


def mark_boot(now=None):
    """Start time of this process (UTC); updates dated before it are stale."""
    import datetime as _dt
    _BOOT_UTC["ts"] = (now or _dt.datetime.now(_dt.timezone.utc)).astimezone(_dt.timezone.utc)
    return _BOOT_UTC["ts"]


def _as_utc(t):
    import datetime as _dt
    if not isinstance(t, _dt.datetime):
        return None
    return t.replace(tzinfo=_dt.timezone.utc) if t.tzinfo is None else t.astimezone(_dt.timezone.utc)


def update_date(update) -> tuple:
    """-> (kind, Telegram date in UTC or None). Press = date of its card message; edit = edit date; any other update
    kind = its own date field if it has one, else None (no date -> dropped)."""
    cq = getattr(update, "callback_query", None)
    if cq is not None:
        m = getattr(cq, "message", None)
        return "callback_query", (_as_utc(getattr(m, "date", None)) if m is not None else None)
    for kind in _STALE_MSG_KINDS:
        m = getattr(update, kind, None)
        if m is not None:
            d = getattr(m, "edit_date", None) if kind.startswith("edited") else None
            return kind, _as_utc(d or getattr(m, "date", None))
    for kind in ("my_chat_member", "chat_member", "chat_join_request", "message_reaction", "message_reaction_count",
                 "chat_boost", "removed_chat_boost", "inline_query", "chosen_inline_result", "shipping_query",
                 "pre_checkout_query", "poll", "poll_answer"):
        o = getattr(update, kind, None)
        if o is not None:
            return kind, _as_utc(getattr(o, "date", None))
    return "other", None


# B45 TS-1b (audit 21856aa / B44b, Operator Q2=[1] 21.12): freshness is measured from the date of the update itself
# against the wall clock NOW, not from an event of this process (start / moment of handling). After the PC sleeps
# without a restart, the night queue is dated AFTER the start and used to pass the boot filter. Class invariant: an
# update is handled only if 0 - FUTURE_SKEW_S <= now_utc - its date <= MAX_UPDATE_AGE_S (a press: the date of its
# card, or a press proved live, see B45b below). tv_bot_handler checks the age again right before a command is sent, so
# a sleep inside the handling does not extend the life of a command. The date of a passing update is put into tv_bot_handler.MSG_TS so a confirmation ticket compares MESSAGE dates (question -> «да» <= CONFIRM_TTL_S).
MAX_UPDATE_AGE_S = tv_bot_handler.MAX_MSG_AGE_S     # one source of the thresholds (Operator Q2=[1]: 120 s / 30 s)
FUTURE_SKEW_S = tv_bot_handler.FUTURE_SKEW_S


def _now_utc_ts() -> float:
    """Wall clock (UTC epoch seconds); a module function so the liars can move the clock."""
    return time.time()


def update_fresh(d, now_ts=None) -> tuple:
    """-> (fresh, why): why in ("", "no_date", "too_old", "from_future"). d = update date in UTC (datetime)."""
    if d is None:
        return False, "no_date"
    now_ts = _now_utc_ts() if now_ts is None else now_ts
    age = now_ts - d.timestamp()
    if age > MAX_UPDATE_AGE_S:
        return False, "too_old"
    if age < -FUTURE_SKEW_S:
        return False, "from_future"
    return True, ""


# B45b (audit 6c08297, B45-1 / B45-2 / B45-6). Freshness must stop OLD will, not the fresh will of the owner, and a
# refusal is never silent for the owner:
#   press on an old card -- a CallbackQuery has no date of its own, so the age of the card says nothing about the press.
#       Telegram accepts answerCallbackQuery only for a recent press: the press is live only if that call succeeds NOW
#       (any error, incl. transport -> refused). The card keeps its own lifetime (KPP: one-time nonce, 60 min).
#   refused as too old / from the future -- one short answer in the owner's own private chat (rate-limited). A stranger,
#       a group, or an update from before the start of this process: no Telegram call at all, as before (R1, D-06).
#   an error inside the filter -> the update stops here (fail-closed), it never falls through to the handlers.
STALE_NOTICE_GAP_S = {"press": 5.0, "message": 60.0}
_STALE_NOTICE_AT: dict = {}


async def _press_is_live(q) -> bool:
    """-> True only if Telegram accepts the answer to this press now (a press queued during a sleep is refused)."""
    try:
        return await q.answer() is True
    except Exception as e:  # noqa: BLE001 -- not proved live = refused
        logger.warning("[B45b] press not proved live: %s", type(e).__name__)
        return False


def stale_text(what: str, why: str, d) -> str:
    age = _now_utc_ts() - d.timestamp() if d is not None else 0.0
    if why == "from_future":
        return f"Не выполнено: часы ПК отстают от Telegram на {int(-age)} с. Проверьте время на ПК и отправьте заново."
    if what == "press":
        return "Кнопка не сработала: нажатие устарело. Ничего не запущено и не отклонено. Нажмите ещё раз."
    return (f"Не выполнено: сообщение обработано только через {max(2, int(age // 60))} мин "
            "(бот был занят, ПК спал или часы ПК спешат). Отправьте заново.")


async def _stale_notice(update, context, what: str, why: str, d) -> None:
    """One answer to the owner in the owner's own private chat; never raises, never more often than the gap."""
    try:
        user_id = getattr(getattr(update, "effective_user", None), "id", None)
        if not _owner_chat_ok(update, user_id):
            return
        now, last = time.monotonic(), _STALE_NOTICE_AT.get(what)
        if last is not None and now - last < STALE_NOTICE_GAP_S[what]:
            return
        _STALE_NOTICE_AT[what] = now
        await context.bot.send_message(chat_id=user_id, text=stale_text(what, why, d))
    except Exception as e:  # noqa: BLE001 -- the refusal itself does not depend on the notice
        logger.warning("[B45b] stale notice not sent: %s", type(e).__name__)


async def drop_stale_updates(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """group -3: an update dated before the start of this process, without a date, older than MAX_UPDATE_AGE_S or
    more than FUTURE_SKEW_S in the future stops here (no handler runs). A press on an older card passes only if the
    press itself is proved live. Any error in the check stops the update too."""
    try:
        await _freshness_gate(update, context)
    except ApplicationHandlerStop:
        raise
    except Exception as e:
        logger.error("[B45b] freshness check failed, update stopped: %s", type(e).__name__)
        raise ApplicationHandlerStop from e


async def _freshness_gate(update, context) -> None:
    kind, d = update_date(update)
    boot = _BOOT_UTC["ts"]
    if boot is None or d is None or d < boot:
        logger.warning("[R1] stale update dropped kind=%s", kind)
        raise ApplicationHandlerStop
    fresh, why = update_fresh(d)
    ts, what = d.timestamp(), "press" if kind == "callback_query" else "message"
    if not fresh and what == "press" and why == "too_old":
        q = update.callback_query
        if _owner_chat_ok(update, getattr(getattr(q, "from_user", None), "id", None)) and await _press_is_live(q):
            fresh, ts = True, _now_utc_ts()              # the press is of now; the card is only its carrier
    if not fresh:
        logger.warning("[TS-1b] stale update dropped kind=%s why=%s", kind, why)
        await _stale_notice(update, context, what, why, d)
        raise ApplicationHandlerStop
    tv_bot_handler.MSG_TS.set(ts)


# --- B35-UNSUP (addendum1 sec 3; task_b35_FINAL sec 2 step 4): Telegram is NOT a media channel ---------------------
# Any message that is not plain text (photo, document, voice, video, sticker, location, contact, caption-bearing,
# service ...) stops in group -2: an explicit text refusal to the owner in his private chat, 0 getFile, silence for
# everyone else; the log carries only the kind (no chat id, no user id, no text).
# Operator Q1 = [1] (02.12 12:23 CET): Telegram VOICE and the DOCUMENTS the existing handlers accept (PDF / DOCX / XLSX
# intake + print, legacy DOC / XLS refusal text) are NOT stopped here: they reach their existing handlers unchanged
# (owner gate there). The pass filters below are the SAME objects the handlers are registered with in main().
DOC_INTAKE_FILTER = (filters.Document.PDF | filters.Document.FileExtension("docx")
                     | filters.Document.FileExtension("xlsx"))
DOC_LEGACY_FILTER = filters.Document.FileExtension("doc") | filters.Document.FileExtension("xls")
UNSUP_PASS_FILTER = filters.VOICE | DOC_INTAKE_FILTER | DOC_LEGACY_FILTER
UNSUP_FILTER = ((filters.UpdateType.MESSAGES | filters.UpdateType.CHANNEL_POSTS | filters.UpdateType.BUSINESS_MESSAGES)
                & ~filters.TEXT & ~UNSUP_PASS_FILTER)
_UNSUP_KINDS = ("photo", "document", "voice", "video", "video_note", "audio", "animation", "sticker", "location",
                "venue", "contact", "poll", "dice", "game", "story", "paid_media", "invoice")


def unsup_kind(message) -> str:
    for k in _UNSUP_KINDS:
        if getattr(message, k, None):
            return k
    return "caption" if getattr(message, "caption", None) else "other"


async def refuse_unsupported(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = getattr(update, "effective_message", None)
    user, chat = getattr(update, "effective_user", None), getattr(update, "effective_chat", None)
    owner = bool(user is not None and chat is not None and _owner_chat_ok(update, user.id))   # B35 fix: + chat.id
    logger.warning("[UNSUP] refused kind=%s owner=%d", unsup_kind(msg) if msg is not None else "none", int(owner))
    if owner and msg is not None:
        text = sandbox_talk.T_UNSUP
        if _talk.active(user.id):
            text = f"{sandbox_talk.MARKER}\n{text}"          # addendum3 sec 1 p.6: TOLK -> same refusal, 0 corpus lines
        try:
            await msg.reply_text(text)
        except Exception as e:  # noqa: BLE001 -- the refusal never opens another path
            logger.warning("[UNSUP] refusal not sent err=%s", type(e).__name__)
    raise ApplicationHandlerStop


# ------------------------------------------------------------------ B35 part 8: "Отчёт за сутки" + Garmin evening
_ALIVE: dict = {"prev": None, "tick": None}
_REPORT_GATE = daily_report.PressGate()
_REPORT_WORDS = ("отчёт за сутки", "отчет за сутки")


def _heartbeat_mtime() -> Optional[float]:
    try:
        return (config.BASE_DIR / "bot.heartbeat").stat().st_mtime
    except OSError:
        return None


async def _send_owner_ok(bot, text) -> bool:
    """Timer / report delivery: ONLY to the owner chat (OKO_HOST_USER_ID), never _broadcast_to_admins; True only
    when Telegram returned the message (O-H2). Empty owner = OFF (warning without id)."""
    owner = host_only.host_id(config)
    if owner is None:
        logger.warning("[REPORT] owner chat not set: report OFF")
        return False
    try:
        m = await bot.send_message(chat_id=owner, text=str(text))
        return m is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("[REPORT] send failed: %s", type(e).__name__)
        return False


def _report_build(trigger: str):
    def build(labels):
        return daily_report.build_daily_report(trigger=trigger, labels=tuple(labels))
    return build


def _report_text_kind(text: str) -> str:
    """'exact' (the button), 'tail' (button text + anything), '' (not ours)."""
    t = (text or "").strip()
    if t == daily_report.BTN_REPORT or t.casefold() in _REPORT_WORDS:
        return "exact"
    bare = t.replace(daily_report.BTN_REPORT, "отчёт за сутки", 1).lstrip("📋 ").casefold()
    return "tail" if any(bare.startswith(w) for w in _REPORT_WORDS) else ""


async def _report_press(update: Update, context: ContextTypes.DEFAULT_TYPE, msg, user) -> None:
    chat = getattr(msg, "chat", None)
    owner = host_only.host_id(config)
    built = {}

    def build(labels):
        r = daily_report.build_daily_report(trigger="кнопка", labels=tuple(labels))
        built["r"] = r
        return r

    async def send(text):
        return await _send_owner_ok(context.bot, text)
    how = await _REPORT_GATE.handle(user_id=getattr(user, "id", None), chat_id=getattr(chat, "id", None),
                                    chat_type=getattr(chat, "type", None), owner=owner,
                                    msg_date=getattr(msg, "date", None), build=build, send=send)
    logger.info("[REPORT] press result=%s", how)
    if "r" in built:
        await asyncio.to_thread(daily_report.journal, "кнопка", built["r"], initiated_by="operator",
                                tg_time=getattr(msg, "date", None))


async def report_text_gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """R1: exact button text intercepted BEFORE command_router / LLM / memory (group -1); a tail is refused."""
    msg = update.message
    if msg is None or not msg.text:
        return
    kind = _report_text_kind(msg.text)
    if not kind:
        return
    await _touch_activity(update, context)     # B35 fix2 D-02 (M7): the owner's press IS activity (own gate inside)
    if kind == "tail":
        chat = msg.chat
        if daily_report.PressGate.owner_ok(getattr(msg.from_user, "id", None), getattr(chat, "id", None),
                                          getattr(chat, "type", None), host_only.host_id(config)):
            await msg.reply_text(daily_report.T_TAIL_REFUSED)
        logger.info("[REPORT] tail refused")
        raise ApplicationHandlerStop
    await _report_press(update, context, msg, msg.from_user)
    raise ApplicationHandlerStop


async def report_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """R1 inline variant: fixed callback_data; any tail / other data under the prefix -> refused, nothing runs."""
    q = update.callback_query
    if q is None:
        return
    chat = getattr(q.message, "chat", None)
    if not daily_report.PressGate.owner_ok(getattr(q.from_user, "id", None), getattr(chat, "id", None),
                                          getattr(chat, "type", None), host_only.host_id(config)):
        logger.info("[REPORT] press result=refused")         # B35 fix2 D-06: a foreign press -> 0 Telegram API calls
        raise ApplicationHandlerStop
    await _touch_activity(update, context)                    # B35 fix2 D-02 (M7): the owner's press IS activity
    try:
        await q.answer()
    except Exception:  # noqa: BLE001
        pass
    if q.data != daily_report.CB_REPORT:
        logger.info("[REPORT] callback refused")
        raise ApplicationHandlerStop
    await _report_press(update, context, q.message, q.from_user)
    raise ApplicationHandlerStop


class _ReportTextFilter(filters.MessageFilter):
    """B35 fix2 D-02: matches ONLY the report button text (exact or with a tail). Any other text does not match, so
    group -1 goes on to the next handler (_touch_activity) -- PTB runs only the first matching handler of a group."""

    def filter(self, message) -> bool:
        return bool(_report_text_kind(getattr(message, "text", None) or ""))


REPORT_TEXT_FILTER = filters.TEXT & ~filters.COMMAND & _ReportTextFilter(name="report_text")


def install_daily_report(app) -> None:
    app.add_handler(MessageHandler(REPORT_TEXT_FILTER, report_text_gate), group=-1)
    app.add_handler(CallbackQueryHandler(report_callback, pattern=r"^dr:"), group=-1)


def garmin_zone():
    """B35 fix2 D-09: ONE zone rule for BOTH Garmin summaries (08:00 morning run_daily, 21:00 evening disk marker) =
    the Operator zone of receipts: OKO_TZ -> home / road topology (OKO_TZ_HOME / OKO_TZ_ROAD) -> labelled UTC; never
    the PC zone, never a default city (Operator Q2, RUN_SPEC_zones). The morning reads it once at bot start, the
    evening at every check."""
    return receipts.operator_zone()


async def daily_check_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """R5 + addendum3 sec 2: ONE code path for both 21:00 jobs; each has its own disk marker."""
    now = time.time()
    prev_tick = _ALIVE.get("tick")
    since = prev_tick if prev_tick is not None and now - prev_tick > 2 * daily_report.CHECK_INTERVAL_S else None
    if prev_tick is None:
        since = _ALIVE.get("prev")
    _ALIVE["tick"] = now

    async def send(text):
        return await _send_owner_ok(context.bot, text)
    path = daily_report.state_path(config.BASE_DIR)
    built = {}

    def build_report(labels):
        r = daily_report.build_daily_report(trigger="таймер", labels=tuple(labels))
        built["r"] = (r, bool(labels))
        return r.text

    res = await daily_report.run_due("daily_report", daily_report.Marker("daily_report", path), build_report, send,
                                     now=now, since=since)
    if "r" in built and res in ("sent", "late"):
        await asyncio.to_thread(daily_report.journal, "опоздала" if res == "late" else "таймер", built["r"][0],
                                initiated_by="timer")
    if garmin_report.enabled():
        g = {}

        def build_garmin(labels):
            try:
                text = garmin_report.run("evening")
            except Exception as e:  # noqa: BLE001 -- the summary failure must not stop the job queue
                logger.error("[GARMIN] сводка evening: %s", type(e).__name__)
                text = f"⚠️ Garmin: сводка не собрана ({type(e).__name__})."
            g["text"] = text
            return "\n".join(list(labels) + [text])
        r = await daily_report.run_due("garmin_evening", daily_report.Marker("garmin_evening", path), build_garmin,
                                       send, now=now, since=since, zone=garmin_zone())
        if r in ("sent", "late"):
            _event("garmin", g.get("text", ""))                  # EVENTS (этап C), as the old garmin_job


async def gpu_sample_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """R6: nvidia-smi every 5 min in a thread (3 s timeout with kill); numbers only into ops.db."""
    sample = await asyncio.to_thread(daily_report.gpu_query)
    await asyncio.to_thread(daily_report.record_gpu, config.OPS_DB_PATH, sample)


def install_beacon(app) -> None:
    """B35 part 7: active-jobs file for the tray (reset to 0 at start) + push to the owner chat only (coalesced 60 s).
    Heartbeat lost / restored is NOT raised here: the outside watcher (OkoWatcher, src/run_system.py) does it."""
    import consent as _cs

    async def send_owner(text) -> bool:
        owner = host_only.host_id(config)
        if owner is None:
            return False
        try:
            await app.bot.send_message(chat_id=owner, text=str(text))
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[BEACON] push send failed: %s", type(e).__name__)
            return False
    app.bot_data["beacon_jobs"] = beacon.Jobs(beacon.jobs_path(config.BASE_DIR))
    app.bot_data["beacon_push"] = beacon.BotPusher(send_owner, journal=receipts.journal_for(_cs.default_db()))


def install_unsup_guard(app) -> None:
    """Called by main() right after install_stale_filter: group -2, before every other handler."""
    app.add_handler(MessageHandler(UNSUP_FILTER, refuse_unsupported), group=-2)


def install_stale_filter(app) -> None:
    """Called by main() right after the Application is built, before every other handler."""
    mark_boot()
    app.add_handler(TypeHandler(Update, drop_stale_updates), group=-3)


def main():
    """Точка входа и инициализации рантайма."""
    # setup_logging() вызывается РОВНО ОДИН РАЗ за жизнь процесса, здесь —
    # до любой другой инициализации. logging.basicConfig() молча игнорирует
    # повторные вызовы с другим форматом (подтверждено тестом при
    # разработке logger.py) — это не было реальным конфликтом между нашими
    # точками входа (каждая в своём процессе), но архитектурно хрупкое
    # свойство, которое logger.py устраняет явным предупреждением на
    # повторный вызов вместо молчаливого no-op.
    oko_logger.setup_logging()
    logger.info("[BOOT] pid=%d sha=%s", os.getpid(), daily_report.code_sha7() or "nodata")   # B35 part 8: restarts 24h

    # PID-файл — единственный способ process_watchdog.py узнать, какой
    # процесс мониторить (см. историю решений: watchdog читает PID из
    # файла, не получает его как аргумент запуска, чтобы не требовать
    # координации аргументов между systemd unit'ом бота и unit'ом watchdog).
    # Записывается ДО любой другой инициализации — если что-то ниже упадёт,
    # PID-файл всё равно отражает, что процесс пытался стартовать.
    pid_file = config.BASE_DIR / "bot.pid"
    pid_file.write_text(str(os.getpid()), encoding="utf-8")


    if not config.ADMIN_USER_IDS:
        # ADMIN_ALLOWLIST_CHAT: без списка бот молчит для всех -- явно, не тихо.
        logger.warning(
            "ADMIN_USER_IDS is empty: bot will ignore ALL chat messages "
            "(fail-closed). Set ADMIN_USER_IDS in .env / service environment."
        )
    logger.info("Старт инициализации защищённого ядра контура...")
    _registry = Registry()

    # AgentGovernor() без аргументов: Registry создаётся внутри него самого
    # (singleton — тот же экземпляр, что и _registry выше). Параметр
    # конструктора (http_client) предназначен ТОЛЬКО для unit-тестов с
    # моком, не для передачи Registry — Registry туда передавать НЕЛЬЗЯ,
    # это вызовет AttributeError при первом обращении к self._http.post()
    # внутри _route_to_llm (Registry не имеет метода .post()).
    governor_kernel = AgentGovernor()

    # Отдельный ComplianceMonitor для входного трафика — НЕ governor.monitor,
    # тот отслеживает качество ответов модели, это — качество фильтрации
    # запросов диспетчером. window_size совпадает с дефолтом governor.monitor
    # (100) для единообразия; если входной/выходной трафик должны иметь
    # разные горизонты наблюдения — это отдельный параметр, не делал такого
    # разделения без явного запроса.
    input_monitor = ComplianceMonitor(window_size=100)

    # StagingManager создаётся здесь, не внутри initialize_guardrail —
    # это другая ответственность (HITL для входящих RAG-документов, не
    # privacy/compliance фильтрация). input_dir совпадает с тем, что
    # наблюдает run_system.py (config.BASE_DIR / "knowledge") — оба
    # процесса должны смотреть на одну и ту же директорию, иначе watcher
    # найдёт файл, которого StagingManager не ожидает.
    #
    # ИЗМЕНЕНО (см. историю решений — миграция pending_tasks в SQL):
    # раньше StagingManager принимал Registry и хранил pending_tasks как
    # JSON-словарь в registry_state.json — read-merge-write без файлового
    # лока давал воспроизведённый lost update между этим процессом и
    # run_system.py. StagingRepository делает то же через SQLite-транзакции
    # (db.get_connection(), тот же WAL-модуль, что использует остальной
    # проект) — lost update для pending_tasks теперь структурно невозможен.
    # setup_database() идемпотентна (CREATE TABLE IF NOT EXISTS) — безопасно
    # вызывать при каждом старте процесса, даже если run_system.py уже
    # создал таблицу первым.
    staging_repo = StagingRepository()
    staging_repo.setup_database()
    staging_manager = StagingManager(
        staging_repo,
        staging_dir=config.STAGING_DIR,
        input_dir=config.BASE_DIR / "knowledge",
    )

    app = (
        ApplicationBuilder()
        .token(config.TELEGRAM_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    install_stale_filter(app)   # B35 R1 (task_b35 sec 4): stale / undated updates stop in group -3, before all handlers
    install_unsup_guard(app)    # B35-UNSUP: media / unsupported messages stop in group -2 (refusal, 0 getFile)
    # B35 KPP: text gate (word / console) group -2, press handler before all callbacks; fix3 D-18: the owner's
    # console command / word stopped in group -2 is marked as activity (M7) through the same _touch_activity
    kpp_bot.install(app, config, activity=_touch_activity)
    install_beacon(app)            # B35-LED: jobs counter (tray of the window) + "started" push; UX only
    install_daily_report(app)      # B35 part 8: report button intercept (group -1), owner only, before the router

    app.bot_data["governor"] = governor_kernel
    app.bot_data["dispatcher"] = DataHygieneFilter()
    logger.info("Memory snapshot: %s", _get_memory().snapshot())
    app.bot_data["input_monitor"] = input_monitor
    app.bot_data["staging_manager"] = staging_manager

    app.add_handler(TypeHandler(Update, _touch_activity), group=-1)
    app.add_handler(CommandHandler("status", handle_status))
    app.add_handler(CommandHandler("memory", handle_memory))
    app.add_error_handler(on_error)
    app.add_handler(CommandHandler("talk", handle_talk))                 # B18: режим ТОЛК
    app.add_handler(CommandHandler("lock", handle_lock))                 # B18: режим БОЕВОЙ
    app.add_handler(CommandHandler("discuss", handle_discuss))
    app.add_handler(CommandHandler("enddiscuss", handle_enddiscuss))
    app.add_handler(CommandHandler("forget", handle_forget))
    app.add_handler(CommandHandler("newepoch", handle_newepoch))
    app.add_handler(CommandHandler("tv", handle_tv))
    app.add_handler(CommandHandler("consent", handle_consent))           # B34 attempt 3: Q1 live consent, Q7 key fp
    app.add_handler(CommandHandler("garmin", handle_garmin))
    app.add_handler(CommandHandler("force_brain", handle_force_brain))   # GAME_MODE v2
    app.add_handler(CommandHandler("cam", handle_cam))                   # CAMERA_WATCHER (03.11)
    app.add_handler(CommandHandler("amb", handle_amb))                   # AMB_MUSIC (04.11)
    if camera_watcher.enabled():   # CAM_VERIFY (03.11): «выключи телевизор» -> Standby -> кадр -> погас ли экран
        tv_bot_handler.VERIFY["standby"] = lambda: camera_watcher.verify_screen("off")
        tv_bot_handler.VERIFY["power_on"] = lambda: camera_watcher.verify_screen("on", waits=(4.0, 4.0, 4.0), retry=_wol_again)   # WoL: экран -- через ~5 с; тёмный -- пакет ещё раз
        tv_bot_handler.PRE["power_on"] = _cam_before_power_on   # SAFE-06 (04.11): кадр до WoL
    app.add_handler(CallbackQueryHandler(handle_staging_callback))
    # 28.10: Word/Excel идут тем же путём, что PDF (knowledge/ -> watcher -> staging -> office_text).
    app.add_handler(MessageHandler(DOC_INTAKE_FILTER, handle_pdf_upload))      # B35 Q1: same filter object as UNSUP pass
    app.add_handler(MessageHandler(DOC_LEGACY_FILTER, handle_legacy_office))   # B35 Q1: same filter object as UNSUP pass
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_message))

    # JobQueue — pull-модель опроса метрик, не push из Governor (см. docstring
    # alert_checker_job). first=ALERT_CHECK_INTERVAL_S — не запускаем проверку
    # сразу при старте, когда sample_size заведомо 0 и любая проверка была бы
    # бессмысленной.
    app.job_queue.run_repeating(
        alert_checker_job,
        interval=config.ALERT_CHECK_INTERVAL_S,
        first=config.ALERT_CHECK_INTERVAL_S,
    )

    # staging_monitor_job — отдельный, более частый интервал (UX, не
    # здоровье системы, см. config.STAGING_CHECK_INTERVAL_S). first=5.0,
    # не сам интервал — staging-уведомления хотим увидеть быстро даже на
    # первом цикле после старта, в отличие от alert_checker_job, где нет
    # смысла проверять сразу (sample_size гарантированно 0).
    app.job_queue.run_repeating(
        staging_monitor_job,
        interval=config.STAGING_CHECK_INTERVAL_S,
        first=5.0,
    )

    # Heartbeat для process_watchdog.py — без этого watchdog не может
    # отличить "процесс жив и работает" от "процесс завис в дедлоке"
    # (см. историю решений). 30с — компромисс между частотой записи (это
    # дисковая операция на каждый тик) и достаточной детальностью для
    # WATCHDOG_HEARTBEAT_TIMEOUT_SEC=120с по умолчанию (4 пропущенных
    # heartbeat'а подряд — однозначный признак зависания, не просто
    # случайной задержки одного тика).
    _ALIVE["prev"] = _heartbeat_mtime()    # B35 part 8: last sign of life of the previous process (before the touch)
    app.job_queue.run_repeating(heartbeat_job, interval=30.0, first=0.0)
    # B35 part 8 (addendum2 R5, addendum3 sec 2): 21:00 jobs checked at start and every 5 min against the disk marker
    app.job_queue.run_repeating(daily_check_job, interval=daily_report.CHECK_INTERVAL_S, first=5.0, name="daily_check")
    app.job_queue.run_repeating(gpu_sample_job, interval=daily_report.CHECK_INTERVAL_S, first=30.0, name="gpu_sample")
    app.job_queue.run_repeating(talk_expiry_job, interval=60.0, first=60.0, name="talk_expiry")   # B18
    app.job_queue.run_repeating(memory_ttl_job, interval=6 * 3600, first=60.0)
    # M7 сон: тик раз в SLEEP_CHECK_INTERVAL_S; решение — в sleep_cycle_job.
    app.job_queue.run_repeating(
        sleep_cycle_job,
        interval=config.SLEEP_CHECK_INTERVAL_S,
        first=config.SLEEP_CHECK_INTERVAL_S,
    )

    # GARMIN (29.10): сводки 08:00 и 21:00 по местному времени; включается наличием токенов Garmin.
    if garmin_report.enabled():
        # B35 part 8 (addendum3 sec 2): the 21:00 evening summary goes through the shared misfire helper
        # (daily_check_job, disk marker), not run_daily (APScheduler misfire_grace_time 1 s skipped it after sleep).
        import datetime as _dt
        _gz = garmin_zone()          # B35 fix2 D-09: the same zone rule as the evening (not garmin_report.tz())
        app.job_queue.run_daily(garmin_job, time=_dt.time(8, 0, tzinfo=_gz.tz), data="morning", name="garmin_morning")
        logger.info("[GARMIN] сводки включены: 08:00 (run_daily) и 21:00 (отметка на диске) (%s, %s)", _gz.tz,
                    _gz.source)
    else:
        logger.info("[GARMIN] токенов нет — сводки выключены (garmin_sync.py login)")

    # STT (28.10): прогрев модели распознавания речи через 20 с после старта.
    app.job_queue.run_once(_stt_warmup, when=20.0)

    # Техника дома (28.10): включается OKO_SMARTTHINGS_TOKEN; интервал не меньше 30 с (лимит облака SmartThings).
    if device_watch.enabled():
        app.job_queue.run_repeating(
            device_watch_job,
            interval=device_watch.poll_interval_s(),
            first=30.0,
        )
        logger.info("[DEVICES] наблюдение за техникой включено, интервал %.0f с", device_watch.poll_interval_s())
    else:
        logger.info("[DEVICES] OKO_SMARTTHINGS_TOKEN не задан — наблюдение за техникой выключено")

    # Смена сети (29.10): отпечаток шлюза раз в минуту; при подтверждённой смене — проверка контура и одна сводка.
    app.job_queue.run_repeating(net_context_job, interval=net_context.POLL_S, first=45.0, name="net_context")
    logger.info("[NET] наблюдение за сменой сети включено, интервал %.0f с", net_context.POLL_S)

    logger.info("Все системы верифицированы. Контур исполнения запущен.")
    app.run_polling(drop_pending_updates=True)   # B35 R1 (task_b35 sec 4, B33r R1): the queue before the start is not executed


if __name__ == "__main__":
    main()

