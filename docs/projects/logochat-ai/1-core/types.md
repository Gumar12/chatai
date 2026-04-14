# Типы данных

> Pydantic-модели, JSON-схемы, структуры на границах системы. Источник правды для кода на всех слоях.

## Группы типов

1. **Входящие от Meta** — webhook payload (Instagram → наш сервер)
2. **Исходящие в Meta** — форматы отправки сообщений
3. **Внутренние** — пайплайн, контекст, сессии
4. **LLM-контракт** — Structured Output, Tool Calling
5. **Конфиги** — характеры, LLM-провайдеры

---

## 1. Входящие: Instagram Webhook

### Основная обёртка
```python
from pydantic import BaseModel, Field
from typing import Optional, Literal

class WebhookEntry(BaseModel):
    id: str                                  # YOUR_APP_USERS_IG_ID
    time: int                                # timestamp уведомления
    messaging: list["MessagingEvent"]

class WebhookPayload(BaseModel):
    object: Literal["instagram"]
    entry: list[WebhookEntry]
```

### Событие messaging
Три вида: сообщение, postback (клик по кнопке), прочее.

```python
class Sender(BaseModel):
    id: str                                  # IGSID клиента

class Recipient(BaseModel):
    id: str                                  # IGSID клиники

class QuickReplyPayload(BaseModel):
    payload: str                             # то, что мы положили в кнопку

class Referral(BaseModel):
    ref: Optional[str] = None                # метка рекламы
    ad_id: Optional[str] = None
    source: Optional[str] = None             # "ADS"
    type: Optional[str] = None               # "OPEN_THREAD"

class MessageContent(BaseModel):
    mid: str                                 # уникальный ID сообщения (дедуп!)
    text: Optional[str] = None
    is_echo: bool = False                    # админ ответил сам
    is_deleted: bool = False
    is_unsupported: bool = False
    quick_reply: Optional[QuickReplyPayload] = None
    referral: Optional[Referral] = None
    attachments: Optional[list[dict]] = None # пока не поддерживаем, логируем

class Postback(BaseModel):
    title: str                               # текст кнопки
    payload: str                             # данные кнопки

class MessagingEvent(BaseModel):
    sender: Sender
    recipient: Recipient
    timestamp: int
    message: Optional[MessageContent] = None
    postback: Optional[Postback] = None
```

### Формат верификации (GET /webhook)
```python
class VerificationQuery(BaseModel):
    hub_mode: Literal["subscribe"] = Field(alias="hub.mode")
    hub_verify_token: str = Field(alias="hub.verify_token")
    hub_challenge: int = Field(alias="hub.challenge")
```

---

## 2. Исходящие: Meta Send API

### Текст
```python
class SendText(BaseModel):
    recipient: dict = {"id": str}
    message: dict = {"text": str}
```

### Quick Replies (до 13 кнопок, max 20 символов на title)
```python
class QuickReply(BaseModel):
    content_type: Literal["text", "user_phone_number", "user_email"] = "text"
    title: str                              # max 20 символов
    payload: str                            # max 1000 символов

class SendQuickReplies(BaseModel):
    recipient: dict                         # {"id": "<IGSID>"}
    message: dict                           # {"text": ..., "quick_replies": [...]}
```

### Sender Actions (typing_on, typing_off, mark_seen)
```python
class SenderAction(BaseModel):
    recipient: dict                         # {"id": "<IGSID>"}
    sender_action: Literal["typing_on", "typing_off", "mark_seen"]
```

### Generic Template (карусели карточек, до 10 элементов)
```python
class Button(BaseModel):
    type: Literal["web_url", "postback"]
    title: str
    url: Optional[str] = None               # для web_url
    payload: Optional[str] = None           # для postback

class TemplateElement(BaseModel):
    title: str
    subtitle: Optional[str] = None
    image_url: Optional[str] = None
    default_action: Optional[dict] = None
    buttons: Optional[list[Button]] = None
```

---

## 3. Внутренние типы

