import datetime as dt
from decimal import Decimal

import pytest
from lxml import etree

from factories import TODAY, invoice, line
from ksef_hub.domain.invoice import Party, VatRate
from ksef_hub.fa3.builder import InvoiceNotReadyError, build_fa3
from ksef_hub.fa3.schema import FA3_NAMESPACE, validate_fa3

NS = {"f": FA3_NAMESPACE}
CREATED = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)


def build(data: object) -> etree._Element:
    xml = build_fa3(data, created_at=CREATED, today=TODAY)  # type: ignore[arg-type]
    errors = validate_fa3(xml)
    assert errors == [], errors
    return etree.fromstring(xml)


def text(root: etree._Element, path: str) -> str | None:
    node = root.find(path, NS)
    return None if node is None else node.text


def test_basic_invoice_is_valid_against_xsd() -> None:
    root = build(invoice())
    assert root.find("f:Naglowek/f:KodFormularza", NS).get("kodSystemowy") == "FA (3)"
    assert text(root, "f:Naglowek/f:DataWytworzeniaFa") == "2026-12-10T12:00:00Z"
    assert text(root, "f:Podmiot1/f:DaneIdentyfikacyjne/f:NIP") == "5260250274"
    assert text(root, "f:Fa/f:P_13_1") == "1500.00"
    assert text(root, "f:Fa/f:P_14_1") == "345.00"
    assert text(root, "f:Fa/f:P_13_3") == "100.00"
    assert text(root, "f:Fa/f:P_14_3") == "5.00"
    assert text(root, "f:Fa/f:P_15") == "1950.00"
    assert text(root, "f:Fa/f:Platnosc/f:FormaPlatnosci") == "6"
    rows = root.findall("f:Fa/f:FaWiersz", NS)
    assert [text(r, "f:P_12") for r in rows] == ["23", "5"]
    assert text(rows[0], "f:P_8B") == "10"
    assert text(rows[0], "f:P_9A") == "150"


def test_same_bucket_rates_are_summed() -> None:
    root = build(invoice(line(rate=VatRate.R8), line("Woda", "2", "10.00", VatRate.R7)))
    assert text(root, "f:Fa/f:P_13_2") == "1520.00"
    assert text(root, "f:Fa/f:P_14_2") == "121.40"


def test_exempt_line_sets_exemption_annotation() -> None:
    root = build(invoice(line(rate=VatRate.ZW), exemption_basis="art. 43 ust. 1 pkt 26"))
    assert text(root, "f:Fa/f:P_13_7") == "1500.00"
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19") == "1"
    assert text(root, "f:Fa/f:Adnotacje/f:Zwolnienie/f:P_19A") == "art. 43 ust. 1 pkt 26"
    assert root.find("f:Fa/f:P_14_1", NS) is None


def test_reverse_charge_marks_p18() -> None:
    root = build(invoice(line(rate=VatRate.OO)))
    assert text(root, "f:Fa/f:P_13_10") == "1500.00"
    assert text(root, "f:Fa/f:Adnotacje/f:P_18") == "1"


@pytest.mark.parametrize(
    ("rate", "field"),
    [
        (VatRate.R0_KR, "P_13_6_1"),
        (VatRate.R0_WDT, "P_13_6_2"),
        (VatRate.R0_EX, "P_13_6_3"),
        (VatRate.NP_I, "P_13_8"),
        (VatRate.NP_II, "P_13_9"),
        (VatRate.R4, "P_13_4"),
    ],
)
def test_rate_fields(rate: VatRate, field: str) -> None:
    root = build(invoice(line(rate=rate)))
    assert text(root, f"f:Fa/f:{field}") == "1500.00"


def test_consumer_and_foreign_buyers() -> None:
    root = build(invoice(buyer=Party(name="Jan Kowalski")))
    assert text(root, "f:Podmiot2/f:DaneIdentyfikacyjne/f:BrakID") == "1"
    root = build(invoice(buyer=Party(name="ACME GmbH", nip="DE123", country_code="DE")))
    assert text(root, "f:Podmiot2/f:DaneIdentyfikacyjne/f:KodKraju") == "DE"
    assert text(root, "f:Podmiot2/f:DaneIdentyfikacyjne/f:NrID") == "DE123"


def test_foreign_currency_vat_in_pln() -> None:
    root = build(invoice(currency="EUR", exchange_rate=Decimal("4.2512")))
    assert text(root, "f:Fa/f:KodWaluty") == "EUR"
    assert text(root, "f:Fa/f:P_14_1W") == "1466.66"
    assert text(root, "f:Fa/f:FaWiersz/f:KursWaluty") == "4.2512"


def test_optional_payment_section_is_omitted() -> None:
    root = build(invoice(payment_method=None, payment_due=None, bank_account=None))
    assert root.find("f:Fa/f:Platnosc", NS) is None


def test_invalid_draft_is_refused() -> None:
    data = invoice()
    data.seller.nip = "1111111112"
    with pytest.raises(InvoiceNotReadyError, match=r"seller\.nip"):
        build_fa3(data, today=TODAY)


def test_xsd_reports_errors() -> None:
    xml = build_fa3(invoice(), created_at=CREATED, today=TODAY)
    broken = xml.replace(b"<P_15>1950.00</P_15>", b"<P_15>1950.001</P_15>")
    errors = validate_fa3(broken)
    assert errors and "P_15" in errors[0].message
    assert validate_fa3(b"<not-xml")[0].message.startswith("Niepoprawny XML")
