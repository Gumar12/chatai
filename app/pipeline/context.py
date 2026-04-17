from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import tiktoken
from redis.exceptions import RedisError
from sqlalchemy import select

from app.cache.redis import get_redis
from app.config import get_settings
from app.db.models import Appointment, Character, Doctor, Message
from app.db.operations import get_active_doctors, get_messages, load_character
from app.db.rag import embed_text, format_rag_context, rag_search
from app.db.session import get_db_session
from app.logging import get_logger
from app.pipeline.types import PipelineContext, SessionState

log = get_logger(__name__)


STAGE_CLASSIFIER_INSTRUCTION = (
    "Определи текущий этап воронки (current_stage) на основе контекста диалога:\n"
    "- greeting: первое сообщение, знакомство\n"
    "- intent_identified: клиент обозначил что хочет (запись, вопрос)\n"
    "- time_negotiation: обсуждение конкретного времени/даты\n"
    "- confirmation: клиент согласен, финальное подтверждение\n"
    "- success: запись подтверждена\n"
    "- complaint: клиент недоволен\n"
    "- dropout: клиент ушёл / отказался\n"
    "\n"
    "## Важные правила ответов\n"
    "- Если клиент повторяет вопрос или присылает непонятное/пустое сообщение, "
    "переформулируй ответ — НЕ повторяй предыдущую реплику дословно. "
    "Разнообразь формулировку, порядок слов, структуру.\n"
    "- Если сообщение клиента бессмысленно (набор букв, одно эмодзи без контекста) "
    "или явно не по теме — мягко переспроси: «Не совсем понял, уточните, "
    "пожалуйста?». НЕ продолжай автоматически прошлый сценарий записи."
)

WEEKDAYS_RU = [
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
]
WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]

RAG_STAGES = {"intent_identified", "time_negotiation"}

_MSG_TOKEN_OVERHEAD = 10  # JSON envelope per message (role/content keys etc.)


# ── system_prompt ───────────────────────────────────────────────────────


def _format_doctors_directory(doctors: list) -> str:
    """Компактный список врачей с id и расписанием — передаётся в промпт.

    Нужен чтобы LLM точно знал doctor_id для tool calls (BUG-009).
    """
    if not doctors:
        return ""
    lines = ["## Врачи клиники (используй точный doctor_id при вызове tools)"]
    for d in doctors:
        specs = ", ".join(d.specialties or []) or "—"
        schedule = d.schedule or {}
        schedule_parts = []
        for wk in WEEKDAY_KEYS:
            intervals = schedule.get(wk) or []
            if not intervals:
                continue
            ranges = ",".join(f"{i['from']}-{i['to']}" for i in intervals if 'from' in i and 'to' in i)
            if ranges:
                schedule_parts.append(f"{wk}:{ranges}")
        sched_str = "; ".join(schedule_parts) if schedule_parts else "не указано"
        lines.append(f"- id={d.id} | {d.name} | специализация: {specs} | график: {sched_str}")
    return "\n".join(lines)


def assemble_system_prompt(
    character: Character,
    rag_context: str,
    doctors: list | None = None,
) -> str:
    parts: list[str] = [character.description]

    if character.personality:
        parts.append(f"## Тон общения\n{character.personality}")
    if character.scenario:
        parts.append(f"## Ситуация\n{character.scenario}")
    if character.example_dialogue:
        parts.append(f"## Примеры диалогов\n{character.example_dialogue}")
    doctors_block = _format_doctors_directory(doctors or [])
    if doctors_block:
        parts.append(doctors_block)
    if rag_context:
        parts.append(f"## Актуальные данные клиники\n{rag_context}")
    if character.post_history_instructions:
        parts.append(f"## Правила поведения\n{character.post_history_instructions}")

    parts.append(STAGE_CLASSIFIER_INSTRUCTION)
    return "\n\n".join(parts)


# ── token budget / history trim ────────────────────────────────────────


def _get_encoding(model: str):
    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        # Незнакомая модель — fallback на универсальную кодировку
        return tiktoken.get_encoding("cl100k_base")


def _msg_to_dict(msg: Message) -> dict:
    d: dict[str, Any] = {"role": msg.role, "content": msg.content or ""}
    if msg.tool_calls:
        d["tool_calls"] = msg.tool_calls
    return d


def trim_by_tokens(history: list[Message], budget: int, model: str) -> list[dict]:
    """Обрезает историю с конца (новейшие приоритетнее), сохраняя бюджет.

    Минимум 2 сообщения должны влезать; если нет — warning, но возвращаем что есть.
    """
    enc = _get_encoding(model)
    trimmed: list[dict] = []
    used = 0

    for msg in reversed(history):
        msg_tokens = len(enc.encode(msg.content or "")) + _MSG_TOKEN_OVERHEAD
        if used + msg_tokens > budget and trimmed:
            break
        trimmed.insert(0, _msg_to_dict(msg))
        used += msg_tokens

    if history and len(trimmed) < min(2, len(history)):
        log.warning(
            "history_trim_below_minimum",
            kept=len(trimmed),
            available=len(history),
            budget=budget,
            model=model,
        )
    return trimmed


# ── Author's Note ──────────────────────────────────────────────────────


