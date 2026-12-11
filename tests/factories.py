"""Test data builders."""

import datetime as dt
from decimal import Decimal

from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, Party, PaymentMethod, VatRate

SELLER_NIP = "5260250274"  # valid checksum, fictional for tests
BUYER_NIP = "7740001454"
TODAY = dt.date(2026, 12, 10)


def line(
    name: str = "Usługa programistyczna",
    quantity: str = "10",
    price: str = "150.00",
    rate: VatRate = VatRate.R23,
    unit: str = "h",
) -> InvoiceLine:
    net = (Decimal(quantity) * Decimal(price)).quantize(Decimal("0.01"))
    vat = (
        (net * rate.percent / 100).quantize(Decimal("0.01"))
        if rate.percent is not None
        else Decimal("0.00")
    )
    return InvoiceLine(
        name=name,
        unit=unit,
        quantity=Decimal(quantity),
        unit_price_net=Decimal(price),
        net=net,
        vat_rate=rate,
        vat=vat,
        gross=net + vat,
    )


def invoice(*lines: InvoiceLine, **overrides: object) -> InvoiceData:
    items = list(lines) or [line(), line("Książka", "1", "100.00", VatRate.R5, "szt.")]
    net = sum((ln.net or Decimal(0) for ln in items), Decimal("0.00"))
    vat = sum((ln.vat or Decimal(0) for ln in items), Decimal("0.00"))
    data = InvoiceData(
        number="FV/2026/12/001",
        issue_date=TODAY,
        sale_date=TODAY,
        place_of_issue="Warszawa",
        seller=Party(
            name="Demo Sprzedawca Sp. z o.o.",
            nip=SELLER_NIP,
            address_line1="ul. Testowa 1",
            address_line2="00-001 Warszawa",
        ),
        buyer=Party(
            name="Demo Nabywca S.A.",
            nip=BUYER_NIP,
            address_line1="ul. Próbna 2",
            address_line2="30-001 Kraków",
        ),
        lines=items,
        total_net=net,
        total_vat=vat,
        total_gross=net + vat,
        payment_method=PaymentMethod.TRANSFER,
        payment_due=TODAY + dt.timedelta(days=14),
        bank_account="61109010140000071219812874",
    )
    return InvoiceData.model_validate({**data.model_dump(), **overrides})
