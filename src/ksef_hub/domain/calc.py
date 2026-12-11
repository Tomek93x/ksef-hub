"""Computing amounts: a line from quantity and price, invoice totals from lines."""

from decimal import Decimal

from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, VatRate, money
from ksef_hub.domain.validation import line_vat, rate_totals


def priced_line(
    name: str, unit: str, quantity: Decimal, price: Decimal, rate: VatRate
) -> InvoiceLine:
    net = money(quantity * price)
    line = InvoiceLine(
        name=name, unit=unit, quantity=quantity, unit_price_net=price, net=net, vat_rate=rate
    )
    vat = line_vat(line)
    return line.model_copy(update={"vat": vat, "gross": net + vat})


def with_totals(data: InvoiceData) -> InvoiceData:
    """Totals as FA(3) expects them: VAT computed per rate on the rate totals."""
    totals = rate_totals(data.lines)
    net = money(sum((n for n, _ in totals.values()), Decimal("0")))
    vat = money(sum((v for _, v in totals.values()), Decimal("0")))
    return data.model_copy(update={"total_net": net, "total_vat": vat, "total_gross": net + vat})
