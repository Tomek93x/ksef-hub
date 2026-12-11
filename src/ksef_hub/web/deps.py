"""Request dependencies: database session, the signed-in (guest) user, CSRF and limits."""

import hmac
import secrets
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.config import Settings, get_settings
from ksef_hub.db import get_sessionmaker
from ksef_hub.models import User, utcnow
from ksef_hub.services.limits import Limit, LimitExceededError, RateLimiter

CSRF_HEADER = "X-CSRF-Token"
CSRF_FIELD = "csrf_token"


async def get_db() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


class LoginRequiredError(Exception):
    """Raised for pages that need a (demo) user; the app redirects to the landing page."""


def client_ip(request: Request) -> str:
    """The client address; behind Traefik the first X-Forwarded-For hop is the client."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def optional_user(request: Request, db: DbSession) -> User | None:
    user_id = request.session.get("user_id")
    if not isinstance(user_id, int):
        return None
    user = await db.get(User, user_id)
    if user is None or (user.expires_at is not None and user.expires_at < utcnow()):
        request.session.clear()
        return None
    request.state.user = user  # for error pages
    return user


async def current_user(user: Annotated[User | None, Depends(optional_user)]) -> User:
    if user is None:
        raise LoginRequiredError
    return user


CurrentUser = Annotated[User, Depends(current_user)]
OptionalUser = Annotated[User | None, Depends(optional_user)]


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not isinstance(token, str):
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def verify_csrf(request: Request) -> None:
    """POST forms carry the token as a field, HTMX requests as a header (set in base.html)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    expected = request.session.get("csrf")
    sent = request.headers.get(CSRF_HEADER)
    if sent is None:
        content_type = request.headers.get("content-type", "")
        if content_type.startswith(("application/x-www-form-urlencoded", "multipart/form-data")):
            form = await request.form()
            value = form.get(CSRF_FIELD)
            sent = value if isinstance(value, str) else None
    if not isinstance(expected, str) or not sent or not hmac.compare_digest(expected, sent):
        raise HTTPException(403, "Sesja wygasła lub niepoprawny token formularza. Odśwież stronę.")


def limiter(request: Request) -> RateLimiter:
    limiter_: RateLimiter = request.app.state.limiter
    return limiter_


async def enforce(request: Request, limit: Limit, key: str) -> None:
    try:
        await limiter(request).check(limit, key)
    except LimitExceededError as exc:
        raise HTTPException(429, str(exc)) from exc


def arq_pool(request: Request) -> Any:
    return request.app.state.arq
