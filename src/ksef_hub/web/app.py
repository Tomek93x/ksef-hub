"""FastAPI application: sessions, static files, routes, error pages."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from starlette.middleware.sessions import SessionMiddleware

from ksef_hub.config import Settings, get_settings
from ksef_hub.logging_setup import configure_logging
from ksef_hub.queue import connect
from ksef_hub.services.limits import RateLimiter
from ksef_hub.web import routes_invoices, routes_public
from ksef_hub.web.deps import LoginRequiredError
from ksef_hub.web.templating import STATIC_DIR

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
}


def create_app(settings: Settings | None = None, *, connect_services: bool = True) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_format)
        if connect_services:
            redis: Any = Redis.from_url(settings.redis_url)
            app.state.limiter = RateLimiter(redis)
            app.state.arq = await connect()
        yield
        if connect_services:
            await app.state.arq.aclose()
            await redis.aclose()

    app = FastAPI(title="KSeF Hub", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret.get_secret_value(),
        session_cookie="ksefhub_session",
        max_age=settings.guest_ttl_hours * 3600,
        same_site="lax",
        https_only=settings.session_https_only,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        if request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        return response

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(routes_public.router)
    app.include_router(routes_invoices.router)

    @app.exception_handler(LoginRequiredError)
    async def login_required(request: Request, _: LoginRequiredError) -> Response:
        if request.headers.get("HX-Request"):
            return Response(status_code=204, headers={"HX-Redirect": "/?expired=1"})
        return RedirectResponse("/?expired=1", status_code=303)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        message = exc.detail if isinstance(exc.detail, str) else "Wystąpił błąd."
        if request.headers.get("HX-Request"):
            # Shown as a toast by app.js; the page stays as it is.
            return PlainTextResponse(
                message, status_code=exc.status_code, headers={"HX-Reswap": "none"}
            )
        if not request.headers.get("accept", "").startswith("text/html") and exc.status_code < 500:
            return PlainTextResponse(message, status_code=exc.status_code)
        return error_page(request, exc.status_code, message)

    return app


def error_page(request: Request, status: int, message: str) -> HTMLResponse:
    titles = {
        403: "Brak dostępu",
        404: "Nie znaleziono",
        413: "Plik jest za duży",
        429: "Limit wersji demo",
    }
    from ksef_hub.web.pages import render

    user = getattr(request.state, "user", None)
    return render(
        request,
        "error.html",
        {"status": status, "title": titles.get(status, "Coś poszło nie tak"), "message": message},
        user=user,
        status_code=status,
    )
