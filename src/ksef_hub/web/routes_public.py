"""Landing page, one-click demo login, logout, privacy page and health checks."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import text

from ksef_hub.demo.companies import CUSTOMERS, DEMO_COMPANY, SUPPLIERS
from ksef_hub.ksef.simulator import SimulatedKsef
from ksef_hub.models import User
from ksef_hub.queue import enqueue_purchase_sync
from ksef_hub.services import guests, invoices
from ksef_hub.services.limits import Limit
from ksef_hub.web.deps import (
    DbSession,
    OptionalUser,
    SettingsDep,
    client_ip,
    enforce,
    verify_csrf,
)
from ksef_hub.web.pages import render

router = APIRouter()


@router.get("/")
async def landing(request: Request, user: OptionalUser) -> Response:
    return render(
        request,
        "landing.html",
        {"expired": request.query_params.get("expired") == "1"},
        user=user,
    )


@router.get("/prywatnosc")
async def privacy(request: Request, user: OptionalUser) -> Response:
    return render(request, "privacy.html", user=user)


@router.get("/firmy-demo")
async def demo_companies(request: Request, user: OptionalUser) -> Response:
    return render(
        request,
        "companies.html",
        {"company": DEMO_COMPANY, "customers": CUSTOMERS, "suppliers": SUPPLIERS},
        user=user,
    )


@router.post("/demo", dependencies=[Depends(verify_csrf)])
async def demo_login(
    request: Request, db: DbSession, settings: SettingsDep, user: OptionalUser
) -> Response:
    if user is None:
        await enforce(
            request,
            Limit("guest_login", settings.guest_logins_per_ip_hour, 3600),
            client_ip(request),
        )
        user = await guests.create_guest(
            db, own_nip=settings.ksef_nip, ttl_hours=settings.guest_ttl_hours
        )
        await db.commit()
        csrf = request.session.get("csrf")
        request.session.clear()
        request.session.update({"user_id": user.id, "csrf": csrf})
        # Purchase invoices addressed to the demo company. The simulator answers in-process,
        # so they are there on the first page; the real TEST API is queried in the background.
        if settings.effective_ksef_mode == "simulator":
            simulator = SimulatedKsef(settings.ksef_nip)
            await invoices.sync_purchases(db, user.id, simulator)
            await db.commit()
        else:
            await enqueue_purchase_sync(request.app.state.arq, user.id)
    return RedirectResponse("/panel", status_code=303)


@router.post("/wyloguj", dependencies=[Depends(verify_csrf)])
async def logout(request: Request, db: DbSession, user: OptionalUser) -> Response:
    if user is not None and user.is_guest:
        # Guests leave no trace: their invoices, files and events go too (ON DELETE CASCADE).
        await db.delete(await db.get(User, user.id))
        await db.commit()
    request.session.clear()
    return RedirectResponse("/", status_code=303)


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request, db: DbSession) -> Response:
    checks: dict[str, str] = {}
    try:
        await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = type(exc).__name__
    try:
        await request.app.state.arq.ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = type(exc).__name__
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ok" if ok else "degraded", **checks}, 200 if ok else 503)
