"""Purchase invoices from the fictional suppliers, addressed to the demo company.

Used by the KSeF simulator (as if they were in KSeF) and by ``ksef-hub seed-purchases``, which
really sends them to the KSeF TEST environment on behalf of the suppliers.
"""

import datetime as dt
import random
from decimal import Decimal

from ksef_hub.demo.companies import DEMO_COMPANY, SUPPLIER_PRODUCTS, SUPPLIERS, Company
from ksef_hub.domain.calc import priced_line, with_totals
from ksef_hub.domain.invoice import InvoiceData, Party, PaymentMethod


def supplier_invoices(
    buyer_nip: str, today: dt.date, months: int = 6
) -> list[tuple[Company, InvoiceData]]:
    """One invoice per supplier per month for the last ``months`` months (deterministic)."""
    rng = random.Random(f"{buyer_nip}-purchases")
    items: list[tuple[Company, InvoiceData]] = []
    for months_back in range(months, -1, -1):
        month_index = today.year * 12 + today.month - 1 - months_back
        first = dt.date(month_index // 12, month_index % 12 + 1, 1)
        for index, supplier in enumerate(SUPPLIERS):
            day = first + dt.timedelta(days=rng.randint(2, 25))
            products = SUPPLIER_PRODUCTS[supplier.nip]
            lines = [
                priced_line(p.name, p.unit, Decimal(rng.randint(1, 5)), p.price, p.rate)
                for p in rng.sample(products, k=rng.randint(1, len(products)))
            ]
            number = f"{index + 1}/{day:%m/%Y}/{rng.randint(10, 99)}"
            if day > today:
                continue
            data = with_totals(
                InvoiceData(
                    number=number,
                    issue_date=day,
                    sale_date=day,
                    seller=supplier.party(),
                    buyer=Party(
                        name=DEMO_COMPANY.name,
                        nip=buyer_nip,
                        address_line1=DEMO_COMPANY.street,
                        address_line2=DEMO_COMPANY.city,
                    ),
                    lines=lines,
                    payment_method=PaymentMethod.TRANSFER,
                    payment_due=day + dt.timedelta(days=14),
                    bank_account=supplier.bank_account,
                )
            )
            items.append((supplier, data))
    return items
