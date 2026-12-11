"""Dashboard, invoice list, upload, detail/edit, validation, sending, exports."""

import datetime as dt
import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select

from ksef_hub.demo.samples import SAMPLE_BY_SLUG, SAMPLES, sample_file
from ksef_hub.domain.invoice import HEADER_FIELDS, InvoiceData
from ksef_hub.domain.validation import has_errors
from ksef_hub.extraction.text import sniff_type
from ksef_hub.models import IN_KSEF, Direction, Event, Invoice, InvoiceStatus, UploadedFile, User
from ksef_hub.pdf import ReportRow, invoice_pdf, invoices_report_pdf
from ksef_hub.queue import enqueue_extraction, enqueue_purchase_sync, enqueue_send
from ksef_hub.services import events, reporting
from ksef_hub.services import invoices as service
from ksef_hub.services.guests import own_party
from ksef_hub.services.limits import Limit
from ksef_hub.web import charts
from ksef_hub.web.deps import (
    CurrentUser,
    DbSession,
    SettingsDep,
    arq_pool,
    client_ip,
    enforce,
    verify_csrf,
)
from ksef_hub.web.forms import parse_form
from ksef_hub.web.pages import flash, render
from ksef_hub.web.templating import money

router = APIRouter()
csrf = [Depends(verify_csrf)]


def toast(message: str, kind: str = "success") -> dict[str, str]:
    return {"HX-Trigger": json.dumps({"toast": {"message": message, "kind": kind}})}


async def owned(db: DbSession, user: User, invoice_id: int) -> Invoice:
    invoice = await db.get(Invoice, invoice_id)
    if invoice is None or invoice.user_id != user.id:
        raise HTTPException(404, "Nie ma takiej faktury.")
    return invoice


# --- Dashboard ------------------------------------------------------------------------------


@router.get("/panel")
async def dashboard(request: Request, db: DbSession, user: CurrentUser) -> Response:
    today = dt.date.today()
    months = await reporting.monthly_totals(db, user.id, today)
    current = months[-1]
    summary = await reporting.status_summary(db, user.id)
    return render(
        request,
        "dashboard.html",
        {
            "months": months,
            "current": current,
            "previous": months[-2],
            "summary": summary,
            "sales_chart": charts.sales_purchases_chart(months),
            "vat_chart": charts.vat_chart(months),
            "events": await reporting.recent_events(db, user.id),
        },
        user=user,
    )


@router.post("/panel/synchronizuj", dependencies=csrf)
async def sync_purchases(request: Request, user: CurrentUser, settings: SettingsDep) -> Response:
    await enforce(
        request, Limit("purchase_sync", settings.purchase_syncs_per_user_hour, 3600), str(user.id)
    )
    await enqueue_purchase_sync(arq_pool(request), user.id)
    message = "Pobieram faktury zakupowe z KSeF – pojawią się na liście za chwilę."
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers=toast(message))
    flash(request, message, "success")
    return RedirectResponse("/faktury?direction=purchase", status_code=303)


# --- List and exports -----------------------------------------------------------------------


def filters_from(request: Request) -> reporting.InvoiceFilters:
    q = request.query_params
    return reporting.InvoiceFilters.parse(
        direction=q.get("direction"),
        status=q.get("status"),
        q=q.get("q"),
        date_from=q.get("date_from"),
        date_to=q.get("date_to"),
        page=q.get("page"),
    )


@router.get("/faktury")
async def invoice_list(request: Request, db: DbSession, user: CurrentUser) -> Response:
    filters = filters_from(request)
    page = await reporting.list_invoices(db, user.id, filters)
    return render(request, "invoices/list.html", {"page": page, "filters": filters}, user=user)


@router.get("/faktury/eksport.csv")
async def export_csv(request: Request, db: DbSession, user: CurrentUser) -> Response:
    rows = await reporting.all_invoices(db, user.id, filters_from(request))
    return Response(
        reporting.invoices_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="faktury-{dt.date.today()}.csv"'},
    )


