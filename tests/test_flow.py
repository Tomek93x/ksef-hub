"""End-to-end flow on a real Postgres: upload → extraction → validation → FA(3) → queue →
send to the simulator → KSeF number + UPO; idempotency, purchase sync and guest cleanup."""

import datetime as dt
import hashlib
from typing import Any

import pytest
from sqlalchemy import func, select

from ksef_hub.config import get_settings
from ksef_hub.db import get_sessionmaker
from ksef_hub.demo.samples import sample_file
from ksef_hub.extraction.rules import RuleBasedExtractor
from ksef_hub.fa3.parser import parse_fa3
from ksef_hub.ksef.simulator import SimulatedKsef
from ksef_hub.models import Direction, Event, Invoice, InvoiceStatus, UploadedFile, User
from ksef_hub.services import guests
from ksef_hub.services import invoices as service
from ksef_hub.services.invoices import InvoiceStateError
from ksef_hub.worker import (
    cleanup_guests,
    extract_invoice,
    poll_invoice,
    send_invoice,
    sync_purchases,
)

pytestmark = pytest.mark.usefixtures("db")


class FakePool:
    """Stands in for the arq pool: records jobs, deduplicates by job id like arq does."""

    def __init__(self) -> None:
        self.jobs: dict[str, tuple[str, tuple[Any, ...]]] = {}

    async def enqueue_job(self, name: str, *args: Any, _job_id: str, **_: Any) -> object | None:
        if _job_id in self.jobs:
            return None
        self.jobs[_job_id] = (name, args)
        return object()


