"""Invoice lifecycle: draft → validated → queued → sent → accepted / rejected.

The web layer and the worker call these functions; each one records what happened in the audit
log. Sending is idempotent at three levels:

1. the status transition ``validated → queued`` is a single conditional UPDATE, so a double click
   or two browser tabs queue the invoice only once;
2. a partial unique index allows one queued/sent/accepted sale invoice per seller NIP and number;
3. the arq job id is derived from the invoice id and the XML hash, so the queue holds one job;
   the worker re-checks the status and reuses an existing KSeF reference instead of sending again.
"""

import datetime as dt
import hashlib
import logging
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.domain.invoice import InvoiceData
from ksef_hub.domain.validation import Issue, has_errors, validate
from ksef_hub.extraction.base import ExtractionResult
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.fa3.parser import Fa3ParseError, parse_fa3
from ksef_hub.fa3.schema import validate_fa3
from ksef_hub.ksef.errors import KsefError
from ksef_hub.ksef.gateway import KsefGateway, Outcome, OutcomeState, PurchaseInvoice, Submission
from ksef_hub.models import Direction, Invoice, InvoiceStatus
from ksef_hub.services import events

log = logging.getLogger(__name__)
_MODE_LABELS = {"simulator": "symulator", "test": "środowisko TEST"}
EDITABLE = (InvoiceStatus.DRAFT, InvoiceStatus.VALIDATED, InvoiceStatus.REJECTED)


class InvoiceStateError(Exception):
    """The operation is not allowed in the invoice's current status."""


def load_data(invoice: Invoice) -> InvoiceData:
    return InvoiceData.model_validate(invoice.data or {})


def _store_data(invoice: Invoice, data: InvoiceData) -> None:
    invoice.data = data.model_dump(mode="json")
    invoice.number = data.number
    invoice.issue_date = data.issue_date
    invoice.seller_nip = data.seller.nip
    invoice.seller_name = data.seller.name
    invoice.buyer_nip = data.buyer.nip
    invoice.buyer_name = data.buyer.name
    invoice.currency = data.currency[:3] if data.currency else "PLN"
    invoice.total_net = data.total_net
    invoice.total_vat = data.total_vat
    invoice.total_gross = data.total_gross


def guess_direction(data: InvoiceData, own_nip: str) -> Direction:
    if data.buyer.nip == own_nip and data.seller.nip != own_nip:
        return Direction.PURCHASE
    return Direction.SALE


def new_invoice(
    session: AsyncSession,
    *,
    user_id: int,
    data: InvoiceData,
    source: str,
    own_nip: str,
    file_id: int | None = None,
) -> Invoice:
    invoice = Invoice(
        user_id=user_id,
        file_id=file_id,
        source=source,
        status=InvoiceStatus.DRAFT,
        direction=guess_direction(data, own_nip),
        confidence={},
        send_attempts=0,
    )
    _store_data(invoice, data)
    session.add(invoice)
    return invoice


def apply_extraction(
    session: AsyncSession, invoice: Invoice, result: ExtractionResult, own_nip: str, method: str
) -> None:
    _store_data(invoice, result.data)
    invoice.confidence = result.confidence
    invoice.extraction_model = result.model
    invoice.direction = guess_direction(result.data, own_nip)
    filled = len(result.confidence)
    low = sum(1 for score in result.confidence.values() if score < 0.7)
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        actor="worker",
        kind="extracted",
        message=f"Odczytano {filled} pól ({method}, {result.model}); niska pewność: {low}.",
        data={"method": method, "model": result.model, "notes": result.notes},
    )


def _diff(before: dict[str, Any], after: dict[str, Any], prefix: str = "") -> list[str]:
    changed: list[str] = []
    for key in sorted(set(before) | set(after)):
        a, b = before.get(key), after.get(key)
        path = f"{prefix}{key}"
        if isinstance(a, dict) and isinstance(b, dict):
            changed += _diff(a, b, f"{path}.")
        elif a != b:
            changed.append(path)
    return changed


def update_data(session: AsyncSession, invoice: Invoice, data: InvoiceData) -> list[str]:
    """Save edits from the form; a validated or rejected invoice goes back to draft."""
    if invoice.status_enum not in EDITABLE:
        raise InvoiceStateError("Tej faktury nie można już edytować.")
    before = invoice.data or {}
    _store_data(invoice, data)
    changed = _diff(before, invoice.data)
    if not changed:
        return []
    # Edited fields are now confirmed by a human.
    invoice.confidence = {
        **(invoice.confidence or {}),
        **{f: 1.0 for f in changed if not f.startswith("lines")},
    }
    if invoice.status_enum is not InvoiceStatus.DRAFT:
        invoice.status = InvoiceStatus.DRAFT
        invoice.xml = None
        invoice.xml_sha256 = None
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        kind="edited",
        message=f"Poprawiono pola: {', '.join(changed[:8])}{'…' if len(changed) > 8 else ''}.",
        data={"fields": changed},
    )
    return changed