@router.get("/faktury/eksport.pdf")
async def export_pdf(request: Request, db: DbSession, user: CurrentUser) -> Response:
    filters = filters_from(request)
    invoices = await reporting.all_invoices(db, user.id, filters, limit=500)
    rows = [
        ReportRow(
            number=inv.number or "—",
            issue_date=inv.issue_date.strftime("%d.%m.%Y") if inv.issue_date else "—",
            direction=inv.direction_enum.label,
            counterparty=(inv.buyer_name if inv.direction == Direction.SALE else inv.seller_name)
            or "—",
            status=inv.status_enum.label,
            net=money(inv.total_net),
            vat=money(inv.total_vat),
            gross=money(inv.total_gross),
            currency=inv.currency,
        )
        for inv in invoices
    ]
    parts = [f"{len(rows)} faktur"]
    if filters.date_from or filters.date_to:
        parts.append(f"okres {filters.date_from or '…'} – {filters.date_to or '…'}")
    content = invoices_report_pdf(
        rows, title="Zestawienie faktur", subtitle=" · ".join(parts) + " · dane testowe"
    )
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="faktury-{dt.date.today()}.pdf"'},
    )


# --- New invoice: upload, sample, blank -----------------------------------------------------


@router.get("/faktury/nowa")
async def new_invoice_page(request: Request, user: CurrentUser) -> Response:
    return render(request, "invoices/new.html", {"samples": SAMPLES}, user=user)


async def _create_from_file(
    request: Request,
    db: DbSession,
    user: User,
    settings: SettingsDep,
    *,
    filename: str,
    content: bytes,
) -> Response:
    content_type = sniff_type(content)
    if content_type is None:
        raise HTTPException(415, "Obsługiwane pliki: PDF, PNG, JPEG, WebP, TIFF.")
    ip = client_ip(request)
    await enforce(request, Limit("upload", settings.uploads_per_ip_day, 86400), ip)
    if settings.llm_provider == "gemini":
        await enforce(request, Limit("llm", settings.llm_calls_per_ip_day, 86400), ip)
    upload = UploadedFile(
        user_id=user.id,
        filename=filename[:255] or "faktura",
        content_type=content_type,
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        content=content,
    )
    db.add(upload)
    await db.flush()
    invoice = Invoice(
        user_id=user.id,
        file_id=upload.id,
        source="upload",
        status=InvoiceStatus.DRAFT,
        direction=Direction.SALE,
        confidence={},
        send_attempts=0,
        data={},
    )
    db.add(invoice)
    await db.flush()
    events.record(
        db,
        user_id=user.id,
        invoice_id=invoice.id,
        kind="uploaded",
        message=f"Wgrano plik {upload.filename} ({round(len(content) / 1024)} KB).",
    )
    await db.commit()
    await enqueue_extraction(arq_pool(request), invoice.id)
    return RedirectResponse(f"/faktury/{invoice.id}", status_code=303)


@router.post("/faktury/upload", dependencies=csrf)
async def upload_invoice(
    request: Request,
    db: DbSession,
    user: CurrentUser,
    settings: SettingsDep,
    file: Annotated[UploadFile, File()],
) -> Response:
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(413, f"Maksymalny rozmiar pliku to {settings.max_upload_mb} MB.")
    if not content:
        raise HTTPException(400, "Wybierz plik faktury.")
    return await _create_from_file(
        request, db, user, settings, filename=file.filename or "faktura", content=content
    )


@router.post("/faktury/przyklad/{slug}", dependencies=csrf)
async def use_sample(
    slug: str, request: Request, db: DbSession, user: CurrentUser, settings: SettingsDep
) -> Response:
    if slug not in SAMPLE_BY_SLUG:
        raise HTTPException(404, "Nie ma takiego przykładu.")
    # Unique number per guest and sample (see sample_number).
    seq = user.id * 10 + 3 + [s.slug for s in SAMPLES].index(slug)
    sample, content = sample_file(slug, seq)
    return await _create_from_file(
        request, db, user, settings, filename=sample.filename, content=content
    )


@router.get("/przyklady/{slug}")
async def download_sample(slug: str, user: CurrentUser) -> Response:
    if slug not in SAMPLE_BY_SLUG:
        raise HTTPException(404, "Nie ma takiego przykładu.")
    sample, content = sample_file(slug)
    return Response(
        content,
        media_type=sample.content_type,
        headers={"Content-Disposition": f'attachment; filename="{sample.filename}"'},
    )


