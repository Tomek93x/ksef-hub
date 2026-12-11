import pytest

from factories import TODAY, invoice, line
from ksef_hub.domain.invoice import VatRate
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.fa3.parser import Fa3ParseError, parse_fa3


def test_round_trip_through_fa3() -> None:
    original = invoice()
    assert parse_fa3(build_fa3(original, today=TODAY)) == original


def test_round_trip_with_exempt_line_and_foreign_currency() -> None:
    original = invoice(
        line(rate=VatRate.ZW),
        currency="EUR",
        exchange_rate="4.2500",
        exemption_basis="art. 43 ust. 1 pkt 29 ustawy o VAT",
    )
    parsed = parse_fa3(build_fa3(original, today=TODAY))
    assert parsed.currency == "EUR"
    assert parsed.lines[0].vat_rate == VatRate.ZW
    assert parsed.exemption_basis == original.exemption_basis
    assert parsed.total_gross == original.total_gross


def test_rejects_other_documents() -> None:
    with pytest.raises(Fa3ParseError):
        parse_fa3(b"<a/>")
    with pytest.raises(Fa3ParseError):
        parse_fa3(b"not xml")
    with pytest.raises(Fa3ParseError):  # no entity expansion / external fetches
        parse_fa3(
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
        )
