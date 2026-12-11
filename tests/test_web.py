"""End-to-end through HTTP: demo login → upload sample → extraction → edit → validate → send
to the simulator → KSeF number, UPO; list filters, exports, limits, CSRF, security headers."""

import datetime as dt
import re
from collections.abc import AsyncIterator
from typing import Any

import fakeredis
import httpx
import pytest

from ksef_hub import worker
from ksef_hub.config import get_settings
from ksef_hub.db import get_sessionmaker
from ksef_hub.extraction.rules import RuleBasedExtractor
from ksef_hub.ksef.simulator import SimulatedKsef
from ksef_hub.models import Invoice
from ksef_hub.services.limits import RateLimiter
from ksef_hub.web.app import create_app

pytestmark = pytest.mark.usefixtures("db")


class Clock:
    def __init__(self) -> None:
        self.now = dt.datetime.now(dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


class InlinePool:
    """arq stand-in: runs jobs immediately (polls only when the test asks), dedups job ids."""

    def __init__(self, ctx: dict[str, Any]) -> None:
        self.ctx = ctx
        self.ids: set[str] = set()
        self.deferred: list[tuple[str, tuple[Any, ...]]] = []
        self.ctx["redis"] = self

    async def enqueue_job(self, name: str, *args: Any, _job_id: str, **kw: Any) -> object | None:
        if _job_id in self.ids:
            return None
        self.ids.add(_job_id)
        if name == "poll_invoice":
            self.deferred.append((name, args))
        else:
            await getattr(worker, name)(self.ctx, *args)
        return object()

    async def run_deferred(self) -> None:
        jobs, self.deferred = self.deferred, []
        for name, args in jobs:
            await getattr(worker, name)(self.ctx, *args)

    async def ping(self) -> bool:
        return True


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def pool(clock: Clock) -> InlinePool:
    settings = get_settings()
    return InlinePool(
        {
            "settings": settings,
            "gateway": SimulatedKsef(settings.ksef_nip, now=clock),
            "extractor": RuleBasedExtractor(),
            "sessionmaker": get_sessionmaker(),
            "job_try": 1,
        }
    )


@pytest.fixture
async def client(pool: InlinePool) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(connect_services=False)
    app.state.limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    app.state.arq = pool
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers={"accept": "text/html"}
    ) as http:
        yield http


def csrf(html: str) -> str:
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match
    return match.group(1)


async def login(client: httpx.AsyncClient) -> str:
    landing = await client.get("/")
    token = csrf(landing.text)
    response = await client.post("/demo", data={"csrf_token": token})
    assert response.status_code == 303 and response.headers["location"] == "/panel"
    return token


async def test_landing_and_public_pages(client: httpx.AsyncClient) -> None:
    response = await client.get("/")
    assert response.status_code == 200
    assert "Wypróbuj demo" in response.text
    assert "tylko dane testowe" in response.text.lower()
    assert 'data-ksef-mode="simulator"' in response.text  # simulator clearly marked
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    for path in ("/prywatnosc", "/firmy-demo", "/healthz"):
        assert (await client.get(path)).status_code == 200
    assert (await client.get("/readyz")).json()["status"] == "ok"


async def test_pages_require_login(client: httpx.AsyncClient) -> None:
    response = await client.get("/panel")
    assert response.status_code == 303 and response.headers["location"] == "/?expired=1"
    htmx = await client.get("/faktury", headers={"HX-Request": "true"})
    assert htmx.headers["HX-Redirect"] == "/?expired=1"


async def test_post_without_csrf_is_rejected(client: httpx.AsyncClient) -> None:
    await client.get("/")
    assert (await client.post("/demo", data={})).status_code == 403
    assert (await client.post("/demo", data={"csrf_token": "x"})).status_code == 403


