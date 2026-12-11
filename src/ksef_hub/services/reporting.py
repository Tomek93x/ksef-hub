"""Read side: invoice list with filters, monthly totals for the charts, CSV export."""

import csv
import datetime as dt
import io
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import ColumnElement, Select, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.models import Direction, Event, Invoice, InvoiceStatus

PAGE_SIZE = 20
ZERO = Decimal("0.00")


@dataclass
class InvoiceFilters:
    direction: str | None = None
    status: str | None = None
    q: str | None = None
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    page: int = 1

    @classmethod
    def parse(
        cls,
        *,
        direction: str | None = None,
        status: str | None = None,
        q: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        page: str | int | None = None,
    ) -> "InvoiceFilters":
        def day(value: str | None) -> dt.date | None:
            try:
                return dt.date.fromisoformat(value) if value else None
            except ValueError:
                return None

        try:
            page_number = max(1, int(page or 1))
        except ValueError:
            page_number = 1
        return cls(
            direction=direction if direction in {d.value for d in Direction} else None,
            status=status if status in {s.value for s in InvoiceStatus} else None,
            q=(q or "").strip()[:100] or None,
            date_from=day(date_from),
            date_to=day(date_to),
            page=page_number,
        )

    def query_params(self, **override: object) -> dict[str, str]:
        values: dict[str, object] = {
            "direction": self.direction,
            "status": self.status,
            "q": self.q,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "page": self.page if self.page > 1 else None,
        }
        values.update(override)
        return {k: str(v) for k, v in values.items() if v not in (None, "")}

    @property
    def active(self) -> bool:
        return any((self.direction, self.status, self.q, self.date_from, self.date_to))


def _filtered(user_id: int, filters: InvoiceFilters) -> Select[Invoice]:
    query = select(Invoice).where(Invoice.user_id == user_id)
    if filters.direction:
        query = query.where(Invoice.direction == filters.direction)
    if filters.status:
        query = query.where(Invoice.status == filters.status)
    if filters.date_from:
        query = query.where(Invoice.issue_date >= filters.date_from)
    if filters.date_to:
        query = query.where(Invoice.issue_date <= filters.date_to)
    if filters.q:
        like = f"%{filters.q.replace('%', '').replace('_', '')}%"
        digits = "".join(ch for ch in filters.q if ch.isdigit())
        conditions: list[ColumnElement[bool]] = [
            Invoice.number.ilike(like),
            Invoice.seller_name.ilike(like),
            Invoice.buyer_name.ilike(like),
            Invoice.ksef_number.ilike(like),
        ]
        if len(digits) >= 3:
            conditions += [Invoice.seller_nip.contains(digits), Invoice.buyer_nip.contains(digits)]
        query = query.where(or_(*conditions))
    return query


def _ordered(query: Select[Invoice]) -> Select[Invoice]:
    return query.order_by(Invoice.issue_date.desc().nulls_first(), Invoice.id.desc())


@dataclass
class InvoicePage:
    items: list[Invoice]
    total: int
    page: int
    pages: int


async def list_invoices(
    session: AsyncSession, user_id: int, filters: InvoiceFilters
) -> InvoicePage:
    base = _filtered(user_id, filters)
    total = int(await session.scalar(select(func.count()).select_from(base.subquery())) or 0)
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(filters.page, pages)
    rows = await session.scalars(_ordered(base).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE))
    return InvoicePage(list(rows), total, page, pages)


async def all_invoices(
    session: AsyncSession, user_id: int, filters: InvoiceFilters, limit: int = 2000
) -> list[Invoice]:
    return list(await session.scalars(_ordered(_filtered(user_id, filters)).limit(limit)))


@dataclass
class Month:
    start: dt.date
    sales_net: Decimal = ZERO
    purchases_net: Decimal = ZERO
    vat_due: Decimal = ZERO  # output VAT − input VAT
    sales_vat: Decimal = ZERO
    purchases_vat: Decimal = ZERO

    @property
    def label(self) -> str:
        names = ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru"]
        return f"{names[self.start.month - 1]} {self.start:%y}"

    @property
    def long_label(self) -> str:
        names = ["styczeń", "luty", "marzec", "kwiecień", "maj", "czerwiec", "lipiec", "sierpień",
                 "wrzesień", "październik", "listopad", "grudzień"]  # fmt: skip
        return f"{names[self.start.month - 1]} {self.start.year}"