### PipelineContext (главный объект в пайплайне)
```python
from datetime import datetime

class PipelineContext(BaseModel):
    """Объект, который проходит через всю цепочку обработки."""
    ig_user_id: str
    ig_message_id: str                      # mid из webhook
    user_id: Optional[int] = None           # ID из БД (заполняется в Gate)
    session_id: Optional[int] = None
    session: Optional["SessionState"] = None

    raw_text: str                           # собранный после debounce
    raw_messages: list[str] = []            # отдельные сообщения до склейки
    referral: Optional[Referral] = None
    quick_reply_payload: Optional[str] = None

    # Заполняется в Context Builder
    character: Optional["Character"] = None
    history: list[dict] = []                # [{"role": "user", "content": "..."}]
    rag_context: str = ""
    authors_note: str = ""                  # динамический блок: "сейчас 15:00, врач свободен до 17:00"
    system_prompt: str = ""                 # собранный итоговый

    # Заполняется LLM Call
    llm_response: Optional["LLMResponse"] = None
    shadow_response: Optional["LLMResponse"] = None

    # Метаданные
    started_at: datetime
    webhook_payload: Optional[dict] = None  # сырой payload для отладки
```

### SessionState
```python
class SessionState(BaseModel):
    id: int
    user_id: int
    character_id: Optional[int] = None
    bot_status: Literal["active", "paused", "complaint"]
    current_stage: Literal[
        "greeting", "intent_identified", "time_negotiation",
        "confirmation", "success", "complaint", "dropout"
    ]
    created_at: datetime
    updated_at: datetime
    metadata: dict = {}
```

### Character (персонаж бота)
```python
class LLMConfig(BaseModel):
    provider: Literal["openai", "anthropic", "deepseek"]
    model: str                              # "gpt-4o-mini", "claude-haiku-4-5"
    temperature: float = 0.7
    max_tokens: int = 1000
    max_context_tokens: int = 8000          # бюджет истории + RAG

class Character(BaseModel):
    id: int
    slug: str                               # "empathic_v1"
    name: str
    description: str
    personality: str
    scenario: Optional[str] = None
    first_message: Optional[str] = None
    example_dialogue: Optional[str] = None
    post_history_instructions: Optional[str] = None
    llm_config: LLMConfig
    traffic_share: float                    # 0.0–1.0
    is_active: bool
    is_shadow: bool
```

---

## 4. LLM-контракт: Structured Output

LLM **обязан** вернуть JSON по этой схеме (проверяется через `response_format: json_schema` с `strict: true`).

### Схема ответа
```python
class QuickReplyOption(BaseModel):
    title: str = Field(..., max_length=20)
    payload: str = Field(..., max_length=1000)

class LLMResponse(BaseModel):
    parts: list[str] = Field(..., min_length=1, max_length=5)
    """
    Массив сообщений для отправки по очереди через Humanizer.
    Каждое сообщение = одна отправка в Instagram с typing_on и паузой перед ней.
    """

    quick_replies: Optional[list[QuickReplyOption]] = None
    """Прикрепляются к ПОСЛЕДНЕМУ part'у, если заданы."""

    current_stage: Literal[
        "greeting", "intent_identified", "time_negotiation",
        "confirmation", "success", "complaint", "dropout"
    ]
    """Текущий этап воронки, определяемый самой моделью."""

    tool_calls: Optional[list["ToolCall"]] = None
    """Если LLM хочет вызвать функцию (check_availability, book_appointment, ...)"""
```

### JSON Schema для response_format
```python
LLM_RESPONSE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "bot_response",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "parts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 5
                },
                "quick_replies": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string", "maxLength": 20},
                            "payload": {"type": "string", "maxLength": 1000}
                        },
                        "required": ["title", "payload"],
                        "additionalProperties": False
                    }
                },
                "current_stage": {
                    "type": "string",
                    "enum": ["greeting", "intent_identified", "time_negotiation",
                             "confirmation", "success", "complaint", "dropout"]
                }
            },
            "required": ["parts", "current_stage"],
            "additionalProperties": False
        }
    }
}
```