@router.post("/faktury/pusta", dependencies=csrf)
async def blank_invoice(db: DbSession, user: CurrentUser, settings: SettingsDep) -> Response:
    today = dt.date.today()
    data = InvoiceData(
        issue_date=today,
        sale_date=today,
        place_of_issue="Warszawa",
        seller=own_party(settings.ksef_nip),
    )
    invoice = service.new_invoice(
        db, user_id=user.id, data=data, source="manual", own_nip=settings.ksef_nip
    )
    await db.flush()
    events.record(db, user_id=user.id, invoice_id=invoice.id, kind="created",
                  message="Utworzono fakturę ręcznie.")  # fmt: skip
    await db.commit()
    return RedirectResponse(f"/faktury/{invoice.id}", status_code=303)


# --- Detail, edit, validate, send -----------------------------------------------------------


def extraction_pending(invoice: Invoice) -> bool:
    return invoice.file_id is not None and invoice.extraction_model is None


def version(invoice: Invoice) -> str:
    """Changes whenever something the detail page shows changes in the background."""
    return f"{invoice.status}:{invoice.extraction_model}:{invoice.ksef_status_code}"


async def detail_context(db: DbSession, invoice: Invoice, own_nip: str) -> dict[str, object]:
    data = service.load_data(invoice)
    issues = service.check(invoice, own_nip) if not extraction_pending(invoice) else []
    by_field: dict[str, list[str]] = {}
    for issue in issues:
        by_field.setdefault(issue.field, []).append(issue.message)
    timeline = list(
        await db.scalars(
            select(Event).where(Event.invoice_id == invoice.id).order_by(Event.id.desc())
        )
    )
    upload = await db.get(UploadedFile, invoice.file_id) if invoice.file_id else None
    return {
        "invoice": invoice,
        "data": data,
        "form": data.model_dump(mode="json"),
        "issues": issues,
        "errors_by_field": by_field,
        "form_errors": {},
        "has_errors": has_errors(issues),
        "timeline": timeline,
        "upload": upload,
        "pending": extraction_pending(invoice),
        "editable": invoice.status_enum in service.EDITABLE
        and not extraction_pending(invoice)
        and invoice.direction_enum is Direction.SALE,
        "polling": extraction_pending(invoice)
        or invoice.status_enum in (InvoiceStatus.QUEUED, InvoiceStatus.SENT),
        "version": version(invoice),
        "header_fields": HEADER_FIELDS,
    }


@router.get("/faktury/{invoice_id}")
async def invoice_detail(
    invoice_id: int, request: Request, db: DbSession, user: CurrentUser, settings: SettingsDep
) -> Response:
    invoice = await owned(db, user, invoice_id)
    context = await detail_context(db, invoice, settings.ksef_nip)
    return render(request, "invoices/detail.html", context, user=user)


@router.get("/faktury/{invoice_id}/stan")
async def invoice_state(
    invoice_id: int, request: Request, db: DbSession, user: CurrentUser, v: str = Query("")
) -> Response:
    """Polled by the detail page while work happens in the background."""
    invoice = await owned(db, user, invoice_id)
    if version(invoice) != v:
        return Response(status_code=204, headers={"HX-Refresh": "true"})
    return Response(status_code=204)


@router.post("/faktury/{invoice_id}", dependencies=csrf)
async def save_invoice(
    invoice_id: int, request: Request, db: DbSession, user: CurrentUser, settings: SettingsDep
) -> Response:
    invoice = await owned(db, user, invoice_id)
    form = await request.form()
    action = form.get("action", "save")
    data, form_errors, raw = parse_form(form)
    if data is None:
        context = await detail_context(db, invoice, settings.ksef_nip)
        context.update(form=raw, form_errors=form_errors)
        return render(request, "invoices/detail.html", context, user=user, status_code=422)
    try:
        changed = service.update_data(db, invoice, data)
    except service.InvoiceStateError as exc:
        raise HTTPException(409, str(exc)) from exc
    if action == "validate":
        issues = service.validate_and_build(db, invoice, settings.ksef_nip)
        await db.commit()
        errors = sum(1 for i in issues if i.severity == "error")
        if errors:
            flash(request, f"Popraw {errors} błędów zaznaczonych w formularzu.", "error")
        else:
            flash(request, "Faktura zwalidowana, XML FA(3) zgodny ze schematem.", "success")
    else:
        await db.commit()
        flash(request, "Zapisano zmiany." if changed else "Brak zmian do zapisania.", "success")
    return RedirectResponse(f"/faktury/{invoice_id}", status_code=303)


