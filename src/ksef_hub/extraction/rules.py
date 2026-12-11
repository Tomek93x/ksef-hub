"""Rule-based extractor (provider ``fake``): regular expressions over the invoice text.

Deterministic and offline: used in tests and as the fallback without a Gemini key. It reads the
demo sample invoices well and typical Polish invoices partially; confidence reflects how a value
was found (labelled value, checksum-valid NIP, computed from other fields).
"""

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from ksef_hub.domain import nip as nip_rules
from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, Party, PaymentMethod, VatRate, money
from ksef_hub.extraction.base import ExtractionError, ExtractionResult
from ksef_hub.extraction.text import ExtractedText

AMOUNT = r"-?\d{1,3}(?:[  ]\d{3})*(?:[.,]\d{2})|-?\d+(?:[.,]\d{2})"
DATE = r"\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2}"
LABELLED = 0.9
NIP_VALID = 0.97
NIP_INVALID = 0.4
COMPUTED = 0.6

_ROW = re.compile(
    rf"^\s*(?P<no>\d+)[.)]?\s+(?P<name>.+?)\s+(?P<qty>\d+(?:[.,]\d+)?)\s+(?P<unit>[^\s\d]\S*)\s+"
    rf"(?P<price>{AMOUNT})\s+(?P<net>{AMOUNT})\s+(?P<rate>\d{{1,2}}\s?%|zw\.?|np\.?|o\.?o\.?)\s+"
    rf"(?P<vat>{AMOUNT})\s+(?P<gross>{AMOUNT})\s*$",
    re.IGNORECASE,
)
_PAYMENT_WORDS = {
    "przelew": PaymentMethod.TRANSFER,
    "gotówka": PaymentMethod.CASH,
    "gotowka": PaymentMethod.CASH,
    "karta": PaymentMethod.CARD,
    "kredyt": PaymentMethod.CREDIT,
    "czek": PaymentMethod.CHEQUE,
    "bon": PaymentMethod.VOUCHER,
    "blik": PaymentMethod.MOBILE,
    "mobil": PaymentMethod.MOBILE,
}


def parse_amount(value: str) -> Decimal | None:
    cleaned = value.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return money(Decimal(cleaned))
    except InvalidOperation:
        return None


def parse_date(value: str) -> dt.date | None:
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def parse_rate(value: str) -> VatRate | None:
    token = value.lower().replace(" ", "").rstrip("%").rstrip(".")
    if token.isdigit():
        if token == "0":
            return VatRate.R0_KR
        try:
            return VatRate(token)
        except ValueError:
            return None
    return {"zw": VatRate.ZW, "np": VatRate.NP_I, "o.o": VatRate.OO, "oo": VatRate.OO}.get(token)


class _Reader:
    def __init__(self, text: str) -> None:
        self.text = text
        self.lines = [ln.strip() for ln in text.splitlines()]
        self.confidence: dict[str, float] = {}

    def labelled(self, field: str, pattern: str, value: str = r"(.+)") -> str | None:
        match = re.search(rf"(?im)^\s*(?:{pattern})\s*[:.]?\s*{value}\s*$", self.text)
        if not match:
            return None
        self.confidence[field] = LABELLED
        return match.group(1).strip()

    def block(self, label: str) -> list[str]:
        """Lines after a heading such as ``Sprzedawca:`` up to the next empty/heading line."""
        for i, line in enumerate(self.lines):
            if re.fullmatch(rf"(?i)(?:{label})\s*:?", line):
                block: list[str] = []
                for nxt in self.lines[i + 1 : i + 7]:
                    if not nxt or re.match(r"(?i)(nabywca|sprzedawca|odbiorca|lp\.?)\b", nxt):
                        break
                    block.append(nxt)
                return block
        return []


def _party(reader: _Reader, prefix: str, label: str) -> Party:
    lines = reader.block(label)
    party = Party()
    rest: list[str] = []
    for line in lines:
        match = re.search(r"(?i)NIP\s*:?\s*((?:PL)?[\d\s-]{10,16})", line)
        if match and party.nip is None:
            party.nip = nip_rules.normalize(match.group(1))
            valid = nip_rules.is_valid(party.nip)
            reader.confidence[f"{prefix}.nip"] = NIP_VALID if valid else NIP_INVALID
        else:
            rest.append(line)
    if rest:
        party.name = rest[0]
        reader.confidence[f"{prefix}.name"] = LABELLED
    if len(rest) > 1:
        party.address_line1 = rest[1]
        reader.confidence[f"{prefix}.address_line1"] = 0.8
    if len(rest) > 2:
        party.address_line2 = rest[2]
        reader.confidence[f"{prefix}.address_line2"] = 0.8
    return party


