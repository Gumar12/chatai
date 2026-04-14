from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import __version__
from app.config import get_settings
from app.logging import setup_logging, get_logger

setup_logging()
log = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    log.info("app_starting", env=settings.APP_ENV, version=__version__)
    yield
    log.info("app_stopping")


app = FastAPI(
    title="LogoChat AI",
    version=__version__,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/readiness")
async def readiness() -> JSONResponse:
    checks = {"app": "ok"}
    return JSONResponse(content={"status": "ready", "checks": checks}, status_code=200)