class Clock:
    def __init__(self) -> None:
        self.now = dt.datetime.now(dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def ctx(clock: Clock) -> dict[str, Any]:
    settings = get_settings()
    return {
        "settings": settings,
        "gateway": SimulatedKsef(settings.ksef_nip, now=clock),
        "extractor": RuleBasedExtractor(),
        "sessionmaker": get_sessionmaker(),
        "redis": FakePool(),
        "job_try": 1,
    }


async def make_user() -> int:
    async with get_sessionmaker()() as session:
        user = User(display_name="Test", is_guest=True)
        session.add(user)
        await session.commit()
        return user.id


async def upload(user_id: int, slug: str) -> int:
    meta, content = sample_file(slug)
    async with get_sessionmaker()() as session:
        file = UploadedFile(
            user_id=user_id,
            filename=meta.filename,
            content_type=meta.content_type,
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
            content=content,
        )
        session.add(file)
        await session.flush()
        invoice = Invoice(
            user_id=user_id, file_id=file.id, source="upload", confidence={}, send_attempts=0
        )
        session.add(invoice)
        await session.commit()
        return invoice.id


async def get(invoice_id: int) -> Invoice:
    async with get_sessionmaker()() as session:
        invoice = await session.get(Invoice, invoice_id)
        assert invoice is not None
        return invoice


async def validate(invoice_id: int) -> list[str]:
    own = get_settings().ksef_nip
    async with get_sessionmaker()() as session:
        invoice = await session.get(Invoice, invoice_id)
        assert invoice is not None
        issues = service.validate_and_build(session, invoice, own)
        await session.commit()
        return [i.code for i in issues if i.severity == "error"]


async def queue(invoice_id: int) -> bool:
    async with get_sessionmaker()() as session:
        invoice = await session.get(Invoice, invoice_id)
        assert invoice is not None
        queued = await service.queue_for_sending(session, invoice)
        await session.commit()
        return queued


async def kinds(invoice_id: int) -> list[str]:
    async with get_sessionmaker()() as session:
        rows = await session.scalars(
            select(Event.kind).where(Event.invoice_id == invoice_id).order_by(Event.id)
        )
        return list(rows)


async def test_upload_extract_validate_send_accept(ctx: dict[str, Any], clock: Clock) -> None:
    user = await make_user()
    invoice_id = await upload(user, "poprawna")

    assert await extract_invoice(ctx, invoice_id) == "ok"
    invoice = await get(invoice_id)
    assert invoice.number and invoice.total_gross and invoice.direction == Direction.SALE
    assert invoice.confidence["seller.nip"] > 0.9

    assert await validate(invoice_id) == []
    invoice = await get(invoice_id)
    assert invoice.status == InvoiceStatus.VALIDATED and invoice.xml and invoice.xml_sha256

    assert await queue(invoice_id)
    assert not await queue(invoice_id)  # double click: queued once
    assert await send_invoice(ctx, invoice_id) == "sent"
    assert await send_invoice(ctx, invoice_id) == "skipped"  # repeated job: no second send
    assert (await get(invoice_id)).send_attempts == 1

    assert await poll_invoice(ctx, invoice_id, 1) == "pending"
    assert any(j[0] == "poll_invoice" for j in ctx["redis"].jobs.values())
    clock.now += dt.timedelta(seconds=10)
    assert await poll_invoice(ctx, invoice_id, 2) == "accepted"

    invoice = await get(invoice_id)
    assert invoice.status == InvoiceStatus.ACCEPTED
    assert invoice.ksef_number and invoice.ksef_number.startswith(get_settings().ksef_nip)
    assert invoice.upo_xml and "SYMULATOR" in invoice.upo_xml
    assert await kinds(invoice_id) == ["extracted", "validated", "queued", "submitted", "accepted"]
    assert parse_fa3(invoice.xml.encode()).total_gross == invoice.total_gross  # type: ignore[union-attr]


async def test_invoice_with_errors_stays_draft_until_corrected(ctx: dict[str, Any]) -> None:
    user = await make_user()
    invoice_id = await upload(user, "z-bledami")
    await extract_invoice(ctx, invoice_id)
    assert {"nip_checksum", "total_gross_mismatch"} <= set(await validate(invoice_id))
    invoice = await get(invoice_id)
    assert invoice.status == InvoiceStatus.DRAFT and invoice.xml is None
    with pytest.raises(InvoiceStateError):  # never queued without validation
        async with get_sessionmaker()() as session:
            row = await session.get(Invoice, invoice_id)
            assert row is not None
            if not await service.queue_for_sending(session, row):
                raise InvoiceStateError("not validated")

    data = service.load_data(invoice)
    data.buyer.nip = "7740001454"
    data.total_gross = data.total_net + data.total_vat  # type: ignore[operator]
    async with get_sessionmaker()() as session:
        row = await session.get(Invoice, invoice_id)
        assert row is not None
        changed = service.update_data(session, row, data)
        await session.commit()
    assert set(changed) == {"buyer.nip", "total_gross"}
    assert await validate(invoice_id) == []
    invoice = await get(invoice_id)
    assert invoice.confidence["buyer.nip"] == 1.0  # human-confirmed


async def test_same_number_cannot_be_queued_twice(ctx: dict[str, Any]) -> None:
    user = await make_user()
    first, second = await upload(user, "poprawna"), await upload(user, "poprawna")
    for invoice_id in (first, second):
        await extract_invoice(ctx, invoice_id)
        assert await validate(invoice_id) == []
    assert await queue(first)
    with pytest.raises(InvoiceStateError, match="duplikat"):
        await queue(second)


async def test_sent_invoice_cannot_be_edited(ctx: dict[str, Any]) -> None:
    user = await make_user()
    invoice_id = await upload(user, "poprawna")
    await extract_invoice(ctx, invoice_id)
    await validate(invoice_id)
    await queue(invoice_id)
    async with get_sessionmaker()() as session:
        row = await session.get(Invoice, invoice_id)
        assert row is not None
        with pytest.raises(InvoiceStateError):
            service.update_data(session, row, service.load_data(row))


async def test_rejection_by_ksef_is_recorded(ctx: dict[str, Any], clock: Clock) -> None:
    user = await make_user()
    invoice_id = await upload(user, "poprawna")
    await extract_invoice(ctx, invoice_id)
    await validate(invoice_id)
    ctx["gateway"] = SimulatedKsef("5260250274", now=clock)  # another company's context
    await queue(invoice_id)
    await send_invoice(ctx, invoice_id)
    clock.now += dt.timedelta(seconds=10)
    assert await poll_invoice(ctx, invoice_id, 1) == "rejected"
    invoice = await get(invoice_id)
    assert invoice.status == InvoiceStatus.REJECTED and invoice.ksef_status_code == 410
    assert invoice.ksef_message


async def test_scan_without_ocr_or_gemini_fails_gracefully(
    ctx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from ksef_hub.extraction import text as text_module

    monkeypatch.setattr(text_module, "ocr_available", lambda: False)
    user = await make_user()
    invoice_id = await upload(user, "skan")
    assert await extract_invoice(ctx, invoice_id) == "failed"
    assert await kinds(invoice_id) == ["extraction_failed"]
    assert (await get(invoice_id)).extraction_model == "failed"


async def test_purchase_sync_imports_once(ctx: dict[str, Any]) -> None:
    user = await make_user()
    imported = await sync_purchases(ctx, user)
    assert imported > 0
    assert await sync_purchases(ctx, user) == 0
    async with get_sessionmaker()() as session:
        rows = list(await session.scalars(select(Invoice).where(Invoice.user_id == user)))
    assert len(rows) == imported
    assert all(
        r.direction == Direction.PURCHASE and r.status == InvoiceStatus.ACCEPTED for r in rows
    )
    assert all(r.buyer_nip == get_settings().ksef_nip and r.total_gross for r in rows)


async def test_guest_seed_and_cleanup(ctx: dict[str, Any]) -> None:
    own = get_settings().ksef_nip
    async with get_sessionmaker()() as session:
        guest = await guests.create_guest(session, own_nip=own, ttl_hours=24)
        await session.commit()
        guest_id = guest.id
    async with get_sessionmaker()() as session:
        statuses = list(
            await session.scalars(select(Invoice.status).where(Invoice.user_id == guest_id))
        )
    assert statuses.count(InvoiceStatus.ACCEPTED) >= 12
    assert InvoiceStatus.DRAFT in statuses and InvoiceStatus.VALIDATED in statuses

    assert await cleanup_guests(ctx) == 0
    async with get_sessionmaker()() as session:
        user = await session.get(User, guest_id)
        assert user is not None
        user.expires_at = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=1)
        await session.commit()
    assert await cleanup_guests(ctx) == 1
    async with get_sessionmaker()() as session:
        left = await session.scalar(select(func.count()).select_from(Invoice))
    assert left == 0
