"""KSeF simulator: the :class:`KsefGateway` interface without network.

Used when no TEST certificate is configured (the page then shows a "simulator" badge) and in
tests. It behaves like the real service where it matters for the application:

- the invoice is checked against the FA(3) XSD (error 430) and the seller NIP must be the
  context NIP (error 410);
- processing takes a moment (status 150 before ``processing_delay`` passes);
- accepted invoices get a well-formed KSeF number with a valid CRC-8 and an UPO document;
- "purchase invoices" of fictional suppliers are generated for the buyer NIP.

No state is kept in the process: the decision is encoded in the reference numbers, so the API
and the worker (separate processes) see the same results.
"""

import datetime as dt
import hashlib
import random
from collections.abc import Callable
from decimal import Decimal
from xml.sax.saxutils import escape

from lxml import etree

from ksef_hub.demo.companies import DEMO_COMPANY, SUPPLIER_PRODUCTS, SUPPLIERS
from ksef_hub.domain import ksef_number
from ksef_hub.domain.calc import priced_line, with_totals
from ksef_hub.domain.invoice import InvoiceData, Party, PaymentMethod
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.fa3.schema import FA3_NAMESPACE, validate_fa3
from ksef_hub.ksef.errors import KsefBadRequestError
from ksef_hub.ksef.gateway import (
    GatewayMode,
    Outcome,
    PurchaseInvoice,
    Submission,
    outcome_from_status,
)

