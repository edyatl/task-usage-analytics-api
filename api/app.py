#!/usr/bin/env python3
"""
The FastAPI application instance.

Developed by @edyatl <edyatl@yandex.ru> April 2026
https://github.com/edyatl

"""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import asyncio as aioredis
from sqlalchemy import text

from api.auth.routes import auth_router
from api.config import config as cfg
from api.db import engine
from api.logger import get_func_logger
from api.usage.routes import usage_router

logger = get_func_logger()


def _configure_logging() -> None:
    """Configure log levels for third-party libraries based on debug mode."""
    log_level = logging.DEBUG if cfg.DEBUG else logging.ERROR
    logging.getLogger("fastapi").setLevel(log_level)
    logging.getLogger("sqlalchemy").setLevel(log_level)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Manage startup connectivity checks and graceful resource shutdown."""
    redis_client: aioredis.Redis = aioredis.from_url(
        cfg.REDIS_URL,
        password=cfg.REDIS_PASSWORD,
    )
    app.state.redis = redis_client

    logger.info("Starting service checks...")

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        logger.info("Database connection: OK")
    except Exception as exc:
        logger.error("Database connection: FAILED (%s)", exc)

    try:
        await redis_client.ping()
        logger.info("Redis connection: OK")
    except Exception as exc:
        logger.error("Redis connection: FAILED (%s)", exc)

    logger.info("Service checks completed.")

    try:
        yield
    finally:
        logger.info("Shutting down services...")
        await redis_client.aclose()
        await engine.dispose()
        logger.info("Services shut down successfully.")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application instance."""
    _configure_logging()

    app = FastAPI(
        title=cfg.APP_NAME,
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:8080", cfg.APP_URL],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth_router, prefix="/api/auth", tags=["auth"])
    app.include_router(usage_router, prefix="/api/usage", tags=["usage"])

    @app.get("/", response_class=JSONResponse)
    async def root() -> JSONResponse:
        """Test endpoint to verify FastAPI is operating normally."""
        return JSONResponse(
            content={"message": "FastAPI is operating normally."},
        )

    return app


app = create_app()
