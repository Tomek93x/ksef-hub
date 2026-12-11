"""High-level KSeF operations used by the application, behind one interface.

:class:`KsefTestGateway` talks to the real TEST environment; :class:`ksef_hub.ksef.simulator.
SimulatedKsef` implements the same interface without network (demo without a certificate,
tests). The rest of the application only sees :class:`KsefGateway`.

Sending one invoice: open an interactive session with a fresh AES key, send the encrypted
invoice, close the session (closing only starts the collective UPO; the invoice keeps being
processed). The result is then polled with :meth:`KsefGateway.outcome`.
"""

import asyncio
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol

from cryptography import x509

from ksef_hub.ksef import crypto
from ksef_hub.ksef.auth import KsefAuthenticator
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.errors import (
    INVOICE_ACCEPTED,
    INVOICE_PENDING,
    INVOICE_RETRYABLE,
    INVOICE_STATUS_MESSAGES,
    KsefError,
)
from ksef_hub.ksef.models import InvoiceMetadata, InvoiceMetadataPage, PublicKeyCertificate

log = logging.getLogger(__name__)
GatewayMode = Literal["test", "simulator"]
MAX_QUERY_PAGES = 20


@dataclass(frozen=True)
class Submission:
    session_ref: str
    invoice_ref: str
    submitted_at: dt.datetime


