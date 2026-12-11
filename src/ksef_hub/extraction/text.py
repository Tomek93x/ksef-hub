"""Text from an uploaded invoice: the PDF text layer, otherwise OCR (Tesseract).

When neither works (a scan and no Tesseract installed) the page images are returned so that a
multimodal LLM can read them directly.
"""

import io
import logging
import shutil
from dataclasses import dataclass, field
from typing import Literal

import pypdfium2
from PIL import Image, ImageOps
from pypdf import PdfReader
from pypdf.errors import PdfReadError

log = logging.getLogger(__name__)

PDF_TYPES = {"application/pdf"}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
SUPPORTED_TYPES = PDF_TYPES | IMAGE_TYPES
MIN_TEXT_CHARS = 40  # fewer characters in the text layer means a scanned PDF
MAX_PAGES = 5
RENDER_SCALE = 2.5  # ~180 dpi, enough for OCR of invoice-sized fonts

Method = Literal["pdf-text", "ocr", "image-only"]


class UnsupportedFileError(ValueError):
    pass


@dataclass
class ExtractedText:
    text: str
    method: Method
    pages: int
    images: list[bytes] = field(default_factory=list, repr=False)  # PNG, for multimodal LLMs


def sniff_type(content: bytes) -> str | None:
    """Content type from magic bytes (the client-sent type is not trusted)."""
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def _ocr(images: list[Image.Image], language: str) -> str:
    import pytesseract

    return "\n".join(pytesseract.image_to_string(image, lang=language) for image in images)


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _pdf_text(content: bytes) -> tuple[str, int]:
    reader = PdfReader(io.BytesIO(content))
    pages = reader.pages[:MAX_PAGES]
    return "\n".join(page.extract_text() or "" for page in pages), len(reader.pages)


def _render_pdf(content: bytes) -> list[Image.Image]:
    document = pypdfium2.PdfDocument(content)
    try:
        return [
            document[i].render(scale=RENDER_SCALE).to_pil().convert("L")
            for i in range(min(len(document), MAX_PAGES))
        ]
    finally:
        document.close()


def _from_images(images: list[Image.Image], pages: int, language: str) -> ExtractedText:
    if ocr_available():
        text = _ocr(images, language)
        if len(text.strip()) >= MIN_TEXT_CHARS:
            return ExtractedText(text, "ocr", pages, [_png(i) for i in images])
    return ExtractedText("", "image-only", pages, [_png(i) for i in images])


def extract_text(content: bytes, *, language: str = "pol+eng") -> ExtractedText:
    kind = sniff_type(content)
    if kind is None:
        raise UnsupportedFileError("Obsługiwane formaty: PDF, PNG, JPG, WEBP.")
    if kind in PDF_TYPES:
        try:
            text, pages = _pdf_text(content)
        except (PdfReadError, ValueError) as exc:
            raise UnsupportedFileError("Nie udało się odczytać pliku PDF.") from exc
        if len(text.strip()) >= MIN_TEXT_CHARS:
            return ExtractedText(text, "pdf-text", pages)
        return _from_images(_render_pdf(content), pages, language)
    try:
        opened = Image.open(io.BytesIO(content))
        image = ImageOps.exif_transpose(opened).convert("L")
    except (OSError, ValueError) as exc:
        raise UnsupportedFileError("Nie udało się odczytać obrazu.") from exc
    return _from_images([image], 1, language)
