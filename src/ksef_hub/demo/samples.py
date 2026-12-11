"""Sample invoice files for the demo (generated on the fly with fictional data and today's
dates): a clean PDF, a PDF with deliberate mistakes and a scanned image for OCR."""

import datetime as dt
import io
import random
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

import pypdfium2
from PIL import Image, ImageFilter

from ksef_hub.demo.companies import CUSTOMERS, DEMO_COMPANY, SERVICES
from ksef_hub.domain.calc import priced_line, with_totals
from ksef_hub.domain.invoice import InvoiceData, PaymentMethod, VatRate
from ksef_hub.pdf import invoice_pdf


@dataclass(frozen=True)
class Sample:
    slug: str
    filename: str
    title: str
    description: str
    content_type: str


SAMPLES = [
    Sample(
        "poprawna",
        "faktura-poprawna.pdf",
        "Poprawna faktura PDF",
        "PDF z warstwą tekstową: wszystkie pola się zgadzają, gotowa do wysyłki.",
        "application/pdf",
    ),
    Sample(
        "z-bledami",
        "faktura-z-bledami.pdf",
        "Faktura z błędami",
        "Zły NIP nabywcy i suma brutto niezgodna z pozycjami: walidacja to wyłapie.",
        "application/pdf",
    ),
    Sample(
        "skan",
        "faktura-skan.png",
        "Skan (zdjęcie) faktury",
        "Obraz bez warstwy tekstowej: wymaga OCR albo modelu multimodalnego.",
        "image/png",
    ),
]
SAMPLE_BY_SLUG = {s.slug: s for s in SAMPLES}


def _base(
    number: str, customer_index: int, lines: list[tuple[int, str, VatRate | None]]
) -> InvoiceData:
    today = dt.date.today()
    items = []
    for qty, name, rate in lines:
        product = next(p for p in SERVICES if p.name == name) if rate is None else None
        if product:
            items.append(
                priced_line(product.name, product.unit, Decimal(qty), product.price, product.rate)
            )
        else:
            price = Decimal("64.00") if rate == VatRate.R5 else Decimal("120.00")
            items.append(priced_line(name, "szt.", Decimal(qty), price, rate or VatRate.R23))
    return with_totals(
        InvoiceData(
            number=number,
            issue_date=today,
            sale_date=today,
            place_of_issue="Warszawa",
            seller=DEMO_COMPANY.party(),
            buyer=CUSTOMERS[customer_index].party(),
            lines=items,
            payment_method=PaymentMethod.TRANSFER,
            payment_due=today + dt.timedelta(days=14),
            bank_account=DEMO_COMPANY.bank_account,
        )
    )


def sample_number(seq: int, today: dt.date) -> str:
    """Invoice numbers unique per demo user: all guests share one NIP in KSeF TEST, where the
    same seller NIP + number would be reported as a duplicate."""
    return f"FV/{seq}/{today:%m/%Y}"


def sample_invoice(slug: str, seq: int = 101) -> InvoiceData:
    today = dt.date.today()
    if slug == "poprawna":
        return _base(
            sample_number(seq, today),
            0,
            [(16, "Wdrożenie modułu raportowego", None), (1, "Szkolenie z obsługi systemu", None)],
        )
    if slug == "z-bledami":
        data = _base(
            sample_number(seq, today),
            1,
            [
                (1, "Utrzymanie aplikacji (abonament miesięczny)", None),
                (3, "Zestaw upominków", VatRate.R8),
            ],
        )
        assert data.buyer.nip is not None and data.total_gross is not None
        last = (int(data.buyer.nip[-1]) + 1) % 10
        data.buyer.nip = data.buyer.nip[:-1] + str(last)  # breaks the checksum
        data.total_gross += Decimal("10.00")  # summary does not match the lines
        return data
    if slug == "skan":
        return _base(
            sample_number(seq, today),
            2,
            [(1, "Licencja na oprogramowanie", None), (4, "Kawa ziarnista 1 kg", VatRate.R5)],
        )
    raise KeyError(slug)


def _scan(pdf: bytes, seed: int) -> bytes:
    """Render the first page like a phone photo of a printout: grey, slightly rotated, noisy."""
    document = pypdfium2.PdfDocument(pdf)
    try:
        image = document[0].render(scale=2.0).to_pil().convert("L")
    finally:
        document.close()
    rng = random.Random(seed)
    image = image.rotate(rng.uniform(-0.8, 0.8), expand=True, fillcolor=245)
    noise = Image.effect_noise(image.size, 12).convert("L")
    image = Image.blend(image, noise, 0.06).filter(ImageFilter.GaussianBlur(0.4))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


@lru_cache(maxsize=32)
def _render(slug: str, day: dt.date, seq: int) -> bytes:
    pdf = invoice_pdf(sample_invoice(slug, seq))
    return _scan(pdf, seed=day.toordinal()) if slug == "skan" else pdf


def sample_file(slug: str, seq: int | None = None) -> tuple[Sample, bytes]:
    """The sample file; ``seq`` makes the invoice number unique (e.g. per demo user)."""
    sample = SAMPLE_BY_SLUG[slug]
    default = 101 + [s.slug for s in SAMPLES].index(slug)
    return sample, _render(slug, dt.date.today(), seq if seq is not None else default)