@router.post("/faktury/{invoice_id}/wyslij", dependencies=csrf)
async def send_invoice(
    invoice_id: int, request: Request, db: DbSession, user: CurrentUser, settings: SettingsDep
) -> Response:
    invoice = await owned(db, user, invoice_id)
    await enforce(
        request, Limit("ksef_send", settings.ksef_sends_per_user_hour, 3600), str(user.id)
    )
    try:
        queued = await service.queue_for_sending(db, invoice)
    except service.InvoiceStateError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    if queued:
        await enqueue_send(arq_pool(request), invoice.id, service.send_job_id(invoice))
        flash(request, "Faktura w kolejce do KSeF. Status odświeży się sam.", "success")
    else:
        flash(request, "Faktura jest już w kolejce lub w KSeF – nie wysyłam drugi raz.", "info")
    return RedirectResponse(f"/faktury/{invoice_id}", status_code=303)


@router.post("/faktury/{invoice_id}/usun", dependencies=csrf)
async def delete_invoice(
    invoice_id: int, request: Request, db: DbSession, user: CurrentUser
) -> Response:
    invoice = await owned(db, user, invoice_id)
    if invoice.status_enum in IN_KSEF:
        raise HTTPException(409, "Faktury w KSeF nie można usunąć.")
    file_id = invoice.file_id
    await db.delete(invoice)
    if file_id:
        upload = await db.get(UploadedFile, file_id)
        if upload:
            await db.delete(upload)
    events.record(db, user_id=user.id, kind="deleted",
                  message=f"Usunięto szkic {invoice.number or f'#{invoice_id}'}.")  # fmt: skip
    await db.commit()
    flash(request, "Usunięto fakturę.", "success")
    return RedirectResponse("/faktury", status_code=303)


# --- Documents ------------------------------------------------------------------------------


def _safe_name(invoice: Invoice) -> str:
    raw = invoice.number or f"faktura-{invoice.id}"
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in raw)[:80]


@router.get("/faktury/{invoice_id}/xml")
async def invoice_xml(
    invoice_id: int, db: DbSession, user: CurrentUser, download: bool = False
) -> Response:
    invoice = await owned(db, user, invoice_id)
    if not invoice.xml:
        raise HTTPException(404, "XML powstaje po walidacji faktury.")
    headers = (
        {"Content-Disposition": f'attachment; filename="{_safe_name(invoice)}.xml"'}
        if download
        else {}
    )
    return Response(invoice.xml, media_type="application/xml", headers=headers)


@router.get("/faktury/{invoice_id}/upo")
async def invoice_upo(invoice_id: int, db: DbSession, user: CurrentUser) -> Response:
    invoice = await owned(db, user, invoice_id)
    if not invoice.upo_xml:
        raise HTTPException(404, "UPO jest dostępne po przyjęciu faktury przez KSeF.")
    return Response(
        invoice.upo_xml,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="UPO-{_safe_name(invoice)}.xml"'},
    )


@router.get("/faktury/{invoice_id}/pdf")
async def invoice_as_pdf(invoice_id: int, db: DbSession, user: CurrentUser) -> Response:
    invoice = await owned(db, user, invoice_id)
    content = invoice_pdf(service.load_data(invoice), ksef_number=invoice.ksef_number)
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{_safe_name(invoice)}.pdf"'},
    )


@router.get("/faktury/{invoice_id}/plik")
async def original_file(invoice_id: int, db: DbSession, user: CurrentUser) -> Response:
    invoice = await owned(db, user, invoice_id)
    upload = await db.get(UploadedFile, invoice.file_id) if invoice.file_id else None
    if upload is None:
        raise HTTPException(404, "Ta faktura nie ma wgranego pliku.")
    return Response(
        upload.content,
        media_type=upload.content_type,
        headers={"Content-Disposition": "inline", "Content-Security-Policy": "sandbox"},
    )
