from __future__ import annotations

from redis.exceptions import RedisError

from app.cache.redis import get_redis
from app.logging import get_logger
from app.pipeline.types import PipelineContext
from app.tasks.celery_app import celery_app

log = get_logger(__name__)

# Имя Celery-таски — импортируем по строке, чтобы не создавать цикл
# (task модуль реализуется в stage 1.4).
DEBOUNCE_TASK_NAME = "app.tasks.pipeline.process_debounced"


async def enqueue(ctx: PipelineContext) -> None:
    """Положить сообщение в Redis-буфер и (если нужно) поставить Celery-задачу."""
    buf_key = f"debounce:buf:{ctx.ig_user_id}"
    lock_key = f"debounce:lock:{ctx.ig_user_id}"

    try:
        redis = get_redis()
        await redis.rpush(buf_key, ctx.raw_text)
        await redis.expire(buf_key, 10)

        # SET NX EX — атомарная проверка-и-установка lock'а.
        lock_acquired = await redis.set(lock_key, "1", nx=True, ex=10)
        if lock_acquired:
            celery_app.send_task(
                DEBOUNCE_TASK_NAME,
                args=[ctx.ig_user_id, ctx.session_id],
                countdown=5,
            )
            log.info(
                "debounce_task_scheduled",
                ig_user_id=ctx.ig_user_id,
                session_id=ctx.session_id,
            )
        else:
            log.info(
                "debounce_added_to_buffer",
                ig_user_id=ctx.ig_user_id,
                session_id=ctx.session_id,
            )
    except RedisError as e:
        # Fallback: Redis упал — пропускаем буфер, сразу ставим задачу (бот отвечает без склейки).
        log.warning("redis_down_debounce_fallback", error=str(e))
        celery_app.send_task(
            DEBOUNCE_TASK_NAME,
            args=[ctx.ig_user_id, ctx.session_id],
            countdown=0,
        )


async def flush(ig_user_id: str) -> str:
    """Забрать все сообщения клиента из буфера и очистить его вместе с lock'ом."""
    redis = get_redis()
    buf_key = f"debounce:buf:{ig_user_id}"
    lock_key = f"debounce:lock:{ig_user_id}"
    messages = await redis.lrange(buf_key, 0, -1)
    await redis.delete(buf_key, lock_key)
    return "\n".join(messages)
