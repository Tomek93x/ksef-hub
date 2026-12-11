"""Database models: users (demo guests), uploaded files, invoices and the audit/event log."""

import datetime as dt
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ksef_hub.db import Base


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class InvoiceStatus(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    QUEUED = "queued"
    SENT = "sent"
    ACCEPTED = "accepted"
    REJECTED = "rejected"

    @property
    def label(self) -> str:
        return {
            "draft": "Szkic",
            "validated": "Zwalidowana",
            "queued": "W kolejce",
            "sent": "Wysłana",
            "accepted": "Przyjęta",
            "rejected": "Odrzucona",
        }[self.value]


# Statuses in which an invoice is (or is about to be) in KSeF: never send it again.
IN_KSEF = (InvoiceStatus.QUEUED, InvoiceStatus.SENT, InvoiceStatus.ACCEPTED)


class Direction(StrEnum):
    SALE = "sale"
    PURCHASE = "purchase"

    @property
    def label(self) -> str:
        return "Sprzedaż" if self is Direction.SALE else "Zakup"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100))
    is_guest: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class UploadedFile(Base):
    __tablename__ = "uploaded_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        # Idempotency: one sale invoice number per seller can be in KSeF (queued, sent or
        # accepted) only once per user, whatever happens with retries or double clicks.
        Index(
            "uq_invoices_in_ksef",
            "user_id",
            "seller_nip",
            "number",
            unique=True,
            postgresql_where=text(
                "direction = 'sale' AND status IN ('queued', 'sent', 'accepted')"
            ),
        ),
        Index("uq_invoices_ksef_number", "user_id", "ksef_number", unique=True),
        Index("ix_invoices_user_issue", "user_id", "issue_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    file_id: Mapped[int | None] = mapped_column(
        ForeignKey("uploaded_files.id", ondelete="SET NULL")
    )
    direction: Mapped[str] = mapped_column(String(10), default=Direction.SALE)
    status: Mapped[str] = mapped_column(String(12), default=InvoiceStatus.DRAFT, index=True)
    source: Mapped[str] = mapped_column(String(12))  # upload | manual | ksef | seed

    # Denormalised from ``data`` for filtering, sorting and charts.
    number: Mapped[str | None] = mapped_column(String(256))
    issue_date: Mapped[dt.date | None] = mapped_column(Date)
    seller_nip: Mapped[str | None] = mapped_column(String(20))
    seller_name: Mapped[str | None] = mapped_column(String(512))
    buyer_nip: Mapped[str | None] = mapped_column(String(20))
    buyer_name: Mapped[str | None] = mapped_column(String(512))
    currency: Mapped[str] = mapped_column(String(3), default="PLN")
    total_net: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    total_vat: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    total_gross: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))

    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    confidence: Mapped[dict[str, float]] = mapped_column(JSONB, default=dict)
    extraction_model: Mapped[str | None] = mapped_column(String(100))

    xml: Mapped[str | None] = mapped_column(Text)
    xml_sha256: Mapped[str | None] = mapped_column(String(64))

    ksef_mode: Mapped[str | None] = mapped_column(String(10))  # test | simulator
    ksef_session_ref: Mapped[str | None] = mapped_column(String(64))
    ksef_invoice_ref: Mapped[str | None] = mapped_column(String(64))
    ksef_number: Mapped[str | None] = mapped_column(String(35))
    ksef_submitted_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    ksef_acquired_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    ksef_status_code: Mapped[int | None] = mapped_column(Integer)
    ksef_message: Mapped[str | None] = mapped_column(Text)
    send_attempts: Mapped[int] = mapped_column(Integer, default=0)
    upo_xml: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    file: Mapped[UploadedFile | None] = relationship(lazy="raise")

    @property
    def status_enum(self) -> InvoiceStatus:
        return InvoiceStatus(self.status)

    @property
    def direction_enum(self) -> Direction:
        return Direction(self.direction)


class Event(Base):
    """Audit log: who did what and when (per invoice and account-wide)."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    invoice_id: Mapped[int | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=func.now()
    )
    actor: Mapped[str] = mapped_column(String(10))  # user | system | worker
    kind: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
