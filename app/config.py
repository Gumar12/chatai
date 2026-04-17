from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=True, extra="ignore")

    # App
    APP_ENV: Literal["dev", "staging", "prod"] = "dev"
    APP_PORT: int = 8000
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    CLINIC_TZ: str = "Asia/Almaty"

    # Transport
    MESSENGER_TYPE: Literal["instagram_official", "telegram", "instagram_private"] = "instagram_official"

    # Meta
    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    META_PAGE_ACCESS_TOKEN: str = ""
    META_VERIFY_TOKEN: str = ""
    META_API_VERSION: str = "v21.0"
    VERIFY_SIGNATURE: bool = True

    # Admin
    ADMIN_IG_IDS: str = ""
    ADMIN_NOTIFY_CHANNEL: Literal["telegram", "slack", "email"] = "telegram"
    ADMIN_NOTIFY_BOT_TOKEN: str = ""
    ADMIN_NOTIFY_CHAT_ID: str = ""
    ADMIN_EMAIL: str = ""
    SLACK_WEBHOOK_URL: str = ""

    # LLM
    OPENAI_API_KEY: str = ""
    ANTHROPIC_API_KEY: str = ""
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com"

    # Shadow mode (stage 2.3) — параллельный прогон shadow-персонажа в evaluations.
    SHADOW_ENABLED: bool = True
    INTENT_CLASSIFIER_MODEL: str = "gpt-5-nano"
    INTENT_CLASSIFIER_ENABLED: bool = True
    INTENT_CONFIDENCE_THRESHOLD: float = 0.7

    # Google Sheets
    GOOGLE_SA_KEY_PATH: str = "/secrets/google-sa.json"
    GOOGLE_SHEET_ID: str = ""
    GOOGLE_SHEETS_ENABLED: bool = False

    # DB
    DATABASE_URL: str

    # Redis / Celery
    REDIS_URL: str = "redis://redis:6379/0"
    CELERY_BROKER_URL: str = "redis://redis:6379/1"
    CELERY_RESULT_BACKEND: str = "redis://redis:6379/2"

    # Telegram
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_WEBHOOK_SECRET: str = ""

    # Instagram Private (instagrapi)
    IG_USERNAME: str = ""
    IG_PASSWORD: str = ""
    IG_SESSION_PATH: str = "data/ig_session.json"
    IG_POLL_INTERVAL: int = 10  # секунд между опросами DM

    # Business
    DEFAULT_CONSULTATION_DURATION_MIN: int = 60
    # Авто-resume paused-сессий: через сколько часов после постановки паузы
    # Celery beat снимает её. 0 = отключено (резьюм только по команде админа).
    PAUSE_AUTO_RESUME_HOURS: int = 2

    @property
    def admin_ig_id_list(self) -> list[str]:
        return [s.strip() for s in self.ADMIN_IG_IDS.split(",") if s.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
