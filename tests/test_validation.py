import datetime as dt
from decimal import Decimal

from factories import TODAY, invoice, line
from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, Party, VatRate
from ksef_hub.domain.validation import Severity, has_errors, rate_totals, validate


def codes(data: InvoiceData, severity: Severity | None = None) -> set[str]:
    return {
        i.code for i in validate(data, today=TODAY) if severity is None or i.severity is severity
    }


def test_valid_invoice_has_no_errors() -> None:
    issues = validate(invoice(), today=TODAY)
    assert not has_errors(issues), issues


def test_required_fields() -> None:
    data = InvoiceData()
    found = {i.field for i in validate(data, today=TODAY) if i.code == "required"}
    assert {"number", "issue_date", "seller.nip", "buyer.name", "lines", "total_gross"} <= found


def test_wrong_seller_nip_checksum() -> None:
    data = invoice()
    data.seller.nip = "5260250275"
    issues = [i for i in validate(data, today=TODAY) if i.field == "seller.nip"]
    assert issues and issues[0].code == "nip_checksum"


def test_foreign_buyer_id_is_not_checked_as_nip() -> None:
    data = invoice(buyer=Party(name="ACME GmbH", nip="DE123456789", country_code="DE"))
    assert "nip_checksum" not in codes(data)


def test_consumer_buyer_without_nip_is_only_a_warning() -> None:
    data = invoice(buyer=Party(name="Jan Kowalski"))
    assert "buyer_without_nip" in codes(data, Severity.WARNING)
    assert not has_errors(validate(data, today=TODAY))


def test_line_net_must_match_quantity_times_price() -> None:
    bad = line().model_copy(update={"net": Decimal("1499.00")})
    assert "line_net_mismatch" in codes(invoice(bad))


def test_line_vat_must_match_rate() -> None:
    bad = line().model_copy(update={"vat": Decimal("300.00")})
    assert "line_vat_mismatch" in codes(invoice(bad))


def test_line_gross_must_be_net_plus_vat() -> None:
    bad = line().model_copy(update={"gross": Decimal("1900.00")})
    assert "line_gross_mismatch" in codes(invoice(bad))


def test_rounding_within_one_grosz_is_accepted() -> None:
    ok = line(quantity="3", price="33.333").model_copy(update={"net": Decimal("100.00")})
    assert "line_net_mismatch" not in codes(invoice(ok))


def test_totals_must_match_lines() -> None:
    data = invoice()
    data.total_net = Decimal("1500.00")
    assert "total_net_mismatch" in codes(data)
    data = invoice()
    data.total_vat = Decimal("340.00")
    assert "total_vat_mismatch" in codes(data)
    data = invoice()
    data.total_gross = Decimal("1951.00")
    assert "total_gross_mismatch" in codes(data)


def test_vat_per_rate_rounding_tolerance() -> None:
    # three lines of 0.33 net at 23%: per line VAT 0.08 each (0.24), per rate 0.23
    items = [line("x", "1", "0.33") for _ in range(3)]
    data = invoice(*items)
    assert data.total_vat == Decimal("0.24")
    assert "total_vat_mismatch" not in codes(data)


def test_exempt_and_reverse_charge_carry_no_vat() -> None:
    data = invoice(line(rate=VatRate.ZW), line("Montaż", "1", "1000", VatRate.OO))
    totals = rate_totals(data.lines)
    assert totals[VatRate.ZW] == (Decimal("1500.00"), Decimal("0.00"))
    assert totals[VatRate.OO] == (Decimal("1000.00"), Decimal("0.00"))
    assert not has_errors(validate(data, today=TODAY))
    assert "missing_exemption_basis" in codes(data, Severity.WARNING)


def test_dates() -> None:
    assert "issue_in_future" in codes(invoice(issue_date=TODAY + dt.timedelta(days=1)))
    assert "due_before_issue" in codes(invoice(payment_due=TODAY - dt.timedelta(days=1)))
    early = invoice(sale_date=TODAY + dt.timedelta(days=61))
    assert "issued_too_early" in codes(early)
    assert "date_range" in codes(invoice(issue_date=dt.date(2005, 12, 31)))
    assert "issued_late" in codes(invoice(sale_date=TODAY - dt.timedelta(days=120)))


def test_currency() -> None:
    assert "currency_code" in codes(invoice(currency="ZŁOTY"))
    assert "missing_exchange_rate" in codes(invoice(currency="eur"), Severity.WARNING)
    assert invoice(currency=" eur ").currency == "EUR"


def test_missing_line_fields() -> None:
    data = invoice(InvoiceLine(quantity=Decimal("-1")))
    found = codes(data)
    assert {"required", "non_positive"} <= found


def test_large_amount_split_payment_warning() -> None:
    data = invoice(line(quantity="100", price="200"))
    assert "split_payment_check" in codes(data, Severity.WARNING)