def _lines(reader: _Reader) -> list[InvoiceLine]:
    items: list[InvoiceLine] = []
    for raw in reader.lines:
        match = _ROW.match(raw)
        if not match:
            continue
        index = len(items)
        qty = parse_amount(match["qty"]) if "," in match["qty"] or "." in match["qty"] else None
        line = InvoiceLine(
            name=match["name"].strip(),
            quantity=qty if qty is not None else Decimal(match["qty"]),
            unit=match["unit"],
            unit_price_net=parse_amount(match["price"]),
            net=parse_amount(match["net"]),
            vat_rate=parse_rate(match["rate"]),
            vat=parse_amount(match["vat"]),
            gross=parse_amount(match["gross"]),
        )
        items.append(line)
        for field in ("name", "quantity", "unit", "unit_price_net", "net", "vat", "gross"):
            reader.confidence[f"lines.{index}.{field}"] = 0.85
        reader.confidence[f"lines.{index}.vat_rate"] = 0.85 if line.vat_rate else 0.3
    return items


def _amount(reader: _Reader, field: str, labels: str) -> Decimal | None:
    value = reader.labelled(field, labels, rf"({AMOUNT})(?:\s*[A-Z]{{3}}|\s*zł)?")
    return parse_amount(value) if value else None


def extract_rules(text: str) -> ExtractionResult:
    if len(text.strip()) < 20:
        raise ExtractionError("Za mało tekstu do odczytania faktury.")
    reader = _Reader(text)
    data = InvoiceData()
    number = reader.labelled(
        "number", r"faktura(?:\s+vat)?\s+(?:nr|numer)|nr\s+faktury|numer faktury"
    )
    data.number = number
    for field, labels in (
        ("issue_date", r"data wystawienia"),
        ("sale_date", r"data (?:sprzedaży|dostawy|wykonania usługi)"),
        ("payment_due", r"termin płatności|termin zapłaty"),
    ):
        raw = reader.labelled(field, labels, rf"({DATE})")
        setattr(data, field, parse_date(raw) if raw else None)
    data.place_of_issue = reader.labelled("place_of_issue", r"miejsce wystawienia")
    data.seller = _party(reader, "seller", r"sprzedawca|wystawca|sprzedający")
    data.buyer = _party(reader, "buyer", r"nabywca|kupujący")
    data.lines = _lines(reader)
    data.total_net = _amount(reader, "total_net", r"razem netto|suma netto|wartość netto razem")
    data.total_vat = _amount(reader, "total_vat", r"razem vat|suma vat|kwota vat razem")
    data.total_gross = _amount(reader, "total_gross", r"razem brutto|do zapłaty|suma brutto")
    currency = re.search(r"(?i)razem brutto\s*:?\s*[\d\s,.]+\s*([A-Z]{3})\b", text)
    if currency:
        data.currency = currency.group(1).upper()
        reader.confidence["currency"] = LABELLED
    elif re.search(r"\bzł\b|\bPLN\b", text):
        reader.confidence["currency"] = 0.7
    method = reader.labelled("payment_method", r"forma płatności|sposób płatności")
    if method:
        data.payment_method = next(
            (pm for word, pm in _PAYMENT_WORDS.items() if word in method.lower()), None
        )
        if data.payment_method is None:
            reader.confidence.pop("payment_method", None)
    account = reader.labelled(
        "bank_account", r"nr rachunku|numer rachunku|konto", r"((?:PL)?[\d ]{26,40})"
    )
    data.bank_account = account

    # Fill totals from lines when the summary is missing (lower confidence).
    if data.lines and data.total_net is None:
        data.total_net = money(sum((ln.net or Decimal(0) for ln in data.lines), Decimal(0)))
        reader.confidence["total_net"] = COMPUTED
    if data.lines and data.total_vat is None:
        data.total_vat = money(sum((ln.vat or Decimal(0) for ln in data.lines), Decimal(0)))
        reader.confidence["total_vat"] = COMPUTED
    if data.total_gross is None and data.total_net is not None and data.total_vat is not None:
        data.total_gross = data.total_net + data.total_vat
        reader.confidence["total_gross"] = COMPUTED
    data = InvoiceData.model_validate(data.model_dump())  # re-run normalising validators
    return ExtractionResult(data, reader.confidence, "rules-v1")


class RuleBasedExtractor:
    name = "fake"

    async def extract(self, source: ExtractedText) -> ExtractionResult:
        if not source.text.strip():
            raise ExtractionError(
                "Brak tekstu w dokumencie (skan bez OCR). Odczyt obrazu wymaga Gemini."
            )
        return extract_rules(source.text)
