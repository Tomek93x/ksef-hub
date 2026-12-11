"""Read an FA(3) document (e.g. a purchase invoice downloaded from KSeF) into InvoiceData.

Covers the fields the builder writes; line VAT and gross are not in FA(3), so they are computed
from the net value and the rate.
"""

import datetime as dt
from decimal import Decimal, InvalidOperation

from lxml import etree

from ksef_hub.domain.calc import priced_line
from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, Party, PaymentMethod, VatRate, money
from ksef_hub.domain.validation import line_vat
from ksef_hub.fa3.schema import FA3_NAMESPACE

NS = {"f": FA3_NAMESPACE}
_NET_FIELDS = ("P_13_1", "P_13_2", "P_13_3", "P_13_4", "P_13_5", "P_13_6_1", "P_13_6_2",
               "P_13_6_3", "P_13_7", "P_13_8", "P_13_9", "P_13_10", "P_13_11")  # fmt: skip
_VAT_FIELDS = ("P_14_1", "P_14_2", "P_14_3", "P_14_4", "P_14_5")


class Fa3ParseError(ValueError):
    pass


def _text(node: etree._Element, path: str) -> str | None:
    found = node.find(path, NS)
    return found.text.strip() if found is not None and found.text else None


def _decimal(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _date(value: str | None) -> dt.date | None:
    return dt.date.fromisoformat(value) if value else None


def _party(node: etree._Element | None) -> Party:
    if node is None:
        return Party()
    ids = node.find("f:DaneIdentyfikacyjne", NS)
    nip = _text(ids, "f:NIP") if ids is not None else None
    foreign = _text(ids, "f:NrID") if ids is not None else None
    foreign_country = _text(ids, "f:KodKraju") if ids is not None else None
    return Party(
        name=_text(ids, "f:Nazwa") if ids is not None else None,
        nip=nip or foreign,
        address_line1=_text(node, "f:Adres/f:AdresL1"),
        address_line2=_text(node, "f:Adres/f:AdresL2"),
        country_code=foreign_country if foreign and not nip and foreign_country else "PL",
    )


def _line(row: etree._Element) -> InvoiceLine:
    rate_text = _text(row, "f:P_12")
    try:
        rate = VatRate(rate_text) if rate_text else None
    except ValueError:
        rate = None
    net = _decimal(_text(row, "f:P_11"))
    quantity = _decimal(_text(row, "f:P_8B"))
    price = _decimal(_text(row, "f:P_9A"))
    name = _text(row, "f:P_7")
    unit = _text(row, "f:P_8A")
    if net is not None and quantity is not None and price is not None and rate is not None:
        line = priced_line(name or "", unit or "", quantity, price, rate)
        if line.net != money(net):  # keep the document's own net value
            vat = line_vat(line.model_copy(update={"net": money(net)}))
            line = line.model_copy(
                update={"net": money(net), "vat": vat, "gross": money(net) + vat}
            )
        return line.model_copy(update={"name": name, "unit": unit})
    line = InvoiceLine(
        name=name, unit=unit, quantity=quantity, unit_price_net=price, net=net, vat_rate=rate
    )
    if net is not None and rate is not None:
        vat = line_vat(line)
        line = line.model_copy(update={"vat": vat, "gross": money(net) + vat})
    return line


def parse_fa3(xml: bytes) -> InvoiceData:
    parser = etree.XMLParser(no_network=True, resolve_entities=False)
    try:
        root = etree.fromstring(xml, parser)
    except etree.XMLSyntaxError as exc:
        raise Fa3ParseError(f"Niepoprawny XML: {exc}") from exc
    if etree.QName(root).namespace != FA3_NAMESPACE or etree.QName(root).localname != "Faktura":
        raise Fa3ParseError("To nie jest dokument FA(3).")
    fa = root.find("f:Fa", NS)
    if fa is None:
        raise Fa3ParseError("Brak sekcji Fa.")
    nets = [d for f in _NET_FIELDS if (d := _decimal(_text(fa, f"f:{f}"))) is not None]
    vats = [d for f in _VAT_FIELDS if (d := _decimal(_text(fa, f"f:{f}"))) is not None]
    method = _text(fa, "f:Platnosc/f:FormaPlatnosci")
    return InvoiceData(
        number=_text(fa, "f:P_2"),
        issue_date=_date(_text(fa, "f:P_1")),
        sale_date=_date(_text(fa, "f:P_6")),
        place_of_issue=_text(fa, "f:P_1M"),
        seller=_party(root.find("f:Podmiot1", NS)),
        buyer=_party(root.find("f:Podmiot2", NS)),
        currency=_text(fa, "f:KodWaluty") or "PLN",
        lines=[_line(row) for row in fa.findall("f:FaWiersz", NS)],
        total_net=money(sum(nets, Decimal(0))) if nets else None,
        total_vat=money(sum(vats, Decimal(0))) if nets else None,
        total_gross=_decimal(_text(fa, "f:P_15")),
        payment_method=PaymentMethod(method)
        if method in {m.value for m in PaymentMethod}
        else None,
        payment_due=_date(_text(fa, "f:Platnosc/f:TerminPlatnosci/f:Termin")),
        bank_account=_text(fa, "f:Platnosc/f:RachunekBankowy/f:NrRB"),
        exemption_basis=_text(fa, "f:Adnotacje/f:Zwolnienie/f:P_19A"),
    )
