"""FastAPI application entry point."""
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from fastapi import FastAPI
from backend.app.api.intake_assistant import router as intake_assistant_router
from backend.app.api.planning import router as planning_router
from backend.app.api.activities import router as activities_router
from backend.app.api.auth import router as auth_router
from backend.app.api.assistant import router as assistant_router
from backend.app.api.cases import router as cases_router
from backend.app.api.documents import router as documents_router
from backend.app.api.health import router as health_router
from backend.app.api.invitations import router as invitations_router
from backend.app.api.submission import router as submission_router
from backend.app.api.reviews import router as reviews_router
from backend.app.api.ui import router as ui_router
from backend.app.ui_assets import router as ui_assets_router
from backend.app.config import get_settings
from backend.app.db.pools import pool_manager
from backend.app.logging import setup_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    settings = get_settings()
    logger = setup_logging(settings.LOG_LEVEL)
    logger.info(f"Starting {settings.APP_NAME} in {settings.APP_ENV} mode")

    # Initialize restricted connection pools
    pool_manager.init_pools(
        app_dsn=settings.DATABASE_URL,
        auth_dsn=settings.AUTH_DATABASE_URL,
        min_size=settings.DB_POOL_MIN_SIZE,
        max_size=settings.DB_POOL_MAX_SIZE,
    )
    yield
    # Clean shutdown
    logger.info("Shutting down application and closing database connection pools")
    pool_manager.close_pools()


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        description="Multi-tenant client onboarding service with database RLS enforcement.",
        lifespan=lifespan,
    )

    # Health endpoints
    application.include_router(health_router)
    # Authentication & tenant selection API
    application.include_router(auth_router)
    # Tenant-scoped engagement & case API
    application.include_router(cases_router)
    application.include_router(intake_assistant_router)
    application.include_router(assistant_router)
    from backend.app.api.workflows import router as workflows_router
    application.include_router(workflows_router)
    application.include_router(activities_router)
    application.include_router(planning_router)
    application.include_router(documents_router)
    application.include_router(submission_router)
    application.include_router(reviews_router)
    # Client invitation resolution & acceptance API
    application.include_router(invitations_router)
    # Sign-in, tenant-selection & workspace UI screens and static assets
    application.include_router(ui_router)
    application.include_router(ui_assets_router)

    return application


app = create_app()
