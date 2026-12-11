"""Business validation of an invoice draft before it is turned into FA(3) XML.

Errors block XML generation and sending; warnings are shown but do not block. Each issue names
the field path (``seller.nip``, ``lines.2.vat``) so the edit form can highlight the input.
"""

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from ksef_hub.domain import nip as nip_rules
from ksef_hub.domain.invoice import InvoiceData, InvoiceLine, VatRate, money

# Rounding: line amounts are rounded to grosze, so sums may differ by up to 1 grosz per line.
LINE_TOLERANCE = Decimal("0.01")
MAX_ISSUE_BEFORE_SALE_DAYS = 60  # art. 106i ust. 7 ustawy o VAT
MIN_DATE = dt.date(2006, 1, 1)  # FA(3) TDataT
MAX_DATE = dt.date(2050, 1, 1)


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True)
class Issue:
    field: str
    code: str
    message: str
    severity: Severity = Severity.ERROR


def _err(field: str, code: str, message: str) -> Issue:
    return Issue(field, code, message, Severity.ERROR)


def _warn(field: str, code: str, message: str) -> Issue:
    return Issue(field, code, message, Severity.WARNING)


def _close(a: Decimal, b: Decimal, tolerance: Decimal = LINE_TOLERANCE) -> bool:
    return abs(a - b) <= tolerance


def line_vat(line: InvoiceLine) -> Decimal:
    """VAT of one line as the seller should have computed it (0 for rates without VAT)."""
    if line.net is None or line.vat_rate is None or line.vat_rate.percent is None:
        return Decimal("0.00")
    return money(line.net * line.vat_rate.percent / 100)


def _check_required(data: InvoiceData) -> list[Issue]:
    issues: list[Issue] = []
    required = {
        "number": data.number,
        "issue_date": data.issue_date,
        "seller.name": data.seller.name,
        "seller.nip": data.seller.nip,
        "seller.address_line1": data.seller.address_line1,
        "buyer.name": data.buyer.name,
        "total_net": data.total_net,
        "total_vat": data.total_vat,
        "total_gross": data.total_gross,
    }
    for field, value in required.items():
        if value in (None, ""):
            issues.append(_err(field, "required", "Pole wymagane."))
    if not data.lines:
        issues.append(_err("lines", "required", "Faktura musi mieć co najmniej jedną pozycję."))
    return issues


def _check_nips(data: InvoiceData) -> list[Issue]:
    issues: list[Issue] = []
    if data.seller.nip and not nip_rules.is_valid(data.seller.nip):
        issues.append(_err("seller.nip", "nip_checksum", "Nieprawidłowy NIP (suma kontrolna)."))
    if data.buyer.nip:
        if data.buyer.country_code == "PL" and not nip_rules.is_valid(data.buyer.nip):
            issues.append(_err("buyer.nip", "nip_checksum", "Nieprawidłowy NIP (suma kontrolna)."))
    elif data.buyer.country_code == "PL":
        issues.append(
            _warn("buyer.nip", "buyer_without_nip", "Nabywca bez NIP: faktura konsumencka.")
        )
    if data.seller.nip and data.seller.nip == data.buyer.nip:
        issues.append(_warn("buyer.nip", "same_nip", "NIP nabywcy jest taki sam jak sprzedawcy."))
    return issues


def _check_line(index: int, line: InvoiceLine) -> list[Issue]:
    prefix = f"lines.{index}"
    issues: list[Issue] = []
    if not line.name:
        issues.append(_err(f"{prefix}.name", "required", "Podaj nazwę towaru lub usługi."))
    if line.net is None:
        issues.append(_err(f"{prefix}.net", "required", "Podaj wartość netto pozycji."))
    if line.vat_rate is None:
        issues.append(_err(f"{prefix}.vat_rate", "required", "Wybierz stawkę VAT."))
    if line.quantity is not None and line.quantity <= 0:
        issues.append(_err(f"{prefix}.quantity", "non_positive", "Ilość musi być dodatnia."))
    if line.net is None or line.vat_rate is None:
        return issues
    if line.quantity is not None and line.unit_price_net is not None:
        expected_net = money(line.quantity * line.unit_price_net)
        if not _close(expected_net, line.net):
            issues.append(
                _err(
                    f"{prefix}.net",
                    "line_net_mismatch",
                    f"Ilość × cena = {expected_net}, a wartość netto to {line.net}.",
                )
            )
    expected_vat = line_vat(line)
    if line.vat is not None and not _close(expected_vat, line.vat):
        issues.append(
            _err(
                f"{prefix}.vat",
                "line_vat_mismatch",
                f"VAT dla stawki {line.vat_rate.label} powinien wynosić {expected_vat}.",
            )
        )
    if line.gross is not None:
        vat = line.vat if line.vat is not None else expected_vat
        if not _close(line.net + vat, line.gross):
            issues.append(
                _err(
                    f"{prefix}.gross",
                    "line_gross_mismatch",
                    f"Netto + VAT = {money(line.net + vat)}, a brutto to {line.gross}.",
                )
            )
    return issues