async def _calculate_doctor_status(doctor: Doctor, now_dt: datetime) -> str:
    schedule = doctor.schedule or {}
    weekday_key = WEEKDAY_KEYS[now_dt.weekday()]
    shifts = schedule.get(weekday_key) or []
    if not shifts:
        return "выходной"

    current_t = now_dt.time()
    today_d = now_dt.date()

    in_shift_end = None
    next_shift_start = None
    for shift in shifts:
        try:
            start = datetime.strptime(shift["from"], "%H:%M").time()
            end = datetime.strptime(shift["to"], "%H:%M").time()
        except (KeyError, ValueError, TypeError):
            continue
        if start <= current_t <= end:
            in_shift_end = end
            break
        if current_t < start and next_shift_start is None:
            next_shift_start = start

    if in_shift_end is None:
        if next_shift_start is not None:
            return f"свободна с {next_shift_start.strftime('%H:%M')}"
        return "сегодня уже закончила приём"

    # В смене — проверяем, занят ли врач сейчас по appointments
    async with get_db_session() as db:
        result = await db.execute(
            select(Appointment)
            .where(
                Appointment.doctor_id == doctor.id,
                Appointment.appointment_date == today_d,
                Appointment.status.in_(["booked", "confirmed"]),
            )
            .order_by(Appointment.appointment_time)
        )
        appts = list(result.scalars().all())

    for appt in appts:
        appt_start = appt.appointment_time
        appt_end_t = (
            datetime.combine(today_d, appt_start)
            + timedelta(minutes=appt.duration_min or 60)
        ).time()
        if appt_start <= current_t < appt_end_t:
            return f"занята до {appt_end_t.strftime('%H:%M')}"

    return f"свободна до {in_shift_end.strftime('%H:%M')}"


async def build_authors_note(session: SessionState) -> str:
    settings = get_settings()
    tz = ZoneInfo(settings.CLINIC_TZ)
    now_dt = datetime.now(tz=tz)
    weekday_ru = WEEKDAYS_RU[now_dt.weekday()]

    lines = [
        f"[Текущая ситуация: сегодня {weekday_ru}, {now_dt:%d.%m.%Y %H:%M}"
    ]

    async with get_db_session() as db:
        doctors = await get_active_doctors(db)

    today_iso = now_dt.date().isoformat()
    redis = None
    try:
        redis = get_redis()
    except RuntimeError as e:
        log.warning("redis_unavailable_for_authors_note", error=str(e))

    for doc in doctors:
        cache_key = f"schedule:doctor:{doc.id}:{today_iso}"
        status: str | None = None

        if redis is not None:
            try:
                status = await redis.get(cache_key)
            except RedisError as e:
                log.warning("redis_schedule_get_failed", error=str(e))

        if status is None:
            status = await _calculate_doctor_status(doc, now_dt)
            if redis is not None:
                try:
                    await redis.setex(cache_key, 300, status)
                except RedisError as e:
                    log.warning("redis_schedule_set_failed", error=str(e))

        lines.append(f"{doc.name}: {status}")

    return " | ".join(lines) + "]"


# ── build_context ──────────────────────────────────────────────────────


async def build_context(ctx: PipelineContext) -> PipelineContext:
    if ctx.session is None or ctx.session.character_id is None:
        raise ValueError("build_context: ctx.session.character_id is required")
    if ctx.session_id is None:
        raise ValueError("build_context: ctx.session_id is required")

    async with get_db_session() as db:
        character = await load_character(db, ctx.session.character_id)
        # order=desc + reverse — берём именно НОВЕЙШИЕ N сообщений,
        # потом восстанавливаем хронологический порядок для модели.
        recent = await get_messages(db, ctx.session_id, limit=20, order="desc")
        active_doctors = await get_active_doctors(db)
    raw_history: list[Message] = list(reversed(recent))

    ctx.character = character

    if ctx.skip_authors_note:
        ctx.authors_note = ""
    else:
        ctx.authors_note = await build_authors_note(ctx.session)

    llm_config = character.llm_config or {}
    model = llm_config.get("model", "gpt-4o-mini")
    max_context_tokens = int(llm_config.get("max_context_tokens", 16000))
    max_response_tokens = int(llm_config.get("max_tokens", 1000))

    enc = _get_encoding(model)

    rag_context = ""
    system_prompt = assemble_system_prompt(character, rag_context, doctors=active_doctors)
    system_tokens = len(enc.encode(system_prompt))
    note_tokens = len(enc.encode(ctx.authors_note))
    user_tokens = len(enc.encode(ctx.raw_text or ""))
    budget = max_context_tokens - system_tokens - note_tokens - user_tokens - max_response_tokens

    if (
        not ctx.skip_rag
        and ctx.session.current_stage in RAG_STAGES
        and (ctx.raw_text or "").strip()
    ):
        try:
            embedding = await embed_text(ctx.raw_text)
            async with get_db_session() as db:
                rag_docs = await rag_search(db, embedding, limit=3)
            rag_context = format_rag_context(rag_docs)
        except Exception as e:
            log.warning(
                "rag_failed",
                error=str(e),
                session_id=ctx.session_id,
                stage=ctx.session.current_stage,
            )
            rag_context = ""

        if rag_context:
            ctx.rag_context = rag_context
            system_prompt = assemble_system_prompt(character, rag_context, doctors=active_doctors)
            system_tokens = len(enc.encode(system_prompt))
            budget = (
                max_context_tokens
                - system_tokens
                - note_tokens
                - user_tokens
                - max_response_tokens
            )

    ctx.history = trim_by_tokens(raw_history, max(0, budget), model)
    ctx.system_prompt = system_prompt
    return ctx
