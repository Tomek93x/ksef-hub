import datetime as dt

import pytest
import respx

from ksef_hub.ksef.auth import KsefAuthenticator
from ksef_hub.ksef.certs import self_signed_person
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.errors import KsefAuthenticationError, KsefUnauthorizedError
from ksef_hub.ksef.ratelimit import SlidingWindowLimiter
from recorded import BASE, response

NIP = "5260250274"
CREDS = self_signed_person(NIP)


class Clock:
    def __init__(self) -> None:
        self.value = dt.datetime(2026, 12, 11, 16, 0, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.value


async def no_sleep(_: float) -> None:
    return None


def token_json(name: str, minutes: int, clock: Clock) -> dict[str, str]:
    return {"token": name, "validUntil": (clock.value + dt.timedelta(minutes=minutes)).isoformat()}


def mock_auth(clock: Clock, statuses: list[int] | None = None) -> dict[str, respx.Route]:
    respx.post(f"{BASE}/auth/challenge").mock(return_value=response("challenge"))
    respx.post(f"{BASE}/auth/xades-signature").mock(return_value=response("xades"))
    respx.get(url__regex=rf"{BASE}/auth/rev2/.+").mock(
        side_effect=[
            respx.MockResponse(200, json={"status": {"code": c, "description": "d"}})
            for c in (statuses or [100, 200])
        ]
    )
    redeem = respx.post(f"{BASE}/auth/token/redeem").mock(
        return_value=respx.MockResponse(
            200,
            json={
                "accessToken": token_json("access-1", 15, clock),
                "refreshToken": token_json("refresh-1", 60 * 24 * 7, clock),
            },
        )
    )
    refresh = respx.post(f"{BASE}/auth/token/refresh").mock(
        return_value=respx.MockResponse(
            200, json={"accessToken": token_json("access-2", 15, clock)}
        )
    )
    return {"redeem": redeem, "refresh": refresh}


def authenticator(clock: Clock) -> KsefAuthenticator:
    client = KsefClient(limiter=SlidingWindowLimiter([(1000, 1.0)]), sleep=no_sleep)
    return KsefAuthenticator(client, CREDS, NIP, now=clock, sleep=no_sleep, poll_interval=1)


@respx.mock
async def test_authenticates_once_and_caches_the_token() -> None:
    clock = Clock()
    routes = mock_auth(clock)
    auth = authenticator(clock)
    assert await auth.access_token() == "access-1"
    assert await auth.access_token() == "access-1"
    assert routes["redeem"].call_count == 1
    assert NIP in repr(auth) and "access" not in repr(auth)


@respx.mock
async def test_refreshes_before_expiry_then_reauthenticates_after_refresh_expiry() -> None:
    clock = Clock()
    routes = mock_auth(clock, statuses=[200, 200])
    auth = authenticator(clock)
    await auth.access_token()
    clock.value += dt.timedelta(minutes=14, seconds=30)  # inside the refresh margin
    assert await auth.access_token() == "access-2"
    assert routes["refresh"].call_count == 1
    clock.value += dt.timedelta(days=8)  # refresh token expired too
    await auth.access_token()
    assert routes["redeem"].call_count == 2


@respx.mock
async def test_failed_authentication_status_is_mapped() -> None:
    clock = Clock()
    mock_auth(clock, statuses=[100, 460])
    with pytest.raises(KsefAuthenticationError) as info:
        await authenticator(clock).access_token()
    assert info.value.code == 460 and "Certyfikat" in info.value.message
    assert not info.value.retryable


@respx.mock
async def test_call_with_token_reauthenticates_once_on_401() -> None:
    clock = Clock()
    routes = mock_auth(clock, statuses=[200, 200])
    auth = authenticator(clock)
    calls: list[str] = []

    async def operation(token: str) -> str:
        calls.append(token)
        if len(calls) == 1:
            raise KsefUnauthorizedError("expired", 401)
        return "ok"

    assert await auth.call_with_token(operation) == "ok"
    assert routes["redeem"].call_count == 2
