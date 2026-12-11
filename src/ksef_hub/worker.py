"""arq worker: extraction, sending to KSeF, polling the result, purchase sync, guest cleanup.

Run: ``arq ksef_hub.worker.WorkerSettings``. Every task loads the invoice again and checks its
status first, so a repeated or late job is harmless.
"""

import asyncio
import datetime as dt
import logging
from typing import Any, ClassVar

from arq import Retry, cron
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.config import get_settings
from ksef_hub.db import get_sessionmaker
from ksef_hub.extraction.base import ExtractionError
from ksef_hub.extraction.factory import make_extractor
from ksef_hub.extraction.text import UnsupportedFileError, extract_text
from ksef_hub.fa3.parser import Fa3ParseError, parse_fa3
from ksef_hub.ksef.errors import KsefError
from ksef_hub.ksef.factory import make_gateway
from ksef_hub.ksef.gateway import KsefGateway, OutcomeState
from ksef_hub.logging_setup import configure_logging
from ksef_hub.models import Invoice, InvoiceStatus, UploadedFile
from ksef_hub.queue import enqueue_poll, redis_settings
from ksef_hub.services import events, guests
from ksef_hub.services import invoices as service

log = logging.getLogger(__name__)
SEND_MAX_TRIES = 5
SYNC_DAYS = 90


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_format)
    ctx["settings"] = settings
    ctx["gateway"] = make_gateway(settings)
    ctx["extractor"] = make_extractor(settings)
    ctx["sessionmaker"] = get_sessionmaker()


async def shutdown(ctx: dict[str, Any]) -> None:
    gateway: KsefGateway = ctx["gateway"]
    await gateway.aclose()


async def _invoice(session: AsyncSession, invoice_id: int) -> Invoice | None:
    return await session.get(Invoice, invoice_id, with_for_update=True)


async def extract_invoice(ctx: dict[str, Any], invoice_id: int) -> str:
    settings = ctx["settings"]
    async with ctx["sessionmaker"]() as session:
        invoice = await _invoice(session, invoice_id)
        if invoice is None or invoice.file_id is None or invoice.extraction_model:
            return "skipped"
        upload = await session.get(UploadedFile, invoice.file_id)
        assert upload is not None
        try:
            source = await asyncio.to_thread(
                extract_text, upload.content, language=settings.ocr_language
            )
            result = await ctx["extractor"].extract(source)
        except (ExtractionError, UnsupportedFileError) as exc:
            if isinstance(exc, ExtractionError) and exc.retryable and ctx.get("job_try", 1) < 3:
                raise Retry(defer=10) from exc
            invoice.extraction_model = "failed"
            events.record(
                session,
                user_id=invoice.user_id,
                invoice_id=invoice.id,
                actor="worker",
                kind="extraction_failed",
                message=f"Nie udało się odczytać dokumentu: {exc}. Uzupełnij pola ręcznie.",
            )
            await session.commit()
            return "failed"
        service.apply_extraction(session, invoice, result, settings.ksef_nip, source.method)
        await session.commit()
        return "ok"


async def send_invoice(ctx: dict[str, Any], invoice_id: int) -> str:
    settings = ctx["settings"]
    async with ctx["sessionmaker"]() as session:
        invoice = await _invoice(session, invoice_id)
        if invoice is None:
            return "missing"
        try:
            sent = await service.submit(session, invoice, ctx["gateway"])
        except KsefError as exc:
            if exc.retryable and ctx.get("job_try", 1) < SEND_MAX_TRIES:
                await session.rollback()
                raise Retry(defer=ctx.get("job_try", 1) * 15) from exc
            invoice.status = InvoiceStatus.REJECTED
            invoice.ksef_message = str(exc)
            events.record(
                session,
                user_id=invoice.user_id,
                invoice_id=invoice.id,
                actor="worker",
                kind="send_failed",
                message=f"Nie udało się wysłać do KSeF: {exc}",
                data={"code": exc.code, "status": exc.status_code},
            )
            await session.commit()
            return "failed"
        await session.commit()
        if sent:
            await enqueue_poll(
                ctx["redis"], invoice_id, 1, settings.ksef_poll_seconds, invoice.send_attempts
            )
        return "sent" if sent else "skipped"


async def poll_invoice(
    ctx: dict[str, Any], invoice_id: int, attempt: int, send_attempt: int = 0
) -> str:
    settings = ctx["settings"]
    gateway: KsefGateway = ctx["gateway"]
    async with ctx["sessionmaker"]() as session:
        invoice = await _invoice(session, invoice_id)
        if invoice is None or invoice.status_enum is not InvoiceStatus.SENT:
            return "skipped"
        try:
            outcome = await gateway.outcome(service.submission_of(invoice))
            await service.apply_outcome(session, invoice, outcome, gateway)
        except KsefError as exc:
            if not exc.retryable:
                raise
            outcome = None
            log.warning("ksef poll failed, will retry: %s", exc)
        await session.commit()
        if outcome is not None and outcome.state is not OutcomeState.PENDING:
            return outcome.state.value
        if attempt >= settings.ksef_poll_max_attempts:
            events.record(
                session,
                user_id=invoice.user_id,
                invoice_id=invoice.id,
                actor="worker",
                kind="poll_timeout",
                message="KSeF wciąż przetwarza fakturę; sprawdź status później.",
            )
            await session.commit()
            return "timeout"
        delay = min(60.0, settings.ksef_poll_seconds * (1.5 ** min(attempt, 6)))
        await enqueue_poll(ctx["redis"], invoice_id, attempt + 1, delay, send_attempt)
        return "pending"


async def sync_purchases(ctx: dict[str, Any], user_id: int) -> int:
    gateway: KsefGateway = ctx["gateway"]
    now = dt.datetime.now(dt.UTC)
    found = await gateway.purchases(now - dt.timedelta(days=SYNC_DAYS), now)
    imported = 0
    async with ctx["sessionmaker"]() as session:
        known = set(
            (
                await session.scalars(
                    select(Invoice.ksef_number).where(
                        Invoice.user_id == user_id, Invoice.ksef_number.is_not(None)
                    )
                )
            ).all()
        )
        for meta in found:
            if meta.ksef_number in known:
                continue
            try:
                xml = await gateway.download(meta.ksef_number)
                data = parse_fa3(xml)
            except (KsefError, Fa3ParseError) as exc:
                log.warning("purchase %s not imported: %s", meta.ksef_number, exc)
                continue
            if await service.import_purchase(
                session, user_id=user_id, meta=meta, data=data, xml=xml, mode=gateway.mode
            ):
                imported += 1
        events.record(
            session,
            user_id=user_id,
            actor="worker",
            kind="purchases_synced",
            message=f"Synchronizacja z KSeF: znaleziono {len(found)}, nowe: {imported}.",
            data={"found": len(found), "imported": imported, "mode": gateway.mode},
        )
        await session.commit()
    return imported


async def cleanup_guests(ctx: dict[str, Any]) -> int:
    async with ctx["sessionmaker"]() as session:
        removed = await guests.purge_expired(session)
        await session.commit()
    if removed:
        log.info("expired guests removed", extra={"count": removed})
    return removed


class WorkerSettings:
    functions: ClassVar[list[Any]] = [extract_invoice, send_invoice, poll_invoice, sync_purchases]
    cron_jobs: ClassVar[list[Any]] = [cron(cleanup_guests, minute={7, 37})]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings()
    max_tries = SEND_MAX_TRIES
    job_timeout = 300
    keep_result = 3600
