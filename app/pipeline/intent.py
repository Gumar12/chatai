from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from app.config import get_settings
from app.db.operations import insert_funnel_event
from app.db.session import get_db_session
from app.logging import get_logger
from app.notifications import alert_admin, record_admin_alert
from app.pipeline.types import IntentResult

if TYPE_CHECKING:
    from app.pipeline.types import PipelineContext

log = get_logger(__name__)

# Загружаются в FastAPI lifespan через load_keywords().
URGENT_KEYWORDS: set[str] = set()
HOT_KEYWORDS: set[str] = set()

# Метки LLM-классификатора (stage 2.1).
LLM_INTENT_LABELS = {
    "greeting",
    "price_question",
    "booking",
    "hot_lead",
    "urgent",
    "complaint",
    "other",
}

INTENT_SYSTEM_PROMPT = (
    "Определи намерение клиента в одну из меток:\n"
    "- greeting — приветствие, small-talk\n"
    "- price_question — вопрос о цене / стоимости\n"
    "- booking — хочет записаться / обсуждает время\n"
    "- hot_lead — готов платить прямо сейчас, торопит\n"
    "- urgent — экстренная ситуация (ребёнок не говорит, срочная помощь)\n"
    "- complaint — жалоба, негатив, конфликт\n"
    "- other — всё остальное\n"
    "Ответ одним словом из списка."
)


def _read_keywords(path: Path) -> set[str]:
    if not path.exists():
        log.warning("keywords_file_missing", path=str(path))
        return set()
    result: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        token = line.strip().lower()
        if token:
            result.add(token)
    return result


def load_keywords(urgent_path: Path, hot_path: Path) -> None:
    global URGENT_KEYWORDS, HOT_KEYWORDS
    URGENT_KEYWORDS = _read_keywords(urgent_path)
    HOT_KEYWORDS = _read_keywords(hot_path)
    log.info(
        "keywords_loaded",
        urgent_count=len(URGENT_KEYWORDS),
        hot_count=len(HOT_KEYWORDS),
    )


def _keyword_match(text: str) -> Optional[IntentResult]:
    lower = (text or "").lower()
    for kw in URGENT_KEYWORDS:
        if kw in lower:
            return IntentResult(
                intent="urgent",
                confidence=1.0,
                reason=f"keyword:{kw}",
                source="keyword",
            )
    for kw in HOT_KEYWORDS:
        if kw in lower:
            return IntentResult(
                intent="hot_lead",
                confidence=1.0,
                reason=f"keyword:{kw}",
                source="keyword",
            )
    return None


def _parse_llm_label(raw: str) -> str:
    token = (raw or "").strip().lower().strip(".,!?\"'` \n\t")
    # берём первое слово на случай, если модель добавила пояснение
    token = token.split()[0] if token else ""
    if token in LLM_INTENT_LABELS:
        return token
    return "other"


def _label_to_intent(label: str) -> str:
    if label == "urgent":
        return "urgent"
    if label == "hot_lead":
        return "hot_lead"
    return "normal"


async def classify_with_llm(text: str) -> tuple[str, float]:
    """Лёгкий LLM-классификатор (nano-модель). На ошибках — fallback 'other'."""
    settings = get_settings()
    try:
        from openai import APIError, APITimeoutError, AsyncOpenAI, RateLimitError
    except ImportError:
        log.warning("intent_classifier_openai_unavailable")
        return "other", 0.0

    client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY, timeout=10.0)
    started = time.perf_counter()
    try:
        kwargs: dict = dict(
            model=settings.INTENT_CLASSIFIER_MODEL,
            messages=[
                {"role": "system", "content": INTENT_SYSTEM_PROMPT},
                {"role": "user", "content": (text or "")[:1000]},
            ],
            max_completion_tokens=10,
        )
        # nano-модели не принимают temperature != 1
        if "nano" not in settings.INTENT_CLASSIFIER_MODEL:
            kwargs["temperature"] = 0.0
        resp = await client.chat.completions.create(**kwargs)
    except (APITimeoutError, RateLimitError) as e:
        log.warning("intent_classifier_retryable", error=str(e))
        return "other", 0.0
    except APIError as e:
        log.warning("intent_classifier_api_error", error=str(e))
        return "other", 0.0
    except Exception as e:  # noqa: BLE001
        log.warning("intent_classifier_unexpected", error=str(e))
        return "other", 0.0

    latency_ms = int((time.perf_counter() - started) * 1000)
    raw = (resp.choices[0].message.content or "") if resp.choices else ""
    label = _parse_llm_label(raw)
    log.info(
        "intent_classifier_latency_ms",
        latency_ms=latency_ms,
        model=settings.INTENT_CLASSIFIER_MODEL,
        label=label,
        raw=raw[:40],
    )
    return label, 1.0


