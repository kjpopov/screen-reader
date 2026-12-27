from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .config import Settings
from .engine import KittenEngine


def configure_logging() -> None:
    log_level_name = os.getenv(
        "LOG_LEVEL",
        "INFO",
    ).upper()

    log_level = getattr(
        logging,
        log_level_name,
        logging.INFO,
    )

    logging.basicConfig(
        level=log_level,
        format=("%(asctime)s %(levelname)s %(name)s %(message)s"),
    )

    # Uvicorn may configure the root logger before importing the application.
    # Setting the package logger explicitly ensures LOG_LEVEL also applies to
    # screen_reader.engine, screen_reader.api, and related modules.
    logging.getLogger("screen_reader").setLevel(log_level)


def create_app(
    settings: Settings | None = None,
) -> FastAPI:
    configure_logging()

    settings = settings or Settings.from_env()

    engine = KittenEngine(
        settings.kitten_model_dir,
        settings.max_concurrent_requests,
        settings.queue_timeout_seconds,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            await asyncio.to_thread(engine.open)
            yield
        finally:
            await asyncio.to_thread(engine.close)

    app = FastAPI(
        title="Screen Reader",
        lifespan=lifespan,
    )

    app.state.settings = settings
    app.state.engine = engine

    app.include_router(
        router,
        prefix="/api",
    )

    if settings.static_dir.exists():
        app.mount(
            "/static",
            StaticFiles(
                directory=settings.static_dir,
            ),
            name="static",
        )

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(settings.static_dir / "index.html")

    return app


app = create_app()
