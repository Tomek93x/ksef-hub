"""FA(3) XML (schema ``FA (3)`` version ``1-0E``) from a validated :class:`InvoiceData`.

Scope: a basic VAT invoice (``RodzajFaktury = VAT``) with lines, per-rate summary, payment
terms and bank account. Corrections, advance invoices, margin schemes, third parties and
attachments are out of scope (the validator keeps such drafts from reaching the builder).

Per-rate summary fields follow the XSD annotations:
23/22% → P_13_1/P_14_1, 8/7% → P_13_2/P_14_2, 5% → P_13_3/P_14_3, 4/3% → P_13_4/P_14_4,
0% domestic → P_13_6_1, 0% WDT → P_13_6_2, 0% export → P_13_6_3, exempt → P_13_7,
outside Poland → P_13_8, art. 100 ust. 1 pkt 4 → P_13_9, reverse charge → P_13_10.
"""

import datetime as dt
from decimal import Decimal

from lxml import etree

from ksef_hub.domain.invoice import InvoiceData, VatRate, money
from ksef_hub.domain.validation import has_errors, rate_totals, validate
from ksef_hub.fa3.schema import FA3_NAMESPACE

SYSTEM_INFO = "KSeF Hub"
DEFAULT_EXEMPTION_BASIS = "art. 43 ust. 1 ustawy o VAT"

# rate -> (net field, vat field or None, vat-in-PLN field or None)
_RATE_FIELDS: dict[VatRate, tuple[str, str | None, str | None]] = {
    VatRate.R23: ("P_13_1", "P_14_1", "P_14_1W"),
    VatRate.R22: ("P_13_1", "P_14_1", "P_14_1W"),
    VatRate.R8: ("P_13_2", "P_14_2", "P_14_2W"),
    VatRate.R7: ("P_13_2", "P_14_2", "P_14_2W"),
    VatRate.R5: ("P_13_3", "P_14_3", "P_14_3W"),
    VatRate.R4: ("P_13_4", "P_14_4", "P_14_4W"),
    VatRate.R3: ("P_13_4", "P_14_4", "P_14_4W"),
    VatRate.R0_KR: ("P_13_6_1", None, None),
    VatRate.R0_WDT: ("P_13_6_2", None, None),
    VatRate.R0_EX: ("P_13_6_3", None, None),
    VatRate.ZW: ("P_13_7", None, None),
    VatRate.NP_I: ("P_13_8", None, None),
    VatRate.NP_II: ("P_13_9", None, None),
    VatRate.OO: ("P_13_10", None, None),
}
# XSD order of the summary elements.
_SUMMARY_ORDER = [
    "P_13_1", "P_14_1", "P_14_1W",
    "P_13_2", "P_14_2", "P_14_2W",
    "P_13_3", "P_14_3", "P_14_3W",
    "P_13_4", "P_14_4", "P_14_4W",
    "P_13_6_1", "P_13_6_2", "P_13_6_3",
    "P_13_7", "P_13_8", "P_13_9", "P_13_10",
]  # fmt: skip


class InvoiceNotReadyError(ValueError):
    """The draft still has validation errors."""


def _q(tag: str) -> str:
    return f"{{{FA3_NAMESPACE}}}{tag}"


def _sub(parent: etree._Element, tag: str, text: str | None = None) -> etree._Element:
    element = etree.SubElement(parent, _q(tag))
    if text is not None:
        element.text = text
    return element


def _amount(value: Decimal) -> str:
    return f"{money(value):f}"


def _number(value: Decimal, places: int) -> str:
    """Plain decimal (no exponent) with at most ``places`` fraction digits."""
    quantized = value.quantize(Decimal(1).scaleb(-places)).normalize()
    text = f"{quantized:f}"
    return text if "." not in text else text.rstrip("0").rstrip(".")


def _summary(data: InvoiceData) -> dict[str, Decimal]:
    fields: dict[str, Decimal] = {}
    for rate, (net, vat) in rate_totals(data.lines).items():
        net_field, vat_field, vat_pln_field = _RATE_FIELDS[rate]
        fields[net_field] = fields.get(net_field, Decimal("0")) + net
        if vat_field:
            fields[vat_field] = fields.get(vat_field, Decimal("0")) + vat
            if vat_pln_field and data.currency != "PLN" and data.exchange_rate is not None:
                pln = money(vat * data.exchange_rate)
                fields[vat_pln_field] = fields.get(vat_pln_field, Decimal("0")) + pln
    return fields


def _address(parent: etree._Element, tag: str, line1: str, line2: str | None, country: str) -> None:
    address = _sub(parent, tag)
    _sub(address, "KodKraju", country)
    _sub(address, "AdresL1", line1)
    if line2:
        _sub(address, "AdresL2", line2)


def _seller(root: etree._Element, data: InvoiceData) -> None:
    seller = data.seller
    podmiot = _sub(root, "Podmiot1")
    ids = _sub(podmiot, "DaneIdentyfikacyjne")
    _sub(ids, "NIP", seller.nip)
    _sub(ids, "Nazwa", seller.name)
    _address(podmiot, "Adres", seller.address_line1 or "", seller.address_line2, "PL")


