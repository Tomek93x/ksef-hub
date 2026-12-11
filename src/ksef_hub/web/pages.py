"""Rendering helper: every page gets the user, settings, CSRF token and KSeF mode."""

from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse

from ksef_hub.config import Settings
from ksef_hub.demo.companies import DEMO_COMPANY
from ksef_hub.models import User
from ksef_hub.web.deps import csrf_token
from ksef_hub.web.templating import templates


def render(
    request: Request,
    template: str,
    context: dict[str, Any] | None = None,
    *,
    user: User | None = None,
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> HTMLResponse:
    settings: Settings = request.app.state.settings
    base = {
        "user": user,
        "settings": settings,
        "csrf_token": csrf_token(request),
        "ksef_mode": settings.effective_ksef_mode,
        "gemini": settings.llm_provider == "gemini" and settings.gemini_api_key is not None,
        "own_nip": settings.ksef_nip,
        "company_name": DEMO_COMPANY.name,
        "path": request.url.path,
        "htmx": bool(request.headers.get("HX-Request")),
        "flashes": request.session.pop("flash", []),
    }
    return templates.TemplateResponse(
        request, template, {**base, **(context or {})}, status_code=status_code, headers=headers
    )


def flash(request: Request, message: str, kind: str = "info") -> None:
    """A message shown once on the next page (after a redirect)."""
    # Reassign (not append): the session is saved only when a key is set.
    request.session["flash"] = [
        *request.session.get("flash", []),
        {"message": message, "kind": kind},
    ]