def month_starts(today: dt.date, count: int) -> list[dt.date]:
    index = today.year * 12 + today.month - 1
    return [dt.date((i) // 12, i % 12 + 1, 1) for i in range(index - count + 1, index + 1)]


async def monthly_totals(
    session: AsyncSession, user_id: int, today: dt.date, months: int = 6
) -> list[Month]:
    """Net and VAT per month in PLN, only invoices in KSeF (accepted) — like a VAT register."""
    starts = month_starts(today, months)
    month = func.date_trunc("month", Invoice.issue_date)
    is_sale = Invoice.direction == Direction.SALE
    rows = await session.execute(
        select(
            month.label("month"),
            func.sum(case((is_sale, Invoice.total_net), else_=0)),
            func.sum(case((is_sale, 0), else_=Invoice.total_net)),
            func.sum(case((is_sale, Invoice.total_vat), else_=0)),
            func.sum(case((is_sale, 0), else_=Invoice.total_vat)),
        )
        .where(
            and_(
                Invoice.user_id == user_id,
                Invoice.status == InvoiceStatus.ACCEPTED,
                Invoice.currency == "PLN",
                Invoice.issue_date >= starts[0],
            )
        )
        .group_by(month)
    )
    by_month = {row[0].date(): row for row in rows}
    result: list[Month] = []
    for start in starts:
        row = by_month.get(start)
        item = Month(start)
        if row is not None:
            item.sales_net = Decimal(row[1] or 0)
            item.purchases_net = Decimal(row[2] or 0)
            item.sales_vat = Decimal(row[3] or 0)
            item.purchases_vat = Decimal(row[4] or 0)
            item.vat_due = item.sales_vat - item.purchases_vat
        result.append(item)
    return result


@dataclass
class Summary:
    counts: dict[str, int] = field(default_factory=dict)
    to_fix: int = 0
    in_progress: int = 0


async def status_summary(session: AsyncSession, user_id: int) -> Summary:
    rows = await session.execute(
        select(Invoice.status, func.count())
        .where(Invoice.user_id == user_id, Invoice.direction == Direction.SALE)
        .group_by(Invoice.status)
    )
    counts = {status: int(n) for status, n in rows}
    return Summary(
        counts=counts,
        to_fix=counts.get("draft", 0) + counts.get("rejected", 0),
        in_progress=counts.get("queued", 0) + counts.get("sent", 0),
    )


async def recent_events(session: AsyncSession, user_id: int, limit: int = 8) -> list[Event]:
    rows = await session.scalars(
        select(Event)
        # One summary per purchase sync instead of a row per imported invoice.
        .where(Event.user_id == user_id, Event.kind != "imported")
        .order_by(Event.id.desc())
        .limit(limit)
    )
    return list(rows)


CSV_COLUMNS = (
    "numer", "data_wystawienia", "kierunek", "status", "sprzedawca", "nip_sprzedawcy",
    "nabywca", "nip_nabywcy", "netto", "vat", "brutto", "waluta", "numer_ksef",
)  # fmt: skip


def _cell(value: object) -> str:
    text = "" if value is None else str(value)
    # Neutralise spreadsheet formulas (CSV injection).
    return (
        "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") and not _number(text) else text
    )


def _number(text: str) -> bool:
    try:
        Decimal(text)
    except ArithmeticError:
        return False
    return True


def invoices_csv(invoices: list[Invoice]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for inv in invoices:
        writer.writerow(
            _cell(v)
            for v in (
                inv.number,
                inv.issue_date.isoformat() if inv.issue_date else "",
                inv.direction_enum.label,
                inv.status_enum.label,
                inv.seller_name,
                inv.seller_nip,
                inv.buyer_name,
                inv.buyer_nip,
                inv.total_net,
                inv.total_vat,
                inv.total_gross,
                inv.currency,
                inv.ksef_number,
            )
        )
    return "﻿" + buffer.getvalue()  # BOM: Excel opens UTF-8 correctly
