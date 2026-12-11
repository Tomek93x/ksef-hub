"""Low-level async client of the KSeF 2.0 REST API (TEST environment only).

One method per endpoint the application uses. Every request goes through :meth:`_request`:
client-side rate limiting, ``X-Error-Format: problem-details``, retries with exponential backoff
and jitter for transient failures (network errors, 5xx, documented transient codes) and
``Retry-After`` for 429. Non-retryable failures raise a mapped :class:`KsefError`.

Tokens are passed per call and never logged.
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from ksef_hub.ksef import models
from ksef_hub.ksef.errors import KsefError, KsefRateLimitError, KsefServerError, error_from_response
from ksef_hub.ksef.ratelimit import DEFAULT_LIMITS, SlidingWindowLimiter

log = logging.getLogger(__name__)

TEST_BASE_URL = "https://api-test.ksef.mf.gov.pl/v2"
ALLOWED_HOSTS = {"api-test.ksef.mf.gov.pl"}
USER_AGENT = "KSeF-Hub/0.1 (portfolio project; KSeF TEST environment)"

M = TypeVar("M", bound=BaseModel)
Sleep = Callable[[float], Awaitable[None]]


def ensure_test_environment(base_url: str) -> str:
    """Refuse any host but the TEST environment: this project never talks to DEMO or PROD."""
    host = urlsplit(base_url).hostname
    if host not in ALLOWED_HOSTS:
        raise ValueError(f"Only the KSeF TEST environment is allowed, got host {host!r}")
    return base_url.rstrip("/")


class KsefClient:
    def __init__(
        self,
        base_url: str = TEST_BASE_URL,
        *,
        http: httpx.AsyncClient | None = None,
        limiter: SlidingWindowLimiter | None = None,
        max_attempts: int = 5,
        backoff_base: float = 0.5,
        backoff_max: float = 30.0,
        timeout: float = 30.0,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
        allow_any_host: bool = False,
    ) -> None:
        self.base_url = (
            base_url.rstrip("/") if allow_any_host else ensure_test_environment(base_url)
        )
        self._http = http or httpx.AsyncClient(timeout=timeout)
        self._owns_http = http is None
        self._limiter = limiter or SlidingWindowLimiter(DEFAULT_LIMITS)
        self._max_attempts = max_attempts
        self._backoff_base = backoff_base
        self._backoff_max = backoff_max
        self._sleep = sleep
        self._rng = rng or random.Random()

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "KsefClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # --- transport -------------------------------------------------------------------------

    def _backoff(self, attempt: int) -> float:
        delay = min(self._backoff_max, self._backoff_base * 2 ** (attempt - 1))
        return float(delay * (0.5 + self._rng.random() / 2))  # "equal jitter"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        json: Any = None,
        content: bytes | None = None,
        content_type: str | None = None,
        params: dict[str, Any] | None = None,
        accept: str = "application/json",
    ) -> httpx.Response:
        headers = {
            "Accept": accept,
            "User-Agent": USER_AGENT,
            "X-Error-Format": "problem-details",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if content_type:
            headers["Content-Type"] = content_type
        url = f"{self.base_url}{path}"
        last_error: KsefError | None = None
        for attempt in range(1, self._max_attempts + 1):
            await self._limiter.acquire()
            try:
                response = await self._http.request(
                    method, url, headers=headers, json=json, content=content, params=params
                )
            except httpx.TransportError as exc:
                last_error = KsefServerError(
                    f"Brak połączenia z KSeF ({type(exc).__name__}).", retryable=True
                )
            else:
                if response.is_success:
                    return response
                last_error = error_from_response(response)
            log.warning(
                "ksef request failed",
                extra={
                    "method": method,
                    "path": path,
                    "attempt": attempt,
                    "status": last_error.status_code,
                    "code": last_error.code,
                    "retryable": last_error.retryable,
                },
            )
            if not last_error.retryable or attempt == self._max_attempts:
                raise last_error
            delay = self._backoff(attempt)
            if isinstance(last_error, KsefRateLimitError) and last_error.retry_after is not None:
                delay = min(max(delay, last_error.retry_after), 300.0)
            await self._sleep(delay)
        raise AssertionError("unreachable") from last_error

    async def _json(self, model: type[M], method: str, path: str, **kwargs: Any) -> M:
        response = await self._request(method, path, **kwargs)
        return model.model_validate(response.json())

    # --- security and authentication ------------------------------------------------------

    async def public_key_certificates(self) -> list[models.PublicKeyCertificate]:
        response = await self._request("GET", "/security/public-key-certificates")
        return [models.PublicKeyCertificate.model_validate(item) for item in response.json()]

    async def auth_challenge(self) -> models.Challenge:
        return await self._json(models.Challenge, "POST", "/auth/challenge")

    async def auth_xades(self, signed_xml: bytes) -> models.AuthInit:
        return await self._json(
            models.AuthInit,
            "POST",
            "/auth/xades-signature",
            content=signed_xml,
            content_type="application/xml",
        )

    async def auth_status(
        self, reference_number: str, authentication_token: str
    ) -> models.AuthStatus:
        return await self._json(
            models.AuthStatus, "GET", f"/auth/rev2/{reference_number}", token=authentication_token
        )

    async def redeem_tokens(self, authentication_token: str) -> models.AuthTokens:
        return await self._json(
            models.AuthTokens, "POST", "/auth/token/redeem", token=authentication_token
        )

    async def refresh_access_token(self, refresh_token: str) -> models.RefreshedToken:
        return await self._json(
            models.RefreshedToken, "POST", "/auth/token/refresh", token=refresh_token
        )

    # --- interactive session ---------------------------------------------------------------

    async def open_online_session(
        self, access_token: str, encryption: dict[str, str]
    ) -> models.OpenSession:
        body = {
            "formCode": {"systemCode": "FA (3)", "schemaVersion": "1-0E", "value": "FA"},
            "encryption": encryption,
        }
        return await self._json(
            models.OpenSession, "POST", "/sessions/online", token=access_token, json=body
        )

    async def send_invoice(
        self, access_token: str, session_ref: str, body: dict[str, Any]
    ) -> models.SentInvoice:
        return await self._json(
            models.SentInvoice,
            "POST",
            f"/sessions/online/{session_ref}/invoices",
            token=access_token,
            json=body,
        )

    async def close_online_session(self, access_token: str, session_ref: str) -> None:
        await self._request("POST", f"/sessions/online/{session_ref}/close", token=access_token)

    async def session_status(self, access_token: str, session_ref: str) -> models.SessionStatus:
        return await self._json(
            models.SessionStatus, "GET", f"/sessions/{session_ref}", token=access_token
        )

    async def invoice_status(
        self, access_token: str, session_ref: str, invoice_ref: str
    ) -> models.InvoiceStatus:
        return await self._json(
            models.InvoiceStatus,
            "GET",
            f"/sessions/{session_ref}/invoices/{invoice_ref}",
            token=access_token,
        )

    async def invoice_upo(self, access_token: str, session_ref: str, invoice_ref: str) -> bytes:
        response = await self._request(
            "GET",
            f"/sessions/{session_ref}/invoices/{invoice_ref}/upo",
            token=access_token,
            accept="application/xml",
        )
        return response.content

    # --- downloading invoices --------------------------------------------------------------

    async def query_invoice_metadata(
        self,
        access_token: str,
        filters: dict[str, Any],
        *,
        page_size: int = 100,
        page_offset: int = 0,
    ) -> models.InvoiceMetadataPage:
        return await self._json(
            models.InvoiceMetadataPage,
            "POST",
            "/invoices/query/metadata",
            token=access_token,
            json=filters,
            params={"pageSize": page_size, "pageOffset": page_offset, "sortOrder": "Asc"},
        )

    async def get_invoice(self, access_token: str, ksef_number: str) -> bytes:
        response = await self._request(
            "GET", f"/invoices/ksef/{ksef_number}", token=access_token, accept="application/xml"
        )
        return response.content
