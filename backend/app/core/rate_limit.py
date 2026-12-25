"""Shared Redis-backed FastAPI rate-limit dependencies.

The limiter executes the same atomic Lua counter used by FastAPILimiter, but
does not use its ``RateLimiter`` dependency. That dependency scans
``request.app.routes`` and assumes every route entry has a ``path`` attribute;
newer FastAPI versions include deferred router entries that do not.
"""

from __future__ import annotations

import logging
from hashlib import sha256
from math import ceil
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi_limiter import FastAPILimiter
from redis.exceptions import NoScriptError

from app.core.errors import ApplicationError
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.service import AuthenticatedUser

logger = logging.getLogger(__name__)

_LIMIT_WINDOW_MS = 60_000
_STANDARD_LIMIT = 60
_SENSITIVE_ACTION_LIMIT = 10


async def _ip_identifier(request: Request) -> str:
    """Use the ASGI client address; do not trust arbitrary X-Forwarded-For values."""
    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


async def _user_identifier(request: Request) -> str:
    user_id = getattr(request.state, "rate_limit_user_id", None)
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    user_key = sha256(str(user_id).encode("utf-8")).hexdigest()
    return f"user:{user_key}"


def _route_path(request: Request) -> str:
    """Use FastAPI's route template so IDs do not create separate rate buckets."""
    route = request.scope.get("route")
    return getattr(route, "path", request.url.path)


async def _enforce_limit(
    request: Request,
    response: Response,
    *,
    identifier: str,
    bucket: str,
    limit: int,
) -> None:
    try:
        redis = FastAPILimiter.redis
        script_sha = FastAPILimiter.lua_sha
        prefix = FastAPILimiter.prefix
        if redis is None or script_sha is None or not prefix:
            raise RuntimeError("Redis rate limiter has not been initialized")

        route_key = f"{request.method}:{_route_path(request)}:{bucket}"
        key = f"{prefix}:{identifier}:{route_key}"
        try:
            pexpire = await redis.evalsha(
                script_sha,
                1,
                key,
                str(limit),
                str(_LIMIT_WINDOW_MS),
            )
        except NoScriptError:
            FastAPILimiter.lua_sha = await redis.script_load(FastAPILimiter.lua_script)
            pexpire = await redis.evalsha(
                FastAPILimiter.lua_sha,
                1,
                key,
                str(limit),
                str(_LIMIT_WINDOW_MS),
            )

        if pexpire != 0:
            retry_after = max(1, ceil(int(pexpire) / 1000))
            raise HTTPException(
                status_code=429,
                detail="Too many requests",
                headers={"Retry-After": str(retry_after)},
            )
    except HTTPException:
        raise
    except Exception as exc:
        # Fail closed: a Redis outage must not silently disable request limits.
        logger.error("Redis rate-limit check failed", extra={"error_type": type(exc).__name__})
        raise ApplicationError(
            503,
            "rate_limiter_unavailable",
            "Request protection is temporarily unavailable",
        ) from exc


async def limit_by_ip(request: Request, response: Response) -> None:
    await _enforce_limit(
        request,
        response,
        identifier=await _ip_identifier(request),
        bucket="ip",
        limit=_STANDARD_LIMIT,
    )


async def limit_by_authenticated_user(
    request: Request,
    response: Response,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> None:
    request.state.rate_limit_user_id = user.id
    await _enforce_limit(
        request,
        response,
        identifier=await _user_identifier(request),
        bucket="user",
        limit=_STANDARD_LIMIT,
    )


async def limit_sensitive_action_by_authenticated_user(
    request: Request,
    response: Response,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> None:
    request.state.rate_limit_user_id = user.id
    await _enforce_limit(
        request,
        response,
        identifier=await _user_identifier(request),
        bucket="user-sensitive",
        limit=_SENSITIVE_ACTION_LIMIT,
    )
