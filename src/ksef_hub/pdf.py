"""PDF documents: an invoice printout (demo samples, export) and the invoice list report.

fpdf2 with the bundled DejaVu Sans font (Polish characters). The invoice layout keeps one
labelled value per line and one table row per line, so text extracted from these PDFs is easy to
read back (the rule-based extractor relies on it for the demo samples).
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from importlib import resources
from pathlib import Path

from fpdf import FPDF

from ksef_hub.domain.invoice import InvoiceData, money
from ksef_hub.domain.validation import rate_totals

FONT_DIR = Path(str(resources.files("ksef_hub.assets") / "fonts"))


def amount(value: Decimal | None) -> str:
    """Polish notation with a decimal comma and no thousands separator (``2160,00``)."""
    return "" if value is None else f"{money(value):f}".replace(".", ",")


def quantity(value: Decimal | None) -> str:
    if value is None:
        return ""
    text = f"{value.normalize():f}"
    return text.replace(".", ",")


def date_pl(value: dt.date | None) -> str:
    return "" if value is None else value.strftime("%d.%m.%Y")


def nip_pl(value: str | None) -> str:
    if not value or len(value) != 10:
        return value or ""
    return f"{value[:3]}-{value[3:6]}-{value[6:8]}-{value[8:]}"


class _Pdf(FPDF):  # type: ignore[misc]
    def __init__(self, watermark: str | None) -> None:
        super().__init__(format="A4")
        self.add_font("DejaVu", "", str(FONT_DIR / "DejaVuSans.ttf"))
        self.add_font("DejaVu", "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(auto=True, margin=18)
        self._watermark = watermark
        self.set_title("KSeF Hub")
        self.set_creator("KSeF Hub")

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("DejaVu", "", 7)
        self.set_text_color(130, 130, 130)
        note = f"{self._watermark} · " if self._watermark else ""
        self.cell(0, 5, f"{note}Wygenerowano w KSeF Hub · strona {self.page_no()}", align="C")
        self.set_text_color(0, 0, 0)


def _party(pdf: _Pdf, label: str, data: InvoiceData, which: str) -> None:
    party = data.seller if which == "seller" else data.buyer
    pdf.set_font("DejaVu", "B", 10)
    pdf.cell(0, 6, f"{label}:", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "", 10)
    for line in (party.name, party.address_line1, party.address_line2):
        if line:
            pdf.cell(0, 5, line, new_x="LMARGIN", new_y="NEXT")
    if party.nip:
        pdf.cell(0, 5, f"NIP: {nip_pl(party.nip)}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)


COLUMNS = (
    ("Lp.", 9, "C"),
    ("Nazwa towaru lub usługi", 62, "L"),
    ("Ilość", 13, "R"),
    ("J.m.", 12, "C"),
    ("Cena netto", 20, "R"),
    ("Wartość netto", 22, "R"),
    ("VAT", 12, "C"),
    ("Kwota VAT", 20, "R"),
    ("Brutto", 20, "R"),
)


def invoice_pdf(
    data: InvoiceData,
    *,
    title: str = "Faktura VAT",
    ksef_number: str | None = None,
    watermark: str | None = "DANE TESTOWE – dokument wygenerowany na potrzeby demo",
) -> bytes:
    pdf = _Pdf(watermark)
    pdf.add_page()
    pdf.set_font("DejaVu", "B", 16)
    pdf.cell(0, 9, f"{title} nr {data.number or ''}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "", 10)
    pdf.cell(0, 5, f"Data wystawienia: {date_pl(data.issue_date)}", new_x="LMARGIN", new_y="NEXT")
    if data.sale_date:
        pdf.cell(0, 5, f"Data sprzedaży: {date_pl(data.sale_date)}", new_x="LMARGIN", new_y="NEXT")
    if data.place_of_issue:
        pdf.cell(0, 5, f"Miejsce wystawienia: {data.place_of_issue}", new_x="LMARGIN", new_y="NEXT")
    if ksef_number:
        pdf.cell(0, 5, f"Numer KSeF: {ksef_number}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    _party(pdf, "Sprzedawca", data, "seller")
    _party(pdf, "Nabywca", data, "buyer")

    pdf.set_font("DejaVu", "B", 7.5)
    pdf.set_fill_color(238, 240, 245)
    for header, width, _ in COLUMNS:
        pdf.cell(width, 7, header, border=1, align="C", fill=True)
    pdf.ln()
    pdf.set_font("DejaVu", "", 8)
    for index, line in enumerate(data.lines, start=1):
        rate = line.vat_rate.value if line.vat_rate else ""
        values = (
            str(index),
            (line.name or "")[:44],
            quantity(line.quantity),
            line.unit or "",
            amount(line.unit_price_net),
            amount(line.net),
            f"{rate}%" if rate.isdigit() else rate,
            amount(line.vat),
            amount(line.gross),
        )
        for value, (_, width, align) in zip(values, COLUMNS, strict=True):
            pdf.cell(width, 6, value, border=1, align=align)
        pdf.ln()
    pdf.ln(3)

    pdf.set_font("DejaVu", "", 9)
    for rate, (net, vat) in sorted(rate_totals(data.lines).items(), key=lambda kv: kv[0].value):
        label = f"{rate.value}%" if rate.value.isdigit() else rate.value
        pdf.cell(
            0, 5, f"W tym stawka {label}: netto {amount(net)}, VAT {amount(vat)}",
            new_x="LMARGIN", new_y="NEXT",
        )  # fmt: skip
    pdf.ln(2)
    pdf.set_font("DejaVu", "", 10)
    cur = data.currency
    pdf.cell(0, 5, f"Razem netto: {amount(data.total_net)} {cur}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5, f"Razem VAT: {amount(data.total_vat)} {cur}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "B", 12)
    pdf.cell(0, 7, f"Razem brutto: {amount(data.total_gross)} {cur}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "", 10)
    pdf.ln(2)
    if data.payment_method:
        pdf.cell(
            0, 5, f"Forma płatności: {data.payment_method.label}", new_x="LMARGIN", new_y="NEXT"
        )
    if data.payment_due:
        pdf.cell(
            0, 5, f"Termin płatności: {date_pl(data.payment_due)}", new_x="LMARGIN", new_y="NEXT"
        )
    if data.bank_account:
        pdf.cell(0, 5, f"Nr rachunku: {data.bank_account}", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


@dataclass(frozen=True)
class ReportRow:
    number: str
    issue_date: str
    direction: str
    counterparty: str
    status: str
    net: str
    vat: str
    gross: str
    currency: str


def invoices_report_pdf(rows: Sequence[ReportRow], *, title: str, subtitle: str) -> bytes:
    pdf = _Pdf("Raport z KSeF Hub (dane testowe)")
    pdf.add_page(orientation="L")
    pdf.set_font("DejaVu", "B", 14)
    pdf.cell(0, 8, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "", 9)
    pdf.cell(0, 5, subtitle, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    columns = (
        ("Numer", 48, "L"), ("Data", 22, "C"), ("Rodzaj", 20, "C"), ("Kontrahent", 70, "L"),
        ("Status", 24, "C"), ("Netto", 28, "R"), ("VAT", 24, "R"), ("Brutto", 28, "R"),
        ("Wal.", 12, "C"),
    )  # fmt: skip
    pdf.set_font("DejaVu", "B", 8)
    pdf.set_fill_color(238, 240, 245)
    for header, width, _ in columns:
        pdf.cell(width, 7, header, border=1, align="C", fill=True)
    pdf.ln()
    pdf.set_font("DejaVu", "", 8)
    for row in rows:
        values = (
            row.number[:32], row.issue_date, row.direction, row.counterparty[:48], row.status,
            row.net, row.vat, row.gross, row.currency,
        )  # fmt: skip
        for value, (_, width, align) in zip(values, columns, strict=True):
            pdf.cell(width, 6, value, border=1, align=align)
        pdf.ln()
    return bytes(pdf.output())
