"""Request limits for guests (fixed windows in Redis), e.g. uploads per IP per day."""

import time
from dataclasses import dataclass

from redis.asyncio import Redis


@dataclass(frozen=True)
class Limit:
    name: str
    limit: int
    window_seconds: int

    def message(self) -> str:
        period = "godzinę" if self.window_seconds <= 3600 else "dobę"
        return f"Limit wersji demo: {self.limit} na {period}. Spróbuj później."


class LimitExceededError(Exception):
    def __init__(self, limit: Limit) -> None:
        super().__init__(limit.message())
        self.limit = limit


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def hit(self, limit: Limit, key: str, *, now: float | None = None) -> bool:
        """Count one use; False when the window is already full (the use is still counted)."""
        window = int((now if now is not None else time.time()) // limit.window_seconds)
        bucket = f"ksefhub:rl:{limit.name}:{key}:{window}"
        count = int(await self._redis.incr(bucket))
        if count == 1:
            await self._redis.expire(bucket, limit.window_seconds)
        return count <= limit.limit

    async def check(self, limit: Limit, key: str) -> None:
        if not await self.hit(limit, key):
            raise LimitExceededError(limit)
