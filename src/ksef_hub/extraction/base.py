"""The extraction interface: text or page images in, an invoice draft with confidences out."""

from dataclasses import dataclass, field
from typing import Protocol

from ksef_hub.domain.invoice import InvoiceData
from ksef_hub.extraction.text import ExtractedText


class ExtractionError(Exception):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class ExtractionResult:
    data: InvoiceData
    # Field path (``seller.nip``, ``lines.0.net``) -> confidence 0..1. Missing: not extracted.
    confidence: dict[str, float]
    model: str
    notes: list[str] = field(default_factory=list)


class InvoiceExtractor(Protocol):
    name: str

    async def extract(self, source: ExtractedText) -> ExtractionResult: ...
