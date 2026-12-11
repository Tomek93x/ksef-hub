import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx

from factories import TODAY, invoice
from ksef_hub.demo.samples import SAMPLES, sample_file
from ksef_hub.domain.validation import has_errors, validate
from ksef_hub.extraction import text as text_module
from ksef_hub.extraction.base import ExtractionError
from ksef_hub.extraction.gemini import API_BASE, GeminiExtractor, thinking_config, to_result
from ksef_hub.extraction.rules import RuleBasedExtractor, extract_rules, parse_date, parse_rate
from ksef_hub.extraction.text import ExtractedText, UnsupportedFileError, extract_text, sniff_type
from ksef_hub.pdf import invoice_pdf

GEMINI_URL = f"{API_BASE}/models/gemini-3.5-flash-lite:generateContent"


def test_rule_extractor_reads_back_a_generated_pdf() -> None:
    original = invoice()
    result = extract_rules(extract_text(invoice_pdf(original)).text)
    assert result.data == original
    assert result.confidence["seller.nip"] == pytest.approx(0.97)
    assert result.confidence["lines.1.vat_rate"] > 0.8


def test_demo_samples() -> None:
    assert [s.slug for s in SAMPLES] == ["poprawna", "z-bledami", "skan"]
    _, good = sample_file("poprawna")
    data = extract_rules(extract_text(good).text).data
    assert not has_errors(validate(data))
    _, bad = sample_file("z-bledami")
    result = extract_rules(extract_text(bad).text)
    found = {i.code for i in validate(result.data)}
    assert {"nip_checksum", "total_gross_mismatch"} <= found
    assert result.confidence["buyer.nip"] < 0.5  # invalid checksum lowers confidence
    _, scan = sample_file("skan")
    assert sniff_type(scan) == "image/png"


def test_scan_without_ocr_returns_images(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(text_module, "ocr_available", lambda: False)
    _, scan = sample_file("skan")
    extracted = extract_text(scan)
    assert extracted.method == "image-only" and extracted.text == ""
    assert extracted.images and extracted.images[0].startswith(b"\x89PNG")


@pytest.mark.skipif(not text_module.ocr_available(), reason="Tesseract not installed")
def test_scan_with_ocr() -> None:
    _, scan = sample_file("skan")
    extracted = extract_text(scan)
    assert extracted.method == "ocr"
    assert "Razem brutto" in extracted.text


def test_unsupported_files() -> None:
    with pytest.raises(UnsupportedFileError):
        extract_text(b"hello world")
    with pytest.raises(UnsupportedFileError):
        extract_text(b"%PDF-1.7 broken")


def test_parsers() -> None:
    assert parse_date("01.02.2026").isoformat() == "2026-02-01"  # type: ignore[union-attr]
    assert parse_date("2026-02-01") is not None and parse_date("jutro") is None
    assert parse_rate("23 %") is not None and parse_rate("zw.") is not None
    assert parse_rate("0%") is not None and parse_rate("17%") is None


async def test_rule_extractor_needs_text() -> None:
    with pytest.raises(ExtractionError):
        await RuleBasedExtractor().extract(ExtractedText("", "image-only", 1))
    with pytest.raises(ExtractionError):
        extract_rules("za mało")


def gemini_answer(payload: dict[str, object]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
            "modelVersion": "3.5-flash-lite-07-2026",
        },
    )


def full_payload() -> dict[str, object]:
    data: dict[str, Any] = json.loads(invoice().model_dump_json())
    for line in data["lines"]:  # Gemini returns numbers, not strings
        for key in ("quantity", "unit_price_net", "net", "vat", "gross"):
            line[key] = float(line[key])
    data["total_gross"] = 1950.0
    data["confidence"] = [
        {"field": "seller.nip", "score": 0.99},
        {"field": "total_gross", "score": 1.4},  # clamped
        {"field": "exemption_basis", "score": 0.5},  # not filled -> dropped
    ]
    return data


@respx.mock
async def test_gemini_extracts_text_with_schema() -> None:
    route = respx.post(GEMINI_URL).mock(return_value=gemini_answer(full_payload()))
    extractor = GeminiExtractor("key")
    result = await extractor.extract(ExtractedText("Faktura VAT nr 1 ...", "pdf-text", 1))
    assert result.data.total_gross == Decimal("1950.00")
    assert result.data.lines[0].net == Decimal("1500.00")
    assert result.confidence == {"seller.nip": 0.99, "total_gross": 1.0}
    assert result.model == "3.5-flash-lite-07-2026"
    sent = json.loads(route.calls.last.request.content)
    assert sent["generationConfig"]["responseMimeType"] == "application/json"
    assert sent["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert "Faktura VAT nr 1" in sent["contents"][0]["parts"][0]["text"]
    assert route.calls.last.request.headers["x-goog-api-key"] == "key"
    assert "key" not in repr(extractor)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini-3.5-flash-lite", {"thinkingLevel": "minimal"}),
        ("gemini-3-pro", {"thinkingLevel": "minimal"}),
        ("gemini-2.5-flash", {"thinkingBudget": 0}),
    ],
)
def test_thinking_config_matches_the_model_generation(
    model: str, expected: dict[str, object]
) -> None:
    assert thinking_config(model) == expected


@respx.mock
async def test_gemini_reads_images_of_scans() -> None:
    route = respx.post(GEMINI_URL).mock(return_value=gemini_answer(full_payload()))
    await GeminiExtractor("key").extract(ExtractedText("", "image-only", 1, [b"\x89PNGdata"]))
    parts = json.loads(route.calls.last.request.content)["contents"][0]["parts"]
    assert parts[1]["inlineData"]["mimeType"] == "image/png"


@respx.mock
async def test_gemini_retries_transient_errors_and_fails_on_others() -> None:
    respx.post(GEMINI_URL).mock(side_effect=[httpx.Response(503), gemini_answer(full_payload())])
    extractor = GeminiExtractor("key", backoff_seconds=0)
    assert (await extractor.extract(ExtractedText("x" * 50, "pdf-text", 1))).data.number
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(400))
    with pytest.raises(ExtractionError):
        await extractor.extract(ExtractedText("x" * 50, "pdf-text", 1))


def test_invalid_fields_from_the_model_are_dropped_not_fatal() -> None:
    payload = full_payload()
    payload["issue_date"] = "wczoraj"
    payload["lines"][0]["vat_rate"] = "17"  # type: ignore[index]
    result = to_result(payload, "m")
    assert result.data.issue_date is None
    assert result.data.lines[0].vat_rate is None
    assert len(result.notes) == 2
    issues = {i.field for i in validate(result.data, today=TODAY)}
    assert {"issue_date", "lines.0.vat_rate"} <= issues


@respx.mock
async def test_gemini_logs_the_api_error_message(caplog: pytest.LogCaptureFixture) -> None:
    error = {"error": {"code": 400, "message": "Request contains an invalid argument."}}
    respx.post(GEMINI_URL).mock(return_value=httpx.Response(400, json=error))
    with caplog.at_level("WARNING"), pytest.raises(ExtractionError, match="HTTP 400"):
        await GeminiExtractor("secret-key").extract(ExtractedText("x" * 50, "pdf-text", 1))
    record = caplog.records[-1]
    assert record.__dict__["error"] == "Request contains an invalid argument."
    assert record.__dict__["model"] == "gemini-3.5-flash-lite"
    assert "secret-key" not in caplog.text
