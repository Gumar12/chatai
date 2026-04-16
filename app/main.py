from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.cache.redis import close_redis, get_redis, init_redis
from app.config import get_settings
from app.db.session import dispose_engine, get_db_session, init_engine
from app.logging import get_logger, setup_logging
from app.messenger import InstagramOfficialTransport
from app.pipeline.intent import load_keywords
from app.webhook import router as webhook_router

setup_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    log.info("app_starting", env=settings.APP_ENV, version=__version__)
    init_engine()
    await init_redis()
    if settings.MESSENGER_TYPE == "instagram_official":
        app.state.transport = InstagramOfficialTransport(
            settings.META_PAGE_ACCESS_TOKEN, settings.META_API_VERSION
        )
    elif settings.MESSENGER_TYPE == "telegram":
        from app.messenger import TelegramTransport
        from app.webhook_telegram import router as tg_router
        app.state.transport = TelegramTransport(settings.TELEGRAM_BOT_TOKEN)
        app.include_router(tg_router)
    elif settings.MESSENGER_TYPE == "instagram_private":
        from app.messenger import InstagrapiTransport
        # login() не вызываем здесь — он блокирующий.
        # Логин происходит внутри Celery task poll_instagram_dm.
        app.state.transport = InstagrapiTransport(
            username=settings.IG_USERNAME,
            password=settings.IG_PASSWORD,
            session_path=settings.IG_SESSION_PATH,
        )
    load_keywords(
        Path("data/keywords/urgent.txt"),
        Path("data/keywords/hot.txt"),
    )
    log.info("subsystems_ready")
    yield
    log.info("app_stopping")
    await app.state.transport.close()
    await close_redis()
    await dispose_engine()


app = FastAPI(title="LogoChat AI", version=__version__, lifespan=lifespan)
app.include_router(webhook_router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/readiness")
async def readiness() -> JSONResponse:
    checks: dict[str, str] = {}
    try:
        async with get_db_session() as session:
            await session.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"fail: {type(e).__name__}"

    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"fail: {type(e).__name__}"

    all_ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        content={"status": "ready" if all_ok else "not_ready", "checks": checks},
        status_code=200 if all_ok else 503,
    )