async def test_full_flow_through_the_ui(
    client: httpx.AsyncClient, pool: InlinePool, clock: Clock
) -> None:
    token = await login(client)
    dashboard = await client.get("/panel")
    assert dashboard.status_code == 200
    assert "Sprzedaż i zakupy netto" in dashboard.text and '<svg class="chart' in dashboard.text
    assert "Tryb symulatora KSeF" in dashboard.text

    # Upload the sample with mistakes: extraction runs, validation flags the errors.
    response = await client.post("/faktury/przyklad/z-bledami", data={"csrf_token": token})
    assert response.status_code == 303
    url = response.headers["location"]
    page = await client.get(url)
    assert "conf-dot-low" in page.text  # invalid NIP read with low confidence
    assert "Niepoprawny NIP" in page.text or "suma kontrolna" in page.text.lower()

    # Fix the fields in the form and validate.
    fields = dict(re.findall(r'name="([a-z_0-9.]+)" (?:type="[a-z]+" )?value="([^"]*)"', page.text))
    # Like a browser: unchecked "delete line" boxes and the row template are not sent.
    fields = {
        k: v
        for k, v in fields.items()
        if k != "csrf_token" and not k.endswith(".delete") and "__i__" not in k
    }
    selects = re.findall(
        r'<select[^>]*name="([^"]+)"[^>]*>.*?<option value="([^"]*)" selected', page.text, re.S
    )
    fields.update(dict(selects))
    fields["buyer.nip"] = "7740001454"
    net, vat = float(fields["total_net"]), float(fields["total_vat"])
    fields["total_gross"] = f"{net + vat:.2f}".replace(".", ",")  # Polish notation accepted
    response = await client.post(url, data={**fields, "csrf_token": token, "action": "validate"})
    assert response.status_code == 303
    page = await client.get(url)
    assert "Faktura zwalidowana" in page.text
    assert "Wyślij do KSeF" in page.text and "Podgląd XML FA(3)" in page.text
    xml = await client.get(f"{url}/xml")
    assert xml.status_code == 200 and b"<Faktura" in xml.content

    # Send twice: queued once, sent once.
    assert (await client.post(f"{url}/wyslij", data={"csrf_token": token})).status_code == 303
    again = await client.post(f"{url}/wyslij", data={"csrf_token": token})
    assert again.status_code == 303
    page = await client.get(url)
    assert "nie wysyłam drugi raz" in page.text
    assert page.text.count("Wysłano do KSeF") == 1  # one submission in the audit log
    assert "KSeF przetwarza fakturę" in page.text and 'hx-trigger="every 2s"' in page.text

    clock.now += dt.timedelta(seconds=10)
    await pool.run_deferred()
    page = await client.get(url)
    assert "Faktura przyjęta przez KSeF" in page.text
    assert (await client.get(f"{url}/upo")).status_code == 200
    pdf = await client.get(f"{url}/pdf")
    assert pdf.content.startswith(b"%PDF")

    # Edits are refused once in KSeF.
    response = await client.post(url, data={**fields, "csrf_token": token, "action": "save"})
    assert response.status_code == 409


async def test_state_poll_refreshes_when_something_changed(client: httpx.AsyncClient) -> None:
    token = await login(client)
    response = await client.post("/faktury/pusta", data={"csrf_token": token})
    url = response.headers["location"]
    unchanged = await client.get(f"{url}/stan", params={"v": "draft:None:None"})
    assert unchanged.status_code == 204 and "HX-Refresh" not in unchanged.headers
    changed = await client.get(f"{url}/stan", params={"v": "old"})
    assert changed.headers["HX-Refresh"] == "true"


async def test_list_filters_and_exports(client: httpx.AsyncClient) -> None:
    token = await login(client)
    await client.post("/panel/synchronizuj", data={"csrf_token": token})
    everything = await client.get("/faktury")
    assert everything.status_code == 200 and "faktur" in everything.text
    purchases = await client.get("/faktury", params={"direction": "purchase"})
    assert "↙ zakup" in purchases.text and "↗ sprzedaż" not in purchases.text
    drafts = await client.get("/faktury", params={"status": "draft", "direction": "sale"})
    assert "↗ sprzedaż" in drafts.text
    nothing = await client.get("/faktury", params={"q": "nie-ma-takiej"})
    assert "Brak faktur dla tych filtrów" in nothing.text
    csv = await client.get("/faktury/eksport.csv", params={"direction": "purchase"})
    assert csv.headers["content-type"].startswith("text/csv")
    lines = csv.text.strip().splitlines()
    assert lines[0].lstrip("﻿").startswith("numer;data_wystawienia") and len(lines) > 1
    assert all(";Zakup;" in line for line in lines[1:])
    pdf = await client.get("/faktury/eksport.pdf")
    assert pdf.content.startswith(b"%PDF")


