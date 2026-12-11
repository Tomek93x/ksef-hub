"""KSeF errors: one exception hierarchy and Polish messages for the codes the API documents.

Sources: ``open-api.json`` (problem-details schemas, status tables of auth, session and invoice
operations) and responses seen on the TEST environment (docs/ksef-notes.md).
"""

from dataclasses import dataclass, field
from typing import Any

import httpx

# API error codes (``errors[].code`` of a 400 problem-details response).
TRANSIENT_API_CODES = {21165}  # invoice not available yet right after acceptance
API_ERROR_MESSAGES: dict[int, str] = {
    21001: "KSeF nie mógł odczytać treści żądania.",
    21165: "Faktura nie jest jeszcze dostępna w KSeF – spróbuj za chwilę.",
    21405: "Błąd walidacji danych wejściowych.",
}

# ``status.code`` of an authentication operation (GET /auth/rev2/{ref}).
AUTH_STATUS_MESSAGES: dict[int, str] = {
    100: "Uwierzytelnianie w toku.",
    200: "Uwierzytelnianie zakończone sukcesem.",
    415: "Brak uprawnień do tego kontekstu (NIP).",
    425: "Uwierzytelnienie zostało unieważnione.",
    450: "Błędny token uwierzytelniający.",
    460: "Certyfikat odrzucony (nieważny, odwołany albo niezaufany).",
    470: "Uwierzytelnianie zakończone niepowodzeniem.",
    480: "Uwierzytelnienie zablokowane przez KSeF (podejrzenie incydentu).",
    500: "Nieznany błąd KSeF podczas uwierzytelniania.",
    550: "KSeF anulował operację – spróbuj ponownie.",
}
AUTH_RETRYABLE = {550}

# ``status.code`` of an invoice sent in a session (GET /sessions/{ref}/invoices/{invoiceRef}).
INVOICE_PENDING = {100, 150}
INVOICE_ACCEPTED = 200
INVOICE_RETRYABLE = {405, 550}  # session error / cancelled by the system: send again
INVOICE_STATUS_MESSAGES: dict[int, str] = {
    100: "Faktura przyjęta do dalszego przetwarzania.",
    150: "Trwa przetwarzanie faktury.",
    200: "Faktura przyjęta, nadano numer KSeF.",
    405: "Przetwarzanie anulowane z powodu błędu sesji.",
    410: "Nieprawidłowy zakres uprawnień do wystawienia faktury.",
    415: "Brak możliwości wysłania faktury z załącznikiem.",
    430: "Błąd weryfikacji pliku faktury (niezgodność ze schematem).",
    435: "KSeF nie mógł odszyfrować pliku faktury.",
    440: "Duplikat: ta faktura była już przesłana do KSeF.",
    450: "Błąd weryfikacji semantyki faktury.",
    500: "Nieznany błąd KSeF.",
    550: "Operacja anulowana przez KSeF – spróbuj ponownie.",
}

FORBIDDEN_REASONS: dict[str, str] = {
    "missing-permissions": "Brak wymaganych uprawnień w tym kontekście.",
    "ip-not-allowed": "Żądanie z adresu IP spoza listy dozwolonej przy uwierzytelnieniu.",
    "insufficient-resource-access": "Brak dostępu do wskazanego zasobu.",
    "auth-method-not-allowed": "Operacja niedostępna dla użytej metody uwierzytelnienia.",
    "security-service-blocked": "Żądanie zablokowane przez zabezpieczenia KSeF.",
    "context-type-not-allowed": "Operacja niedostępna dla tego typu kontekstu.",
}


@dataclass
class KsefError(Exception):
    """Any failure talking to KSeF. ``retryable`` tells the caller whether to try again."""

    message: str
    status_code: int | None = None
    code: int | None = None
    details: list[str] = field(default_factory=list)
    trace_id: str | None = None
    retryable: bool = False

    def __post_init__(self) -> None:
        super().__init__(self.message)

    def __str__(self) -> str:
        parts = [self.message]
        if self.code is not None:
            parts.append(f"(kod {self.code})")
        if self.details:
            parts.append("– " + "; ".join(self.details))
        return " ".join(parts)


class KsefBadRequestError(KsefError):
    """400: the request was invalid (not worth retrying unless the code is transient)."""


class KsefUnauthorizedError(KsefError):
    """401: missing or expired access token."""


class KsefForbiddenError(KsefError):
    """403: no permission in this context."""


class KsefRateLimitError(KsefError):
    """429: limit exceeded; ``retry_after`` seconds from the ``Retry-After`` header."""

    retry_after: float | None = None


class KsefServerError(KsefError):
    """5xx or a network failure."""


class KsefAuthenticationError(KsefError):
    """Authentication operation finished with an error status."""


class KsefInvoiceRejectedError(KsefError):
    """Invoice processing finished with an error status (``code`` is the invoice status)."""


def _problem(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _api_errors(body: dict[str, Any]) -> tuple[int | None, str | None, list[str]]:
    """First error code/description and all details, from problem-details or legacy format."""
    errors = body.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        details = [str(d) for e in errors for d in (e.get("details") or [])]
        return first.get("code"), first.get("description"), details
    legacy = (body.get("exception") or {}).get("exceptionDetailList") or []
    if legacy:
        first = legacy[0]
        details = [str(d) for e in legacy for d in (e.get("details") or [])]
        return first.get("exceptionCode"), first.get("exceptionDescription"), details
    status = body.get("status")
    if isinstance(status, dict):  # legacy 429 body
        return None, status.get("description"), [str(d) for d in status.get("details") or []]
    return None, None, []


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def error_from_response(response: httpx.Response) -> KsefError:
    """Map a non-success HTTP response to the matching :class:`KsefError`."""
    body = _problem(response)
    code, description, details = _api_errors(body)
    status = response.status_code
    trace_id = body.get("traceId")
    detail = body.get("detail")
    if status == 400:
        message = API_ERROR_MESSAGES.get(code or 0) or description or detail or "Błędne żądanie."
        return KsefBadRequestError(
            message, status, code, details, trace_id, retryable=code in TRANSIENT_API_CODES
        )
    if status == 401:
        return KsefUnauthorizedError(
            detail or "Wymagane uwierzytelnienie w KSeF.", status, trace_id=trace_id
        )
    if status == 403:
        reason = body.get("reasonCode")
        message = FORBIDDEN_REASONS.get(str(reason), detail or "Brak dostępu w KSeF.")
        return KsefForbiddenError(message, status, details=details, trace_id=trace_id)
    if status == 429:
        error = KsefRateLimitError(
            detail or description or "Przekroczono limit zapytań KSeF.",
            status,
            details=details,
            trace_id=trace_id,
            retryable=True,
        )
        error.retry_after = _retry_after(response)
        return error
    if status >= 500:
        return KsefServerError(
            f"KSeF zwrócił błąd serwera (HTTP {status}).", status, trace_id=trace_id, retryable=True
        )
    return KsefError(detail or f"Nieoczekiwana odpowiedź KSeF (HTTP {status}).", status, code)