async def classify_intent(ctx: "PipelineContext") -> IntentResult:
    """Двухуровневая классификация: keyword-matcher → LLM.

    Обновляет ctx.intent_label/intent_confidence/escalated. Эскалирует на
    горячих и срочных клиентов.
    """
    settings = get_settings()
    text = ctx.raw_text or ""

    # Уровень 1: keyword-matcher (без LLM-вызова).
    kw = _keyword_match(text)
    if kw is not None:
        ctx.intent_label = kw.intent
        ctx.intent_confidence = kw.confidence
        if kw.intent in ("urgent", "hot_lead"):
            await escalate_to_admin(ctx, reason=kw.reason, urgency=kw.intent)
        return kw

    # Уровень 2: LLM (если включён).
    if not settings.INTENT_CLASSIFIER_ENABLED:
        ctx.intent_label = "other"
        ctx.intent_confidence = 1.0
        return IntentResult(intent="normal", confidence=1.0, source="keyword")

    label, confidence = await classify_with_llm(text)
    ctx.intent_label = label
    ctx.intent_confidence = confidence

    mapped = _label_to_intent(label)
    result = IntentResult(
        intent=mapped,  # type: ignore[arg-type]
        confidence=confidence,
        reason=f"llm:{label}",
        source="llm",
    )

    if label in ("hot_lead", "urgent"):
        await escalate_to_admin(ctx, reason=f"llm:{label}", urgency=label)

    return result


async def escalate_to_admin(
    ctx: "PipelineContext", reason: str, urgency: str = "urgent"
) -> None:
    """Замолкаем на клиенте, отправляем короткое сообщение, алертим админа."""
    settings = get_settings()

    from app.pipeline.gate import set_session_pause  # lazy: avoid circular import

    if ctx.session_id is not None:
        async with get_db_session() as db:
            await insert_funnel_event(
                db,
                ctx.session_id,
                "escalated",
                metadata={"reason": reason, "urgency": urgency},
            )
        await set_session_pause(ctx.session_id, paused=True)

    # Короткое сообщение клиенту
    try:
        from app.main import app as fastapi_app  # lazy: разрываем циклический импорт

        transport = fastapi_app.state.transport
        await transport.send_text(
            ctx.sender_id or ctx.ig_user_id,
            "Секунду, подключу коллегу — администратор ответит вам лично.",
        )
    except Exception as e:
        log.warning("transport_send_failed_in_escalate", error=str(e))

    # Запись в admin_alerts + WARNING-лог (MVP-канал).
    excerpt = (ctx.raw_text or "")[:200]
    await record_admin_alert(ctx.session_id, reason=urgency, excerpt=excerpt)

    # Дополнительно — Telegram/slack, если настроен канал.
    await alert_admin(
        channel=settings.ADMIN_NOTIFY_CHANNEL,
        message=f"🔥 {urgency.upper()} | session {ctx.session_id}",
        context={
            "session_id": ctx.session_id,
            "ig_user_id": ctx.ig_user_id,
            "user_message": excerpt,
            "reason": reason,
        },
    )

    ctx.escalated = True

    log.info(
        "client_escalated",
        session_id=ctx.session_id,
        reason=reason,
        urgency=urgency,
    )
