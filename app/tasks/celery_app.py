from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "logochat",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=["app.tasks.cleanup"],
)

celery_app.conf.update(
    task_soft_time_limit=60,
    task_time_limit=120,
    task_acks_late=True,
    worker_prefetch_multiplier=4,
    timezone="UTC",
    enable_utc=True,
    beat_schedule={
        "cleanup_processed_webhooks_daily": {
            "task": "app.tasks.cleanup.cleanup_processed_webhooks",
            "schedule": crontab(hour=3, minute=0),
        },
    },
)
