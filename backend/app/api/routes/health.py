"""Health and readiness probes."""

import asyncio
import logging

from fastapi import APIRouter, Response, status
from fastapi_limiter import FastAPILimiter
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.database import get_engine

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Process liveness probe."""
    return {"status": "ok"}


@router.get("/ready")
async def readiness(response: Response) -> dict[str, str]:
    """Dependency readiness probe asserting PostgreSQL and Redis connectivity."""
    db_ok = False
    redis_ok = False
    try:
        def _ping_db() -> None:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))

        await asyncio.wait_for(asyncio.to_thread(_ping_db), timeout=3.0)
        db_ok = True
    except (SQLAlchemyError, TimeoutError, OSError) as exc:
        logger.error(
            "Readiness probe database check failed",
            extra={"error_type": type(exc).__name__},
        )

    try:
        redis = FastAPILimiter.redis
        if redis is None:
            raise RuntimeError("Redis client is not initialized")
        await asyncio.wait_for(redis.ping(), timeout=3.0)
        redis_ok = True
    except (RedisError, TimeoutError, RuntimeError, OSError) as exc:
        logger.error(
            "Readiness probe redis check failed",
            extra={"error_type": type(exc).__name__},
        )

    if db_ok and redis_ok:
        return {"status": "ready", "database": "connected", "redis": "connected"}

    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "status": "unavailable",
        "database": "connected" if db_ok else "disconnected",
        "redis": "connected" if redis_ok else "disconnected",
    }
