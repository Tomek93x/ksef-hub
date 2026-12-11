"""Client-side limiter: stay under KSeF limits instead of collecting 429s.

KSeF counts requests per (context, IP) in sliding windows of 1 s, 1 min and 1 h and all limits
apply at once (docs: limity/limity-api.md). The limiter keeps the timestamps of recent requests
and waits until every window has room. It is per process; the server-side 429 handling in the
client stays as the safety net.
"""

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]


class SlidingWindowLimiter:
    def __init__(
        self,
        limits: Sequence[tuple[int, float]],
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        if not limits:
            raise ValueError("at least one (count, seconds) limit is required")
        self._limits = sorted(limits, key=lambda item: item[1])
        self._window = max(seconds for _, seconds in limits)
        self._stamps: deque[float] = deque()
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()

    def _wait_time(self, now: float) -> float:
        while self._stamps and now - self._stamps[0] >= self._window:
            self._stamps.popleft()
        wait = 0.0
        for count, seconds in self._limits:
            recent = [s for s in self._stamps if now - s < seconds]
            if len(recent) >= count:
                # the oldest request inside the window must leave it first
                wait = max(wait, recent[-count] + seconds - now)
        return wait

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = self._clock()
                wait = self._wait_time(now)
                if wait <= 0:
                    self._stamps.append(now)
                    return
                await self._sleep(wait)


# Conservative defaults, well below the TEST environment limits (10x PROD) and close to PROD.
DEFAULT_LIMITS: tuple[tuple[int, float], ...] = ((5, 1.0), (60, 60.0), (1200, 3600.0))