async def test_upload_validation_and_limits(client: httpx.AsyncClient) -> None:
    token = await login(client)
    bad = await client.post(
        "/faktury/upload",
        data={"csrf_token": token},
        files={"file": ("notatka.txt", b"hello", "text/plain")},
    )
    assert bad.status_code == 415
    limit = get_settings().uploads_per_ip_day
    for _ in range(limit):  # the rejected upload above did not count
        response = await client.post("/faktury/przyklad/poprawna", data={"csrf_token": token})
        assert response.status_code == 303
    blocked = await client.post("/faktury/przyklad/poprawna", data={"csrf_token": token})
    assert blocked.status_code == 429 and "Limit wersji demo" in blocked.text


async def test_logout_deletes_guest_data(client: httpx.AsyncClient) -> None:
    token = await login(client)
    assert (await client.post("/wyloguj", data={"csrf_token": token})).status_code == 303
    assert (await client.get("/panel")).status_code == 303
    from sqlalchemy import func, select

    from ksef_hub.models import Invoice, User

    async with get_sessionmaker()() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0
        assert await session.scalar(select(func.count()).select_from(Invoice)) == 0


async def test_other_users_invoices_are_not_visible(
    client: httpx.AsyncClient, pool: InlinePool
) -> None:
    token = await login(client)
    response = await client.post("/faktury/pusta", data={"csrf_token": token})
    url = response.headers["location"]
    app = create_app(connect_services=False)
    app.state.limiter = RateLimiter(fakeredis.FakeAsyncRedis())
    app.state.arq = pool
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as other:
        await login(other)
        assert (await other.get(url)).status_code == 404
        assert (await other.get(f"{url}/pdf")).status_code == 404


async def test_fields_without_a_confidence_score_say_so(client: httpx.AsyncClient) -> None:
    """Gemini sometimes scores only some fields: a filled field without a score shows
    "brak oceny" instead of an empty spot; an empty required field still shows "brak"."""
    token = await login(client)
    response = await client.post("/faktury/przyklad/poprawna", data={"csrf_token": token})
    url = response.headers["location"]
    invoice_id = int(url.rsplit("/", 1)[1])
    async with get_sessionmaker()() as session:
        invoice = await session.get(Invoice, invoice_id)
        assert invoice and invoice.confidence.get("number") is not None
        unscored = {"number", "payment_method", "lines.0.name"}
        invoice.confidence = {k: v for k, v in invoice.confidence.items() if k not in unscored}
        invoice.data = {**invoice.data, "payment_method": "6", "place_of_issue": None}
        await session.commit()

    page = (await client.get(url)).text
    label = re.search(r'<label class="label" for="f-number">.*?</label>', page, re.S)
    assert label and "brak oceny" in label.group(0) and "%" not in label.group(0)
    payment = re.search(r'<label class="label" for="f-payment_method">.*?</label>', page, re.S)
    assert payment and "brak oceny" in payment.group(0)
    line_name = re.search(r'<input name="lines\.0\.name"[^>]*>', page)
    assert line_name and "data-unrated" in line_name.group(0)
    assert "data-unrated" not in re.search(r'<input name="lines\.0\.net"[^>]*>', page).group(0)  # type: ignore[union-attr]
    # Scored fields keep their percentage; an empty optional field gets no badge.
    issue = re.search(r'<label class="label" for="f-issue_date">.*?</label>', page, re.S)
    assert issue and "%" in issue.group(0) and "brak" not in issue.group(0)
    place = re.search(r'<label class="label" for="f-place_of_issue">.*?</label>', page, re.S)
    assert place and "brak" not in place.group(0)
