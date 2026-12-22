from __future__ import annotations

import ipaddress
import logging
import re
import time
import uuid
from collections import defaultdict, deque

from fastapi import Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from app.core.config import get_settings

logger = logging.getLogger("vidora.security")
settings = get_settings()


class RateLimitBackendUnavailable(RuntimeError):
    """Raised when production cannot reach the shared rate-limit backend."""


class RateLimiter:
    def __init__(self) -> None:
        self._local: dict[str, deque[float]] = defaultdict(deque)
        self._redis: Redis | None = None
        try:
            self._redis = Redis.from_url(settings.redis_url, decode_responses=True)
        except Exception:
            self._redis = None

    async def allowed(self, key: str, limit: int) -> tuple[bool, int]:
        now = int(time.time())
        redis_key = f"vidora:ratelimit:{now // 60}:{key}"
        if self._redis is not None:
            try:
                count = int(await self._redis.incr(redis_key))
                if count == 1:
                    await self._redis.expire(redis_key, 65)
                return count <= limit, max(0, limit - count)
            except Exception as exc:
                logger.warning("Rate-limit backend unavailable")
                if settings.environment.lower() in {"production", "prod"}:
                    raise RateLimitBackendUnavailable from exc

        bucket = self._local[key]
        cutoff = time.monotonic() - 60
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False, 0
        bucket.append(time.monotonic())
        return True, max(0, limit - len(bucket))


rate_limiter = RateLimiter()


def _trusted_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in settings.trusted_proxy_addresses.split(","):
        entry = raw.strip()
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            logger.warning("Ignoring an invalid trusted proxy entry")
    return networks


def _is_trusted(address: str, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in networks)


def _forwarded_client(peer: str, header: str | None) -> str:
    """Return the client address, honouring X-Forwarded-For only when trusted.

    A proxy appends to X-Forwarded-For, so the right-most entries are the ones
    written by infrastructure we control. Reading from the right and skipping
    trusted proxies means a client cannot spoof its address by sending its own
    header. With trust disabled the header is ignored entirely, which is what a
    direct-to-internet deployment needs.
    """
    if not settings.trust_forwarded_for or not header:
        return peer
    networks = _trusted_networks()
    if not _is_trusted(peer, networks):
        return peer
    for hop in reversed([item.strip() for item in header.split(",") if item.strip()]):
        try:
            candidate = str(ipaddress.ip_address(hop))
        except ValueError:
            continue
        if _is_trusted(candidate, networks):
            continue
        return candidate
    return peer


def _client_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    client = _forwarded_client(peer, request.headers.get("x-forwarded-for"))
    return client.replace("/", "_")[:128]


def _rate_limit_policy(path: str, method: str) -> tuple[str, int]:
    if path.startswith("/api/v1/auth/"):
        return "auth", settings.auth_rate_limit_per_minute
    if path in {"/api/v1/analyze", "/api/v1/analyzer/preview"}:
        return "analyzer", settings.analyzer_rate_limit_per_minute
    if path == "/api/v1/downloads" and method.upper() == "POST":
        return "download_create", settings.download_rate_limit_per_minute
    return "api", settings.rate_limit_per_minute


async def security_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    path = request.url.path
    task_match = re.search(r"/downloads/([0-9a-fA-F-]{36})", path)
    request.state.task_id = task_match.group(1) if task_match else None
    bucket, limit = _rate_limit_policy(path, request.method)
    try:
        allowed, remaining = await rate_limiter.allowed(
            f"{_client_key(request)}:{bucket}", limit
        )
    except RateLimitBackendUnavailable:
        response = JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "rate_limit_backend_unavailable",
                    "message": "Rate limiting is temporarily unavailable",
                    "request_id": request_id,
                }
            },
            headers={"Retry-After": "30", "X-Request-ID": request_id},
        )
    else:
        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "rate_limited",
                        "message": "Too many requests",
                        "request_id": request_id,
                    }
                },
                headers={
                    "Retry-After": "60",
                    "X-Request-ID": request_id,
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
        else:
            try:
                response = await call_next(request)
            except Exception:
                logger.exception(
                    "Unhandled request failure request_id=%s path=%s",
                    request_id,
                    path,
                )
                raise
            logger.info(
                "request_complete request_id=%s user_id=%s task_id=%s method=%s path=%s status=%s",
                request_id,
                getattr(request.state, "user_id", "anonymous"),
                getattr(request.state, "task_id", None),
                request.method,
                path,
                response.status_code,
            )
            response.headers["X-Request-ID"] = request_id
            response.headers["X-RateLimit-Limit"] = str(limit)
            response.headers["X-RateLimit-Remaining"] = str(remaining)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Cache-Control"] = "no-store" if bucket == "auth" else "private, no-cache"
    if settings.environment.lower() in {"production", "prod"}:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response
