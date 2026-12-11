"""Jinja2 environment and the filters the templates use (Polish number and date formats)."""

import datetime as dt
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from ksef_hub.domain.invoice import PaymentMethod, VatRate
from ksef_hub.models import Direction, InvoiceStatus

TEMPLATES_DIR = Path(__file__).parent / "templates"
STATIC_DIR = Path(__file__).parent / "static"
LOCAL_TZ = ZoneInfo("Europe/Warsaw")

STATUS_STYLES = {
    "draft": "bg-slate-100 text-slate-700 ring-slate-300 "
    "dark:bg-slate-800 dark:text-slate-300 dark:ring-slate-600",
    "validated": "bg-sky-50 text-sky-800 ring-sky-300 "
    "dark:bg-sky-950 dark:text-sky-200 dark:ring-sky-800",
    "queued": "bg-violet-50 text-violet-800 ring-violet-300 "
    "dark:bg-violet-950 dark:text-violet-200 dark:ring-violet-800",
    "sent": "bg-amber-50 text-amber-800 ring-amber-300 "
    "dark:bg-amber-950 dark:text-amber-200 dark:ring-amber-800",
    "accepted": "bg-emerald-50 text-emerald-800 ring-emerald-300 "
    "dark:bg-emerald-950 dark:text-emerald-200 dark:ring-emerald-800",
    "rejected": "bg-rose-50 text-rose-800 ring-rose-300 "
    "dark:bg-rose-950 dark:text-rose-200 dark:ring-rose-800",
}
STATUS_ICONS = {
    "draft": "✎",
    "validated": "✓",
    "queued": "⋯",
    "sent": "↗",
    "accepted": "✔",
    "rejected": "✕",
}


def money(value: Decimal | float | int | None, currency: str | None = None) -> str:
    if value is None:
        return "—"
    text = f"{Decimal(value):,.2f}".replace(",", " ").replace(".", ",")
    return f"{text} {currency}" if currency else text


def compact_money(value: Decimal | float | int) -> str:
    number = float(value)
    if abs(number) >= 1_000_000:
        return f"{number / 1_000_000:.1f} mln".replace(".", ",")
    if abs(number) >= 10_000:
        return f"{number / 1000:.0f} tys."
    return money(Decimal(number).quantize(Decimal(1)))[:-3]


def date_pl(value: dt.date | dt.datetime | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, dt.datetime):
        return value.astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")
    return value.strftime("%d.%m.%Y")


def nip_pl(value: str | None) -> str:
    if not value:
        return "—"
    if len(value) == 10 and value.isdigit():
        return f"{value[:3]}-{value[3:6]}-{value[6:8]}-{value[8:]}"
    return value


def status_badge(status: str) -> Markup:
    label = InvoiceStatus(status).label
    style = STATUS_STYLES.get(status, STATUS_STYLES["draft"])
    icon = STATUS_ICONS.get(status, "")
    return Markup(
        '<span class="inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 '
        f'text-xs font-medium ring-1 ring-inset {style}" data-status="{escape(status)}">'
        f'<span aria-hidden="true">{icon}</span>{escape(label)}</span>'
    )


def confidence_class(score: float | None) -> str:
    """Field highlight by extraction confidence (missing = not read)."""
    if score is None:
        return "conf-none"
    if score >= 0.9:
        return "conf-high"
    if score >= 0.7:
        return "conf-mid"
    return "conf-low"


def confidence_label(score: float | None) -> str:
    if score is None:
        return "nie odczytano"
    return f"pewność {round(score * 100)}%"


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    env = templates.env
    env.filters.update(
        money=money,
        compact_money=compact_money,
        date_pl=date_pl,
        nip_pl=nip_pl,
        status_badge=status_badge,
        confidence_class=confidence_class,
        confidence_label=confidence_label,
    )
    globals_: dict[str, Any] = {
        "VatRate": VatRate,
        "PaymentMethod": PaymentMethod,
        "InvoiceStatus": InvoiceStatus,
        "Direction": Direction,
    }
    env.globals.update(globals_)
    return templates


templates = make_templates()
