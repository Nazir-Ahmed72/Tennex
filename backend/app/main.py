"""FastAPI application factory (SRS Module 9).

Start the API from the backend folder with:
    ..\\.venv\\Scripts\\uvicorn app.main:create_app --factory --reload

A factory (instead of a module-level ``app``) means importing this module has no side effects:
tests build an app with their own settings and database, and nothing reads .env at import time.
This module and everything it imports must stay free of torch, ultralytics and catboost
(refinement 1); a test checks that.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import admin, auth, health, matches, tournaments, ws
from app.config import Settings, get_settings
from app.db.migrate import upgrade_to_head
from app.db.session import get_session_factory, init_db
from app.jobs import start_worker_if_idle
from app.logging_config import setup_logging
from app.security import check_jwt_secret
from app.sync_agent import SyncAgent, describe_mode

API_TITLE = "Tennex API"
API_VERSION = "0.4.0"

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    check_jwt_secret(settings.jwt_secret)
    setup_logging(settings.log_level, settings.log_dir)
    init_db(settings.database_url)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # Bring the schema up to date before serving, so the API never runs on an old database.
        upgrade_to_head(settings.database_url)
        # Resume the queue: a job left running by a worker that died is failed, and the oldest
        # queued job starts if nothing is running (e.g. after the PC was restarted).
        with get_session_factory()() as db:
            start_worker_if_idle(settings, db)
        logger.info("Processing mode: %s", describe_mode(settings))
        # The sync agent talks to Colab through the Drive folder (Phase 4b). It runs whenever
        # EXCHANGE_DIR is set, also in local mode, so jobs already on Colab still come back.
        agent = SyncAgent(settings, get_session_factory()) if settings.exchange_dir else None
        if agent:
            agent.start()
        logger.info("Tennex API ready")
        yield
        if agent:
            agent.stop()

    app = FastAPI(title=API_TITLE, version=API_VERSION, lifespan=lifespan)
    app.state.settings = settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,  # the token travels in the Authorization header, not in cookies
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "Range"],
        expose_headers=["Content-Range", "Accept-Ranges", "Content-Length"],
    )
    for module in (health, auth, admin, matches, tournaments, ws):
        app.include_router(module.router)
    return app
