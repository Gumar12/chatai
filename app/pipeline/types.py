from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from app.schemas import Referral


class IntentResult(BaseModel):
    intent: Literal["urgent", "hot_lead", "normal", "spam", "off_topic"]
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str = ""
    source: Literal["keyword", "llm"] = "keyword"


class QuickReplyOption(BaseModel):
    title: str = Field(..., max_length=20)
    payload: str = Field(..., max_length=1000)


class ToolCall(BaseModel):
    name: str
    arguments: dict = Field(default_factory=dict)
    call_id: str = ""


class LLMConfig(BaseModel):
    provider: Literal["openai", "anthropic", "deepseek"]
    model: str
    temperature: float = 0.7
    max_tokens: int = 2000
    max_context_tokens: int = 8000


class LLMResponse(BaseModel):
    parts: list[str] = Field(..., min_length=1, max_length=5)
    quick_replies: Optional[list[QuickReplyOption]] = None
    current_stage: Literal[
        "greeting",
        "intent_identified",
        "time_negotiation",
        "confirmation",
        "success",
        "complaint",
        "dropout",
    ]
    tool_calls: Optional[list[ToolCall]] = None


class SessionState(BaseModel):
    """Pydantic-зеркало ChatSession ORM (см. db/models.py).

    Нужно для сериализации PipelineContext (.model_dump()) и типизации.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    character_id: Optional[int] = None
    bot_status: Literal["active", "paused", "complaint"]
    current_stage: Literal[
        "greeting",
        "intent_identified",
        "time_negotiation",
        "confirmation",
        "success",
        "complaint",
        "dropout",
    ]
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    metadata: dict = Field(default_factory=dict)

    @classmethod
    def from_orm_obj(cls, obj) -> "SessionState":
        # В ORM поле называется metadata_ (metadata — зарезервировано SQLAlchemy),
        # в Pydantic — metadata.
        return cls(
            id=obj.id,
            user_id=obj.user_id,
            character_id=obj.character_id,
            bot_status=obj.bot_status,
            current_stage=obj.current_stage,
            created_at=obj.created_at,
            updated_at=obj.updated_at,
            metadata=obj.metadata_ or {},
        )


class PipelineContext(BaseModel):
    """Объект, который проходит через всю цепочку обработки одного сообщения."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    ig_user_id: str
    ig_message_id: str
    sender_id: str = ""
    messenger_type: str = ""
    user_id: Optional[int] = None
    session_id: Optional[int] = None
    session: Optional[SessionState] = None

    raw_text: str = ""
    raw_messages: list[str] = Field(default_factory=list)
    referral: Optional[Referral] = None
    quick_reply_payload: Optional[str] = None

    intent: Optional[IntentResult] = None
    intent_label: Optional[str] = None
    intent_confidence: Optional[float] = None
    escalated: bool = False

    # Заполняется в stage 1.4 (context.py)
    character: Optional[Any] = None
    history: list[dict] = Field(default_factory=list)
    rag_context: str = ""
    authors_note: str = ""
    system_prompt: str = ""

    # Заполняется в stage 1.5 (llm.py)
    llm_response: Optional[LLMResponse] = None
    shadow_response: Optional[LLMResponse] = None

    skip_rag: bool = False
    skip_authors_note: bool = False
    # shadow-mode: tools не должны писать в БД / менять состояние сессии.
    dry_run: bool = False

    started_at: datetime
    webhook_payload: Optional[dict] = None
