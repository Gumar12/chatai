import os

from celery import Celery
from celery.schedules import crontab

from app.config import get_settings

settings = get_settings()

celery_app = Celery(
    "logochat",
    broker=settings.CELERY_BROKER_URL,
    backend=settings.CELERY_RESULT_BACKEND,
    include=[
        "app.tasks.cleanup",
        "app.tasks.pipeline",
        "app.tasks.followup",
        "app.tasks.shadow",
        "app.tasks.sync_sheets",
        "app.tasks.poll_instagram",
        "app.tasks.auto_resume",
    ],
)

celery_app.conf.update(
    task_soft_time_limit=60,
    task_time_limit=120,
    task_acks_late=True,
    worker_prefetch_multiplier=4,
    timezone="UTC",
    enable_utc=True,
    task_default_queue="default",
    task_routes={
        "app.tasks.pipeline.process_hot_lead": {"queue": "high_priority"},
    },
    beat_schedule={
        "cleanup_processed_webhooks_daily": {
            "task": "app.tasks.cleanup.cleanup_processed_webhooks",
            "schedule": crontab(hour=3, minute=0),
        },
        "sync_appointments_every_5min": {
            "task": "app.tasks.sync_sheets.sync_appointments",
            "schedule": crontab(minute="*/5"),
        },
        "sync_complaints_every_5min": {
            "task": "app.tasks.sync_sheets.sync_complaints",
            "schedule": crontab(minute="*/5"),
        },
        "poll-instagram-dm": {
            "task": "poll_instagram_dm",
            "schedule": float(os.environ.get("IG_POLL_INTERVAL", 10)),
        },
        "auto_resume_paused_every_10min": {
            "task": "app.tasks.auto_resume.auto_resume_paused_sessions",
            "schedule": crontab(minute="*/10"),
        },
    },
)