def rate_totals(lines: list[InvoiceLine]) -> dict[VatRate, tuple[Decimal, Decimal]]:
    """Net and VAT per rate, VAT computed on the rate total (how FA(3) P_13_x/P_14_x are filled)."""
    nets: dict[VatRate, Decimal] = defaultdict(lambda: Decimal("0.00"))
    for line in lines:
        if line.vat_rate is not None and line.net is not None:
            nets[line.vat_rate] += line.net
    totals: dict[VatRate, tuple[Decimal, Decimal]] = {}
    for rate, net in nets.items():
        vat = money(net * rate.percent / 100) if rate.percent is not None else Decimal("0.00")
        totals[rate] = (money(net), vat)
    return totals


def _check_totals(data: InvoiceData) -> list[Issue]:
    issues: list[Issue] = []
    lines = [ln for ln in data.lines if ln.net is not None]
    if not lines:
        return issues
    tolerance = LINE_TOLERANCE * max(1, len(lines))
    sum_net = money(sum((ln.net for ln in lines if ln.net is not None), Decimal("0")))
    by_rate = rate_totals(lines)
    vat_by_rate = money(sum((vat for _, vat in by_rate.values()), Decimal("0")))
    if data.total_net is not None and not _close(sum_net, data.total_net):
        issues.append(
            _err(
                "total_net",
                "total_net_mismatch",
                f"Suma netto pozycji to {sum_net}, a w podsumowaniu {data.total_net}.",
            )
        )
    if data.total_vat is not None and not _close(vat_by_rate, data.total_vat, tolerance):
        issues.append(
            _err(
                "total_vat",
                "total_vat_mismatch",
                f"VAT wyliczony ze stawek to {vat_by_rate}, a w podsumowaniu {data.total_vat}.",
            )
        )
    if (
        data.total_net is not None
        and data.total_vat is not None
        and data.total_gross is not None
        and not _close(data.total_net + data.total_vat, data.total_gross)
    ):
        issues.append(
            _err(
                "total_gross",
                "total_gross_mismatch",
                f"Netto + VAT = {money(data.total_net + data.total_vat)}, "
                f"a brutto to {data.total_gross}.",
            )
        )
    return issues


def _check_dates(data: InvoiceData, today: dt.date) -> list[Issue]:
    issues: list[Issue] = []
    for field in ("issue_date", "sale_date", "payment_due"):
        value: dt.date | None = getattr(data, field)
        if value is not None and not MIN_DATE <= value <= MAX_DATE:
            issues.append(_err(field, "date_range", "Data poza zakresem 2006-01-01 – 2050-01-01."))
    if data.issue_date is None:
        return issues
    if data.issue_date > today:
        issues.append(
            _err("issue_date", "issue_in_future", "Data wystawienia nie może być w przyszłości.")
        )
    if data.sale_date is not None:
        if (data.sale_date - data.issue_date).days > MAX_ISSUE_BEFORE_SALE_DAYS:
            issues.append(
                _err(
                    "issue_date",
                    "issued_too_early",
                    "Faktura wystawiona ponad 60 dni przed dostawą (art. 106i ust. 7).",
                )
            )
        if (data.issue_date - data.sale_date).days > 90:
            issues.append(
                _warn(
                    "issue_date",
                    "issued_late",
                    "Faktura wystawiona długo po dacie sprzedaży: sprawdź termin wystawienia.",
                )
            )
    if data.payment_due is not None and data.payment_due < data.issue_date:
        issues.append(
            _err(
                "payment_due",
                "due_before_issue",
                "Termin płatności jest wcześniejszy niż data wystawienia.",
            )
        )
    return issues


def _check_other(data: InvoiceData) -> list[Issue]:
    issues: list[Issue] = []
    if len(data.currency) != 3 or not data.currency.isalpha():
        issues.append(_err("currency", "currency_code", "Kod waluty ISO 4217, np. PLN, EUR."))
    elif data.currency != "PLN" and data.exchange_rate is None:
        issues.append(
            _warn(
                "currency",
                "missing_exchange_rate",
                "Faktura w walucie obcej: VAT trzeba też podać w PLN (kurs waluty).",
            )
        )
    if any(ln.vat_rate == VatRate.ZW for ln in data.lines) and not data.exemption_basis:
        issues.append(
            _warn(
                "exemption_basis",
                "missing_exemption_basis",
                "Sprzedaż zwolniona: podaj podstawę zwolnienia (domyślnie art. 43 ust. 1).",
            )
        )
    if (
        data.total_gross is not None
        and data.total_gross > Decimal("15000")
        and data.currency == "PLN"
    ):
        issues.append(
            _warn(
                "total_gross",
                "split_payment_check",
                "Kwota powyżej 15 000 zł: sprawdź, czy obowiązuje mechanizm podzielonej płatności.",
            )
        )
    return issues


def validate(data: InvoiceData, *, today: dt.date | None = None) -> list[Issue]:
    today = today or dt.date.today()
    issues = [
        *_check_required(data),
        *_check_nips(data),
        *(issue for i, line in enumerate(data.lines) for issue in _check_line(i, line)),
        *_check_totals(data),
        *_check_dates(data, today),
        *_check_other(data),
    ]
    return issues


def has_errors(issues: list[Issue]) -> bool:
    return any(issue.severity is Severity.ERROR for issue in issues)
