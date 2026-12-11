import fakeredis
import pytest

from ksef_hub.services.limits import Limit, LimitExceededError, RateLimiter


async def test_fixed_window_limit() -> None:
    limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    limit = Limit("uploads", 2, 3600)
    assert await limiter.hit(limit, "ip1", now=10)
    assert await limiter.hit(limit, "ip1", now=20)
    assert not await limiter.hit(limit, "ip1", now=30)
    assert await limiter.hit(limit, "ip2", now=30)  # separate key
    assert await limiter.hit(limit, "ip1", now=3700)  # next window
    with pytest.raises(LimitExceededError, match="Limit wersji demo: 2 na godzinę"):
        await limiter.check(
            limit,
            "ip1",
        )
        await limiter.check(limit, "ip1")
        await limiter.check(limit, "ip1")