SIM_PREFIX = "SIM"


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class SimulatedKsef:
    mode: GatewayMode = "simulator"

    def __init__(
        self,
        nip: str = DEMO_COMPANY.nip,
        *,
        processing_delay: dt.timedelta = dt.timedelta(seconds=3),
        now: Callable[[], dt.datetime] | None = None,
    ) -> None:
        self.nip = nip
        self._delay = processing_delay
        self._clock = now or _utcnow

    def _now(self) -> dt.datetime:
        return self._clock()

    async def aclose(self) -> None:
        return None

    # --- sending ---------------------------------------------------------------------------

    def _decide(self, xml: bytes) -> tuple[int, str]:
        if validate_fa3(xml):
            return 430, ""
        root = etree.fromstring(xml)
        seller_nip = root.findtext(
            f"{{{FA3_NAMESPACE}}}Podmiot1/{{{FA3_NAMESPACE}}}DaneIdentyfikacyjne/{{{FA3_NAMESPACE}}}NIP"
        )
        if seller_nip != self.nip:
            return 410, ""
        return 200, hashlib.sha256(xml).hexdigest()[:12].upper()

    async def submit(self, xml: bytes) -> Submission:
        now = self._now()
        code, technical = self._decide(xml)
        token = hashlib.sha256(xml + now.isoformat().encode()).hexdigest()[:10].upper()
        session_ref = f"{now:%Y%m%d}-SO-{SIM_PREFIX}{token}"
        invoice_ref = f"{now:%Y%m%d}-EE-{SIM_PREFIX}-{code}-{technical or token}"
        return Submission(session_ref, invoice_ref, now)

    @staticmethod
    def _parse(invoice_ref: str) -> tuple[int, str]:
        try:
            _, _, prefix, code, technical = invoice_ref.split("-")
            if prefix != SIM_PREFIX:
                raise ValueError(prefix)
            return int(code), technical
        except ValueError as exc:
            raise KsefBadRequestError("Nieznany numer referencyjny faktury.", 400) from exc

    async def outcome(self, submission: Submission) -> Outcome:
        code, technical = self._parse(submission.invoice_ref)
        ready_at = submission.submitted_at + self._delay
        if self._now() < ready_at:
            return outcome_from_status(150, "", [])
        if code != 200:
            details = (
                ["Dokument niezgodny ze schematem FA(3) (symulator)."]
                if code == 430
                else [f"NIP sprzedawcy różny od NIP kontekstu {self.nip} (symulator)."]
            )
            return outcome_from_status(code, "", details)
        number = ksef_number.make(self.nip, submission.submitted_at.date(), technical)
        return outcome_from_status(200, "", [], ksef_number=number, acquired_at=ready_at)

    async def upo(self, submission: Submission) -> bytes:
        result = await self.outcome(submission)
        if result.ksef_number is None:
            raise KsefBadRequestError("UPO jest dostępne tylko dla przyjętej faktury.", 400)
        acquired = (result.acquired_at or submission.submitted_at).isoformat()
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<!-- UPO wygenerowane przez SYMULATOR KSeF: nie jest dokumentem Ministerstwa "
            "Finansów -->\n"
            '<Potwierdzenie xmlns="http://upo.schematy.mf.gov.pl/KSeF/v4-3">'
            "<NazwaPodmiotuPrzyjmujacego>Symulator KSeF (KSeF Hub)</NazwaPodmiotuPrzyjmujacego>"
            f"<NumerReferencyjnySesji>{escape(submission.session_ref)}</NumerReferencyjnySesji>"
            "<KodFormularza>FA (3)</KodFormularza>"
            f"<Dokument><NipSprzedawcy>{self.nip}</NipSprzedawcy>"
            f"<NumerKSeFDokumentu>{result.ksef_number}</NumerKSeFDokumentu>"
            f"<DataNadaniaNumeruKSeF>{acquired}</DataNadaniaNumeruKSeF>"
            "<TrybWysylki>Online</TrybWysylki></Dokument></Potwierdzenie>\n"
        ).encode()

    # --- purchase invoices -----------------------------------------------------------------

    def _catalog(self) -> list[tuple[PurchaseInvoice, InvoiceData]]:
        """Monthly invoices from each fictional supplier for the last six months."""
        today = self._now().date()
        rng = random.Random(f"{self.nip}-purchases")
        items: list[tuple[PurchaseInvoice, InvoiceData]] = []
        for months_back in range(6, -1, -1):
            month_index = today.year * 12 + today.month - 1 - months_back
            first = dt.date(month_index // 12, month_index % 12 + 1, 1)
            for index, supplier in enumerate(SUPPLIERS):
                day = first + dt.timedelta(days=rng.randint(2, 25))
                if day > today:
                    continue
                products = SUPPLIER_PRODUCTS[supplier.nip]
                lines = [
                    priced_line(p.name, p.unit, Decimal(rng.randint(1, 5)), p.price, p.rate)
                    for p in rng.sample(products, k=rng.randint(1, len(products)))
                ]
                data = with_totals(
                    InvoiceData(
                        number=f"{index + 1}/{day:%m/%Y}/{rng.randint(10, 99)}",
                        issue_date=day,
                        sale_date=day,
                        seller=supplier.party(),
                        buyer=Party(
                            name=DEMO_COMPANY.name,
                            nip=self.nip,
                            address_line1=DEMO_COMPANY.street,
                            address_line2=DEMO_COMPANY.city,
                        ),
                        lines=lines,
                        payment_method=PaymentMethod.TRANSFER,
                        payment_due=day + dt.timedelta(days=14),
                        bank_account=supplier.bank_account,
                    )
                )
                acquired = dt.datetime.combine(day, dt.time(9, 30), tzinfo=dt.UTC)
                technical = hashlib.sha256(f"{supplier.nip}{data.number}".encode()).hexdigest()
                number = ksef_number.make(supplier.nip, day, technical[:12])
                assert data.total_net is not None and data.total_vat is not None
                assert data.total_gross is not None and data.number is not None
                meta = PurchaseInvoice(
                    ksef_number=number,
                    invoice_number=data.number,
                    issue_date=day,
                    acquired_at=acquired,
                    seller_nip=supplier.nip,
                    seller_name=supplier.name,
                    net=float(data.total_net),
                    vat=float(data.total_vat),
                    gross=float(data.total_gross),
                    currency="PLN",
                )
                items.append((meta, data))
        return items

    async def purchases(
        self, date_from: dt.datetime, date_to: dt.datetime
    ) -> list[PurchaseInvoice]:
        return [meta for meta, _ in self._catalog() if date_from <= meta.acquired_at <= date_to]

    async def download(self, ksef_number: str) -> bytes:
        for meta, data in self._catalog():
            if meta.ksef_number == ksef_number:
                return build_fa3(data, created_at=meta.acquired_at, today=meta.issue_date)
        raise KsefBadRequestError("Faktura o podanym numerze KSeF nie istnieje.", 400)