class OutcomeState(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Outcome:
    state: OutcomeState
    code: int
    message: str
    details: list[str] = field(default_factory=list)
    ksef_number: str | None = None
    acquired_at: dt.datetime | None = None
    retryable: bool = False
    duplicate: bool = False


@dataclass(frozen=True)
class PurchaseInvoice:
    ksef_number: str
    invoice_number: str
    issue_date: dt.date
    acquired_at: dt.datetime
    seller_nip: str
    seller_name: str | None
    net: float
    vat: float
    gross: float
    currency: str

    @classmethod
    def from_metadata(cls, item: InvoiceMetadata) -> "PurchaseInvoice":
        return cls(
            ksef_number=item.ksef_number,
            invoice_number=item.invoice_number,
            issue_date=item.issue_date,
            acquired_at=item.acquisition_date,
            seller_nip=item.seller.nip,
            seller_name=item.seller.name,
            net=item.net_amount,
            vat=item.vat_amount,
            gross=item.gross_amount,
            currency=item.currency,
        )


class KsefGateway(Protocol):
    mode: GatewayMode
    nip: str

    async def submit(self, xml: bytes) -> Submission: ...

    async def outcome(self, submission: Submission) -> Outcome: ...

    async def upo(self, submission: Submission) -> bytes: ...

    async def purchases(
        self, date_from: dt.datetime, date_to: dt.datetime
    ) -> list[PurchaseInvoice]: ...

    async def download(self, ksef_number: str) -> bytes: ...

    async def aclose(self) -> None: ...


def outcome_from_status(
    code: int, description: str, details: list[str], **extra: object
) -> Outcome:
    """Map an invoice status code (KSeF or simulator) to an :class:`Outcome`."""
    message = INVOICE_STATUS_MESSAGES.get(code, description or f"Status {code}")
    if code in INVOICE_PENDING:
        return Outcome(OutcomeState.PENDING, code, message, details)
    if code == INVOICE_ACCEPTED:
        return Outcome(
            OutcomeState.ACCEPTED,
            code,
            message,
            details,
            ksef_number=extra.get("ksef_number"),  # type: ignore[arg-type]
            acquired_at=extra.get("acquired_at"),  # type: ignore[arg-type]
        )
    if code == 440 and extra.get("original_ksef_number"):
        # Duplicate of an invoice already in KSeF: for us it means "accepted earlier".
        return Outcome(
            OutcomeState.ACCEPTED,
            code,
            message,
            details,
            ksef_number=extra["original_ksef_number"],  # type: ignore[arg-type]
            duplicate=True,
        )
    return Outcome(
        OutcomeState.REJECTED, code, message, details, retryable=code in INVOICE_RETRYABLE
    )


class KsefTestGateway:
    mode: GatewayMode = "test"

    def __init__(
        self,
        client: KsefClient,
        authenticator: KsefAuthenticator,
        *,
        now: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
    ) -> None:
        self._client = client
        self._auth = authenticator
        self.nip = authenticator.nip
        self._now = now
        self._certs: list[PublicKeyCertificate] = []
        self._certs_fetched: dt.datetime | None = None
        self._certs_lock = asyncio.Lock()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _encryption_certificate(self) -> x509.Certificate:
        """Current MF certificate for ``SymmetricKeyEncryption`` (re-read hourly: keys rotate)."""
        async with self._certs_lock:
            now = self._now()
            if self._certs_fetched is None or now - self._certs_fetched > dt.timedelta(hours=1):
                self._certs = await self._client.public_key_certificates()
                self._certs_fetched = now
            usable = [
                c
                for c in self._certs
                if "SymmetricKeyEncryption" in c.usage and c.valid_from <= now < c.valid_to
            ]
            if not usable:
                raise KsefError("KSeF nie udostępnia ważnego klucza do szyfrowania faktur.")
            newest = max(usable, key=lambda c: c.valid_from)
            return crypto.load_public_certificate(newest.certificate)

    async def submit(self, xml: bytes) -> Submission:
        certificate = await self._encryption_certificate()
        key = crypto.SessionKey.generate()
        encryption = crypto.encryption_info(key, certificate).to_api()
        session = await self._auth.call_with_token(
            lambda token: self._client.open_online_session(token, encryption)
        )
        encrypted = crypto.aes_encrypt(xml, key)
        plain_meta, encrypted_meta = crypto.metadata(xml), crypto.metadata(encrypted)
        body = {
            "invoiceHash": plain_meta.sha256_b64,
            "invoiceSize": plain_meta.size,
            "encryptedInvoiceHash": encrypted_meta.sha256_b64,
            "encryptedInvoiceSize": encrypted_meta.size,
            "encryptedInvoiceContent": crypto.b64(encrypted),
        }
        sent = await self._auth.call_with_token(
            lambda token: self._client.send_invoice(token, session.reference_number, body)
        )
        try:
            await self._auth.call_with_token(
                lambda token: self._client.close_online_session(token, session.reference_number)
            )
        except KsefError as exc:  # the invoice is already in; the session expires on its own
            log.warning("closing ksef session failed: %s", exc)
        return Submission(session.reference_number, sent.reference_number, self._now())

    async def outcome(self, submission: Submission) -> Outcome:
        status = await self._auth.call_with_token(
            lambda token: self._client.invoice_status(
                token, submission.session_ref, submission.invoice_ref
            )
        )
        extensions = status.status.extensions or {}
        return outcome_from_status(
            status.status.code,
            status.status.description,
            status.status.details,
            ksef_number=status.ksef_number,
            acquired_at=status.acquisition_date,
            original_ksef_number=extensions.get("originalKsefNumber"),
        )

    async def upo(self, submission: Submission) -> bytes:
        return await self._auth.call_with_token(
            lambda token: self._client.invoice_upo(
                token, submission.session_ref, submission.invoice_ref
            )
        )

    async def purchases(
        self, date_from: dt.datetime, date_to: dt.datetime
    ) -> list[PurchaseInvoice]:
        """Invoices where our NIP is the buyer (``Subject2``), by KSeF acceptance date."""
        filters = {
            "subjectType": "Subject2",
            "dateRange": {
                "dateType": "Invoicing",
                "from": date_from.isoformat(),
                "to": date_to.isoformat(),
            },
        }
        found: list[PurchaseInvoice] = []
        for page in range(MAX_QUERY_PAGES):

            async def query(token: str, offset: int = page) -> InvoiceMetadataPage:
                return await self._client.query_invoice_metadata(token, filters, page_offset=offset)

            result = await self._auth.call_with_token(query)
            found.extend(PurchaseInvoice.from_metadata(item) for item in result.invoices)
            if not result.has_more:
                break
        return found

    async def download(self, ksef_number: str) -> bytes:
        return await self._auth.call_with_token(
            lambda token: self._client.get_invoice(token, ksef_number)
        )
