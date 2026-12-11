"""The invoice edit form: flat field names (``seller.nip``, ``lines.0.net``) ↔ InvoiceData."""

from typing import Any

from pydantic import ValidationError
from starlette.datastructures import FormData

from ksef_hub.domain.invoice import LINE_FIELDS, InvoiceData

PARTY_FIELDS = ("name", "nip", "address_line1", "address_line2", "country_code")
SCALAR_FIELDS = (
    "number", "issue_date", "sale_date", "place_of_issue", "currency", "exchange_rate",
    "total_net", "total_vat", "total_gross", "payment_method", "payment_due", "bank_account",
    "exemption_basis",
)  # fmt: skip
MAX_LINES = 50


def _value(form: FormData, key: str) -> str | None:
    raw = form.get(key)
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    return text


def _number(text: str | None) -> str | None:
    """Accept Polish notation: ``1 234,50`` → ``1234.50``."""
    if text is None:
        return None
    return text.replace(" ", "").replace(" ", "").replace(",", ".")


NUMERIC = {"exchange_rate", "total_net", "total_vat", "total_gross"}
NUMERIC_LINE = {"quantity", "unit_price_net", "net", "vat", "gross"}


def form_to_dict(form: FormData) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for key in SCALAR_FIELDS:
        value = _value(form, key)
        data[key] = _number(value) if key in NUMERIC else value
    for party in ("seller", "buyer"):
        data[party] = {f: _value(form, f"{party}.{f}") for f in PARTY_FIELDS}
        data[party]["country_code"] = data[party]["country_code"] or "PL"
    lines = []
    for i in range(MAX_LINES):
        if f"lines.{i}.name" not in form:
            continue
        line = {
            f: (
                _number(_value(form, f"lines.{i}.{f}"))
                if f in NUMERIC_LINE
                else _value(form, f"lines.{i}.{f}")
            )
            for f in LINE_FIELDS
        }
        if form.get(f"lines.{i}.delete") or not any(line.values()):
            continue
        lines.append(line)
    data["lines"] = lines
    data["currency"] = data["currency"] or "PLN"
    return {k: v for k, v in data.items() if v is not None}


def parse_form(form: FormData) -> tuple[InvoiceData | None, dict[str, str], dict[str, Any]]:
    """Returns the data (or None) and field errors keyed by flat path, plus the raw values."""
    raw = form_to_dict(form)
    try:
        return InvoiceData.model_validate(raw), {}, raw
    except ValidationError as exc:
        errors: dict[str, str] = {}
        for error in exc.errors():
            path = ".".join(str(p) for p in error["loc"][:3])
            errors.setdefault(path, _message(error["type"]))
        return None, errors, raw


def _message(kind: str) -> str:
    return {
        "decimal_parsing": "Wpisz liczbę, np. 1234,50.",
        "date_from_datetime_parsing": "Wpisz datę (RRRR-MM-DD).",
        "date_parsing": "Wpisz datę (RRRR-MM-DD).",
        "enum": "Wybierz wartość z listy.",
        "string_too_long": "Za długi tekst.",
        "decimal_max_places": "Za dużo miejsc po przecinku.",
    }.get(kind, "Niepoprawna wartość.")