def _buyer(root: etree._Element, data: InvoiceData) -> None:
    buyer = data.buyer
    podmiot = _sub(root, "Podmiot2")
    ids = _sub(podmiot, "DaneIdentyfikacyjne")
    if buyer.nip and buyer.country_code == "PL":
        _sub(ids, "NIP", buyer.nip)
    elif buyer.nip:
        _sub(ids, "KodKraju", buyer.country_code)
        _sub(ids, "NrID", buyer.nip)
    else:
        _sub(ids, "BrakID", "1")
    _sub(ids, "Nazwa", buyer.name)
    if buyer.address_line1:
        _address(podmiot, "Adres", buyer.address_line1, buyer.address_line2, buyer.country_code)
    _sub(podmiot, "JST", "2")  # not a subordinate unit of local government
    _sub(podmiot, "GV", "2")  # not a VAT group member


def _annotations(fa: etree._Element, data: InvoiceData) -> None:
    adnotacje = _sub(fa, "Adnotacje")
    rates = {line.vat_rate for line in data.lines}
    _sub(adnotacje, "P_16", "2")  # cash accounting: no
    _sub(adnotacje, "P_17", "2")  # self-billing: no
    _sub(adnotacje, "P_18", "1" if VatRate.OO in rates else "2")  # reverse charge
    _sub(adnotacje, "P_18A", "2")  # split payment
    zwolnienie = _sub(adnotacje, "Zwolnienie")
    if VatRate.ZW in rates:
        _sub(zwolnienie, "P_19", "1")
        _sub(zwolnienie, "P_19A", data.exemption_basis or DEFAULT_EXEMPTION_BASIS)
    else:
        _sub(zwolnienie, "P_19N", "1")
    _sub(_sub(adnotacje, "NoweSrodkiTransportu"), "P_22N", "1")
    _sub(adnotacje, "P_23", "2")  # simplified triangular procedure: no
    _sub(_sub(adnotacje, "PMarzy"), "P_PMarzyN", "1")


def _lines(fa: etree._Element, data: InvoiceData) -> None:
    for number, line in enumerate(data.lines, start=1):
        row = _sub(fa, "FaWiersz")
        _sub(row, "NrWierszaFa", str(number))
        _sub(row, "P_7", line.name)
        if line.unit:
            _sub(row, "P_8A", line.unit)
        if line.quantity is not None:
            _sub(row, "P_8B", _number(line.quantity, 6))
        if line.unit_price_net is not None:
            _sub(row, "P_9A", _number(line.unit_price_net, 8))
        assert line.net is not None and line.vat_rate is not None  # checked by validate()
        _sub(row, "P_11", _amount(line.net))
        _sub(row, "P_12", line.vat_rate.value)
        if data.currency != "PLN" and data.exchange_rate is not None:
            _sub(row, "KursWaluty", _number(data.exchange_rate, 6))


def _payment(fa: etree._Element, data: InvoiceData) -> None:
    if data.payment_due is None and data.payment_method is None and not data.bank_account:
        return
    platnosc = _sub(fa, "Platnosc")
    if data.payment_due is not None:
        _sub(_sub(platnosc, "TerminPlatnosci"), "Termin", data.payment_due.isoformat())
    if data.payment_method is not None:
        _sub(platnosc, "FormaPlatnosci", data.payment_method.value)
    if data.bank_account:
        _sub(_sub(platnosc, "RachunekBankowy"), "NrRB", data.bank_account)


def build_fa3(
    data: InvoiceData, *, created_at: dt.datetime | None = None, today: dt.date | None = None
) -> bytes:
    """FA(3) XML for a draft without validation errors (raises :class:`InvoiceNotReadyError`)."""
    issues = validate(data, today=today)
    if has_errors(issues):
        raise InvoiceNotReadyError("; ".join(f"{i.field}: {i.message}" for i in issues))
    assert data.issue_date is not None and data.number is not None and data.total_gross is not None
    created = (created_at or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)

    root = etree.Element(_q("Faktura"), nsmap={None: FA3_NAMESPACE})
    header = _sub(root, "Naglowek")
    form = _sub(header, "KodFormularza", "FA")
    form.set("kodSystemowy", "FA (3)")
    form.set("wersjaSchemy", "1-0E")
    _sub(header, "WariantFormularza", "3")
    _sub(header, "DataWytworzeniaFa", created.strftime("%Y-%m-%dT%H:%M:%SZ"))
    _sub(header, "SystemInfo", SYSTEM_INFO)
    _seller(root, data)
    _buyer(root, data)

    fa = _sub(root, "Fa")
    _sub(fa, "KodWaluty", data.currency)
    _sub(fa, "P_1", data.issue_date.isoformat())
    if data.place_of_issue:
        _sub(fa, "P_1M", data.place_of_issue)
    _sub(fa, "P_2", data.number)
    if data.sale_date is not None:
        _sub(fa, "P_6", data.sale_date.isoformat())
    summary = _summary(data)
    for field in _SUMMARY_ORDER:
        if field in summary:
            _sub(fa, field, _amount(summary[field]))
    _sub(fa, "P_15", _amount(data.total_gross))
    _annotations(fa, data)
    _sub(fa, "RodzajFaktury", "VAT")
    _lines(fa, data)
    _payment(fa, data)
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True))