def check(invoice: Invoice, own_nip: str, today: dt.date | None = None) -> list[Issue]:
    issues = validate(load_data(invoice), today=today)
    if invoice.direction_enum is Direction.SALE and invoice.seller_nip not in (None, own_nip):
        issues.append(
            Issue(
                "seller.nip",
                "not_own_company",
                f"Do KSeF wysyłasz tylko faktury swojej firmy (NIP {own_nip}).",
            )
        )
    return issues


def validate_and_build(session: AsyncSession, invoice: Invoice, own_nip: str) -> list[Issue]:
    """Business validation, then FA(3) XML checked against the XSD. Success: ``validated``."""
    if invoice.status_enum not in EDITABLE:
        raise InvoiceStateError("Faktura jest już w KSeF albo w kolejce.")
    if invoice.direction_enum is not Direction.SALE:
        raise InvoiceStateError("Faktury zakupowe nie są wysyłane do KSeF.")
    issues = check(invoice, own_nip)
    if has_errors(issues):
        invoice.status = InvoiceStatus.DRAFT
        events.record(
            session,
            user_id=invoice.user_id,
            invoice_id=invoice.id,
            kind="validation_failed",
            message=f"Walidacja: {sum(1 for i in issues if i.severity == 'error')} błędów.",
            data={"codes": sorted({i.code for i in issues})},
        )
        return issues
    xml = build_fa3(load_data(invoice))
    schema_errors = validate_fa3(xml)
    if schema_errors:  # should not happen: the builder only writes valid structures
        invoice.status = InvoiceStatus.DRAFT
        events.record(
            session,
            user_id=invoice.user_id,
            invoice_id=invoice.id,
            kind="xsd_failed",
            message="XML niezgodny ze schematem FA(3).",
            data={"errors": [e.message for e in schema_errors[:5]]},
        )
        return [Issue("xml", "xsd", e.message) for e in schema_errors]
    invoice.xml = xml.decode("utf-8")
    invoice.xml_sha256 = hashlib.sha256(xml).hexdigest()
    invoice.status = InvoiceStatus.VALIDATED
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        kind="validated",
        message="Dane poprawne, XML FA(3) zgodny ze schematem XSD.",
        data={"xml_sha256": invoice.xml_sha256},
    )
    return issues


def send_job_id(invoice: Invoice) -> str:
    # One job per invoice, XML and attempt: a retry after a retryable rejection gets a new id.
    return f"send:{invoice.id}:{(invoice.xml_sha256 or '')[:16]}:{invoice.send_attempts}"


async def queue_for_sending(session: AsyncSession, invoice: Invoice) -> bool:
    """``validated`` (or retryable ``rejected``) → ``queued``. False if another request won."""
    allowed = [InvoiceStatus.VALIDATED.value]
    # A rejection KSeF marks as retryable (session error, system cancel) clears the reference;
    # other rejections need a correction first (edit -> validate again).
    if (
        invoice.status_enum is InvoiceStatus.REJECTED
        and invoice.xml
        and not invoice.ksef_invoice_ref
    ):
        allowed.append(InvoiceStatus.REJECTED.value)
    try:
        result = await session.execute(
            update(Invoice)
            .where(Invoice.id == invoice.id, Invoice.status.in_(allowed))
            .values(status=InvoiceStatus.QUEUED, ksef_message=None)
            .returning(Invoice.id)
        )
    except IntegrityError as exc:
        await session.rollback()
        raise InvoiceStateError(
            "Faktura o tym numerze jest już w KSeF albo w kolejce (ochrona przed duplikatem)."
        ) from exc
    if result.scalar_one_or_none() is None:
        return False
    await session.refresh(invoice)
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        kind="queued",
        message="Dodano do kolejki wysyłki do KSeF.",
        data={"job_id": send_job_id(invoice)},
    )
    return True


async def submit(session: AsyncSession, invoice: Invoice, gateway: KsefGateway) -> bool:
    """Worker step 1: send the stored XML. Returns False when there is nothing to do."""
    if invoice.status_enum is not InvoiceStatus.QUEUED:
        log.info("send skipped", extra={"invoice_id": invoice.id, "status": invoice.status})
        return False
    if invoice.ksef_invoice_ref:  # sent earlier (worker restarted): just poll again
        invoice.status = InvoiceStatus.SENT
        return True
    assert invoice.xml is not None
    invoice.send_attempts += 1
    submission = await gateway.submit(invoice.xml.encode("utf-8"))
    invoice.ksef_mode = gateway.mode
    invoice.ksef_session_ref = submission.session_ref
    invoice.ksef_invoice_ref = submission.invoice_ref
    invoice.ksef_submitted_at = submission.submitted_at
    invoice.status = InvoiceStatus.SENT
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        actor="worker",
        kind="submitted",
        message=f"Wysłano do KSeF ({_MODE_LABELS.get(gateway.mode, gateway.mode)}).",
        data={"session": submission.session_ref, "reference": submission.invoice_ref},
    )
    return True


