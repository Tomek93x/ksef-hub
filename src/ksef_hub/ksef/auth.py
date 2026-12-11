"""Certificate (XAdES) authentication with token caching and refresh.

Flow (docs: uwierzytelnianie.md): challenge → signed AuthTokenRequest → poll the operation status
→ redeem the token pair once → use the access token; refresh it with the refresh token shortly
before it expires; authenticate from scratch when the refresh token is gone or rejected.
Tokens live only in process memory.
"""

import asyncio
import datetime as dt
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from ksef_hub.ksef.certs import SigningCredentials
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.errors import (
    AUTH_RETRYABLE,
    AUTH_STATUS_MESSAGES,
    KsefAuthenticationError,
    KsefError,
    KsefUnauthorizedError,
)
from ksef_hub.ksef.models import TokenInfo
from ksef_hub.ksef.xades import auth_token_request, sign_enveloped

log = logging.getLogger(__name__)
Now = Callable[[], dt.datetime]
Sleep = Callable[[float], Awaitable[None]]
REFRESH_MARGIN = dt.timedelta(seconds=60)


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class _Tokens:
    access: TokenInfo = field(repr=False)
    refresh: TokenInfo = field(repr=False)


class KsefAuthenticator:
    def __init__(
        self,
        client: KsefClient,
        credentials: SigningCredentials,
        nip: str,
        *,
        poll_interval: float = 1.0,
        timeout: float = 120.0,
        now: Now = _utcnow,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self._credentials = credentials
        self.nip = nip
        self._poll_interval = poll_interval
        self._timeout = timeout
        self._now = now
        self._sleep = sleep
        self._tokens: _Tokens | None = None
        self._lock = asyncio.Lock()

    def __repr__(self) -> str:
        return f"KsefAuthenticator(nip={self.nip!r})"

    async def _authenticate(self) -> _Tokens:
        challenge = await self._client.auth_challenge()
        document = auth_token_request(challenge.challenge, self.nip)
        init = await self._client.auth_xades(sign_enveloped(document, self._credentials))
        operation_token = init.authentication_token.token
        waited = 0.0
        while True:
            status = (await self._client.auth_status(init.reference_number, operation_token)).status
            if status.code == 200:
                break
            if status.code != 100:
                message = AUTH_STATUS_MESSAGES.get(status.code, status.description)
                raise KsefAuthenticationError(
                    message,
                    code=status.code,
                    details=status.details,
                    retryable=status.code in AUTH_RETRYABLE,
                )
            if waited >= self._timeout:
                raise KsefAuthenticationError(
                    "KSeF nie zakończył uwierzytelniania w oczekiwanym czasie.",
                    code=100,
                    retryable=True,
                )
            await self._sleep(self._poll_interval)
            waited += self._poll_interval
        tokens = await self._client.redeem_tokens(operation_token)
        log.info("ksef authenticated", extra={"reference": init.reference_number})
        return _Tokens(tokens.access_token, tokens.refresh_token)

    async def _refresh(self, tokens: _Tokens) -> _Tokens:
        refreshed = await self._client.refresh_access_token(tokens.refresh.token)
        return _Tokens(refreshed.access_token, tokens.refresh)

    async def access_token(self) -> str:
        """A valid access token: cached, refreshed or newly obtained."""
        async with self._lock:
            now = self._now()
            tokens = self._tokens
            if tokens is not None and tokens.access.valid_until - REFRESH_MARGIN > now:
                return tokens.access.token
            if tokens is not None and tokens.refresh.valid_until - REFRESH_MARGIN > now:
                try:
                    self._tokens = await self._refresh(tokens)
                    return self._tokens.access.token
                except KsefError as exc:
                    log.warning("ksef token refresh failed, authenticating again: %s", exc)
            self._tokens = await self._authenticate()
            return self._tokens.access.token

    def invalidate(self) -> None:
        """Forget the tokens (e.g. after a 401): the next call authenticates again."""
        self._tokens = None

    async def call_with_token[T](self, operation: Callable[[str], Awaitable[T]]) -> T:
        """Run ``operation(access_token)``; on 401 authenticate again and retry once."""
        try:
            return await operation(await self.access_token())
        except KsefUnauthorizedError:
            self.invalidate()
            return await operation(await self.access_token())
