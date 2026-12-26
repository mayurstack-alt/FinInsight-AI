from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from fastapi_limiter import FastAPILimiter
from starlette.requests import Request

from app.core.errors import ApplicationError
from app.core.rate_limit import limit_by_ip


class FakeRedis:
    def __init__(self, result: int = 0, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.evalsha_calls: list[tuple[object, ...]] = []
        self.script_load_calls = 0

    async def evalsha(self, *args: object) -> int:
        self.evalsha_calls.append(args)
        if self.error:
            raise self.error
        return self.result

    async def script_load(self, _script: str) -> str:
        self.script_load_calls += 1
        return "reloaded-sha"


def make_request() -> Request:
    path = "/api/v1/users/me"
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "route": SimpleNamespace(path=path),
    }
    return Request(scope)


@pytest.mark.asyncio
async def test_ip_limiter_uses_redis_without_scanning_app_routes(monkeypatch) -> None:
    redis = FakeRedis()
    monkeypatch.setattr(FastAPILimiter, "redis", redis)
    monkeypatch.setattr(FastAPILimiter, "lua_sha", "loaded-sha")
    monkeypatch.setattr(FastAPILimiter, "prefix", "fininsight:rate-limit")

    await limit_by_ip(make_request(), Response())

    assert len(redis.evalsha_calls) == 1
    call = redis.evalsha_calls[0]
    assert call[0:2] == ("loaded-sha", 1)
    assert call[2] == "fininsight:rate-limit:ip:127.0.0.1:GET:/api/v1/users/me:ip"
    assert call[3:] == ("60", "60000")


@pytest.mark.asyncio
async def test_ip_limiter_returns_429_and_retry_after_when_limit_is_exceeded(
    monkeypatch,
) -> None:
    monkeypatch.setattr(FastAPILimiter, "redis", FakeRedis(result=1500))
    monkeypatch.setattr(FastAPILimiter, "lua_sha", "loaded-sha")
    monkeypatch.setattr(FastAPILimiter, "prefix", "fininsight:rate-limit")

    with pytest.raises(HTTPException) as exc_info:
        await limit_by_ip(make_request(), Response())

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers["Retry-After"] == "2"


@pytest.mark.asyncio
async def test_ip_limiter_fails_closed_when_redis_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(
        FastAPILimiter,
        "redis",
        FakeRedis(error=ConnectionError("offline")),
    )
    monkeypatch.setattr(FastAPILimiter, "lua_sha", "loaded-sha")
    monkeypatch.setattr(FastAPILimiter, "prefix", "fininsight:rate-limit")

    with pytest.raises(ApplicationError) as exc_info:
        await limit_by_ip(make_request(), Response())

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "rate_limiter_unavailable"
