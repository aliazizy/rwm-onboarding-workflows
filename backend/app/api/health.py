"""Health and readiness check endpoints."""
import logging
from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from backend.app.config import get_settings
from backend.app.db.pools import pool_manager

logger = logging.getLogger("brades.health")
router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", summary="Process liveness check")
def health_liveness() -> dict:
    """Returns 200 OK if the FastAPI process is running."""
    settings = get_settings()
    return {
        "status": "ok",
        "app_env": settings.APP_ENV,
        "app_name": settings.APP_NAME,
    }


@router.get("/ready", summary="Database readiness check")
def health_readiness() -> JSONResponse:
    """Returns 200 if both restricted connection pools can execute SELECT 1.

    Returns 503 Service Unavailable with generic detail if either pool fails.
    Detailed diagnostics are logged server-side and never leaked in the response.
    """
    try:
        db_results = pool_manager.check_readiness()
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "ready",
                "database": db_results,
            },
        )
    except Exception as exc:
        logger.error(f"Readiness check failed: {exc}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "unavailable",
                "detail": "Database connection unhealthy",
            },
        )