def submission_of(invoice: Invoice) -> Submission:
    assert invoice.ksef_session_ref and invoice.ksef_invoice_ref and invoice.ksef_submitted_at
    return Submission(invoice.ksef_session_ref, invoice.ksef_invoice_ref, invoice.ksef_submitted_at)


async def apply_outcome(
    session: AsyncSession, invoice: Invoice, outcome: Outcome, gateway: KsefGateway
) -> None:
    """Worker step 2: store the KSeF verdict (and the UPO of an accepted invoice)."""
    invoice.ksef_status_code = outcome.code
    if outcome.state is OutcomeState.PENDING:
        return
    if outcome.state is OutcomeState.ACCEPTED:
        invoice.status = InvoiceStatus.ACCEPTED
        invoice.ksef_number = outcome.ksef_number
        invoice.ksef_acquired_at = outcome.acquired_at
        invoice.ksef_message = outcome.message
        if not outcome.duplicate:
            invoice.upo_xml = (await gateway.upo(submission_of(invoice))).decode("utf-8")
        events.record(
            session,
            user_id=invoice.user_id,
            invoice_id=invoice.id,
            actor="worker",
            kind="accepted",
            message=(
                f"KSeF przyjął fakturę: {outcome.ksef_number}"
                + (" (duplikat – faktura była już w KSeF)." if outcome.duplicate else ".")
            ),
            data={"ksef_number": outcome.ksef_number, "duplicate": outcome.duplicate},
        )
        return
    invoice.status = InvoiceStatus.REJECTED
    invoice.ksef_message = "; ".join([outcome.message, *outcome.details])
    if outcome.retryable:  # a new attempt must create a new submission
        invoice.ksef_invoice_ref = None
        invoice.ksef_session_ref = None
    events.record(
        session,
        user_id=invoice.user_id,
        invoice_id=invoice.id,
        actor="worker",
        kind="rejected",
        message=f"KSeF odrzucił fakturę (kod {outcome.code}): {invoice.ksef_message}",
        data={"code": outcome.code, "retryable": outcome.retryable},
    )


async def import_purchase(
    session: AsyncSession,
    *,
    user_id: int,
    meta: PurchaseInvoice,
    data: InvoiceData,
    xml: bytes,
    mode: str,
) -> Invoice | None:
    """Store a purchase invoice downloaded from KSeF (skip if already imported)."""
    exists = await session.scalar(
        select(Invoice.id).where(
            Invoice.user_id == user_id, Invoice.ksef_number == meta.ksef_number
        )
    )
    if exists:
        return None
    invoice = Invoice(
        user_id=user_id,
        source="ksef",
        direction=Direction.PURCHASE,
        status=InvoiceStatus.ACCEPTED,
        confidence={},
        send_attempts=0,
        xml=xml.decode("utf-8"),
        xml_sha256=hashlib.sha256(xml).hexdigest(),
        ksef_number=meta.ksef_number,
        ksef_acquired_at=meta.acquired_at,
        ksef_mode=mode,
    )
    _store_data(invoice, data)
    session.add(invoice)
    await session.flush()
    events.record(
        session,
        user_id=user_id,
        invoice_id=invoice.id,
        actor="worker",
        kind="imported",
        message=f"Pobrano fakturę zakupową z KSeF: {meta.ksef_number}.",
    )
    return invoice


async def sync_purchases(
    session: AsyncSession, user_id: int, gateway: KsefGateway, *, days: int = 90
) -> int:
    """Download purchase invoices addressed to the company and store the new ones."""
    now = dt.datetime.now(dt.UTC)
    found = await gateway.purchases(now - dt.timedelta(days=days), now)
    known = set(
        (
            await session.scalars(
                select(Invoice.ksef_number).where(
                    Invoice.user_id == user_id, Invoice.ksef_number.is_not(None)
                )
            )
        ).all()
    )
    imported = 0
    for meta in found:
        if meta.ksef_number in known:
            continue
        try:
            xml = await gateway.download(meta.ksef_number)
            data = parse_fa3(xml)
        except (KsefError, Fa3ParseError) as exc:
            log.warning("purchase %s not imported: %s", meta.ksef_number, exc)
            continue
        if await import_purchase(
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
    return imported
