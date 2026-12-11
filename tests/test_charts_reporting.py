import datetime as dt
from decimal import Decimal

from ksef_hub.models import Invoice
from ksef_hub.services.reporting import InvoiceFilters, Month, invoices_csv, month_starts
from ksef_hub.web.charts import column_path, nice_step, sales_purchases_chart, vat_chart
from ksef_hub.web.templating import compact_money, money


def months() -> list[Month]:
    items = []
    for i, start in enumerate(month_starts(dt.date(2026, 12, 11), 6)):
        m = Month(start, sales_net=Decimal(1000 * (i + 1)), purchases_net=Decimal(500))
        m.vat_due = Decimal(-300) if i == 0 else Decimal(200 * i)
        items.append(m)
    return items


def test_month_starts_cross_year() -> None:
    starts = month_starts(dt.date(2026, 2, 15), 3)
    assert starts == [dt.date(2025, 12, 1), dt.date(2026, 1, 1), dt.date(2026, 2, 1)]


def test_nice_ticks() -> None:
    assert nice_step(6000) == 2000
    assert nice_step(950) == 250
    assert nice_step(1) == 0.25


def test_grouped_columns_respect_mark_specs() -> None:
    chart = sales_purchases_chart(months())
    assert len(chart.bars) == 12 and not chart.empty
    assert all(bar.width <= 24 for bar in chart.bars)
    first_sales, first_purchases = chart.bars[0], chart.bars[1]
    assert abs(first_purchases.x - (first_sales.x + first_sales.width) - 2) < 1e-6  # 2px gap
    assert any(t.zero for t in chart.ticks)
    assert "sprzedaż netto" in first_sales.tooltip and "zł" in first_sales.tooltip


def test_negative_vat_goes_below_zero_line() -> None:
    chart = vat_chart(months())
    zero = next(t.y for t in chart.ticks if t.zero)
    negative = chart.bars[0]
    assert negative.y >= zero - 0.01  # starts at the baseline, extends down
    assert column_path(0, 50, 100, 10).startswith("M0.0,100.0")  # square baseline
    assert column_path(0, 100, 100, 10) == ""  # zero height: no mark


def test_empty_chart() -> None:
    assert vat_chart([Month(dt.date(2026, 12, 1))]).empty


def test_formatting() -> None:
    assert money(Decimal("1234567.5"), "zł") == "1 234 567,50 zł"
    assert compact_money(25000) == "25 tys."
    assert compact_money(2500) == "2 500"


def test_filters_parse_invalid_input_safely() -> None:
    f = InvoiceFilters.parse(direction="x", status="accepted", date_from="zła", page="-3", q=" FV ")
    assert f.direction is None and f.status == "accepted" and f.date_from is None
    assert f.page == 1 and f.q == "FV" and f.active
    assert f.query_params(page=2) == {"status": "accepted", "q": "FV", "page": "2"}


def test_csv_neutralises_formulas() -> None:
    invoice = Invoice(
        number="=HYPERLINK(\"http://x\")", seller_name="@SUM(A1)", buyer_name="Firma",
        direction="sale", status="draft", currency="PLN", total_net=Decimal("-10.00"),
    )  # fmt: skip
    text = invoices_csv([invoice])
    assert text.startswith("﻿numer;")
    row = text.splitlines()[1]
    assert row.startswith("\"'=HYPERLINK") and ";'@SUM(A1);" in row
    assert ";-10.00;" in row  # numbers stay numbers
