from __future__ import annotations

import hashlib
import json

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.redis import get_redis
from app.config import get_settings
from app.db.models import RagDocument

_EMB_CACHE_TTL = 86400  # 24h


async def embed_text(
    text_input: str,
    model: str = "text-embedding-3-small",
) -> list[float]:
    cache_key = f"emb:{hashlib.sha256(text_input.encode()).hexdigest()}"
    redis = get_redis()

    cached = await redis.get(cache_key)
    if cached:
        return json.loads(cached)

    settings = get_settings()
    async with httpx.AsyncClient() as client:
        resp = await client.post(
            "https://api.openai.com/v1/embeddings",
            headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
            json={"input": text_input, "model": model},
            timeout=30.0,
        )
        resp.raise_for_status()
        embedding = resp.json()["data"][0]["embedding"]

    await redis.setex(cache_key, _EMB_CACHE_TTL, json.dumps(embedding))
    return embedding


async def rag_search(
    session: AsyncSession,
    embedding: list[float],
    limit: int = 3,
    category: str | None = None,
) -> list[RagDocument]:
    embedding_literal = f"[{','.join(str(v) for v in embedding)}]"

    stmt = (
        select(RagDocument)
        .add_columns(
            RagDocument.embedding.cosine_distance(text(f"'{embedding_literal}'::vector")).label("distance")
        )
    )

    if category:
        stmt = stmt.where(RagDocument.category == category)

    stmt = stmt.order_by("distance").limit(limit)

    result = await session.execute(stmt)
    return [row[0] for row in result.all()]


def format_rag_context(docs: list[RagDocument]) -> str:
    if not docs:
        return ""
    parts = []
    for doc in docs:
        header = f"[{doc.category}]"
        if doc.title:
            header += f" {doc.title}"
        parts.append(f"{header}\n{doc.content}")
    return "\n---\n".join(parts)