### Tools (функции, доступные LLM)
```python
class ToolCall(BaseModel):
    name: str                               # "check_availability"
    arguments: dict                         # {"date": "2026-04-16", "time": "15:00", "doctor_id": 5}
    call_id: str                            # для связки результата с вызовом

# Определения tools (в формате OpenAI):
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": "Проверить свободен ли врач в указанное время",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_id": {"type": "integer"},
                    "date": {"type": "string", "format": "date"},
                    "time": {"type": "string", "pattern": "^([01]?[0-9]|2[0-3]):[0-5][0-9]$"}
                },
                "required": ["doctor_id", "date", "time"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Записать клиента на приём (после подтверждения)",
            "parameters": {
                "type": "object",
                "properties": {
                    "user_id": {"type": "integer"},
                    "doctor_id": {"type": "integer"},
                    "date": {"type": "string"},
                    "time": {"type": "string"},
                    "duration_min": {"type": "integer"}
                },
                "required": ["user_id", "doctor_id", "date", "time"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "log_complaint",
            "description": "Зафиксировать жалобу, бот больше не пишет",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Суть жалобы в 1-2 предложениях"}
                },
                "required": ["summary"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Найти информацию в базе (врачи, прайсы, услуги, FAQ)",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["doctor", "price", "faq", "policy"]
                    }
                },
                "required": ["query"]
            }
        }
    }
]
```

### Результаты tools (отправляются обратно в LLM)
```python
class AvailabilityResult(BaseModel):
    is_free: bool
    doctor_id: int
    date: str
    time: str
    alternatives: list[str] = []            # если занято: ["14:00", "16:00"]

class BookingResult(BaseModel):
    success: bool
    appointment_id: Optional[int] = None
    error: Optional[str] = None             # "time_taken", "doctor_inactive"

class ComplaintResult(BaseModel):
    logged: bool
    complaint_id: int

class KnowledgeResult(BaseModel):
    found: bool
    documents: list[dict]                   # [{"title": ..., "content": ..., "score": 0.87}]
```

---

## 5. LLM-абстракция

Один интерфейс для всех провайдеров. Провайдер выбирается из `Character.llm_config`.

```python
from abc import ABC, abstractmethod

class LLMProvider(ABC):
    @abstractmethod
    async def generate(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        response_format: dict | None = None,
        config: LLMConfig = None
    ) -> LLMResponse:
        ...

class OpenAIProvider(LLMProvider): ...
class AnthropicProvider(LLMProvider): ...
class DeepSeekProvider(LLMProvider): ...

# Фабрика:
def get_provider(config: LLMConfig) -> LLMProvider:
    return {
        "openai": OpenAIProvider,
        "anthropic": AnthropicProvider,
        "deepseek": DeepSeekProvider,
    }[config.provider]()
```

---

## 6. Author's Note (динамический контекст)

Один из ключевых паттернов из SillyTavern. **Не** часть системного промта (тот статичен), а динамический блок, вставляемый **перед последним сообщением пользователя**.

```python
class AuthorsNote(BaseModel):
    """Динамический контекст текущего момента, подмешивается в каждый запрос."""
    current_datetime: str                   # "2026-04-14 15:20 (понедельник)"
    doctor_status: Optional[str] = None     # "Иванова свободна с 15:00 до 17:00"
    clinic_status: Optional[str] = None     # "клиника работает до 20:00"
    special_notes: Optional[str] = None     # "в эту неделю акция -20% на логомассаж"

    def render(self) -> str:
        lines = [f"[Текущая ситуация: {self.current_datetime}"]
        if self.doctor_status: lines.append(self.doctor_status)
        if self.clinic_status: lines.append(self.clinic_status)
        if self.special_notes: lines.append(self.special_notes)
        return " | ".join(lines) + "]"
```

---

## Заметки

- Все datetime — `TIMESTAMPTZ`, всегда UTC, переводим в локаль только при рендере клиенту
- Токены считаем через `tiktoken` (OpenAI) или `anthropic.count_tokens()` — результат в `PipelineContext.token_count`
- Никаких `None`-строк в LLM — `Optional[str]` нужно рендерить как "" или выкидывать из промта
