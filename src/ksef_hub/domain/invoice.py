"""Invoice data shared by extraction, validation, the FA(3) builder and the web forms.

Every field is optional: an extracted or hand-edited draft may be incomplete. Completeness and
consistency are checked by :mod:`ksef_hub.domain.validation`; the FA(3) builder only accepts a
draft without validation errors.
"""

import datetime as dt
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


class VatRate(StrEnum):
    """FA(3) ``TStawkaPodatku`` values."""

    R23 = "23"
    R22 = "22"
    R8 = "8"
    R7 = "7"
    R5 = "5"
    R4 = "4"
    R3 = "3"
    R0_KR = "0 KR"
    R0_WDT = "0 WDT"
    R0_EX = "0 EX"
    ZW = "zw"
    OO = "oo"
    NP_I = "np I"
    NP_II = "np II"

    @property
    def percent(self) -> Decimal | None:
        """Numeric rate for rates that carry VAT; ``None`` for exempt / reverse charge / np."""
        return Decimal(self.value) if self.value.isdigit() else None

    @property
    def label(self) -> str:
        labels = {
            "0 KR": "0% (kraj)",
            "0 WDT": "0% (WDT)",
            "0 EX": "0% (eksport)",
            "zw": "zw. (zwolnione)",
            "oo": "o.o. (odwrotne obciążenie)",
            "np I": "np. (poza krajem)",
            "np II": "np. (art. 100 ust. 1 pkt 4)",
        }
        return labels.get(self.value, f"{self.value}%")


class PaymentMethod(StrEnum):
    """FA(3) ``TFormaPlatnosci``."""

    CASH = "1"
    CARD = "2"
    VOUCHER = "3"
    CHEQUE = "4"
    CREDIT = "5"
    TRANSFER = "6"
    MOBILE = "7"

    @property
    def label(self) -> str:
        return {
            "1": "gotówka",
            "2": "karta",
            "3": "bon",
            "4": "czek",
            "5": "kredyt",
            "6": "przelew",
            "7": "płatność mobilna",
        }[self.value]


class Party(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = None
    nip: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    country_code: str = "PL"

    @field_validator("nip")
    @classmethod
    def _clean_nip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from ksef_hub.domain.nip import normalize

        cleaned = normalize(value)
        return cleaned or None


class InvoiceLine(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = None
    unit: str | None = None
    quantity: Decimal | None = None
    unit_price_net: Decimal | None = None
    net: Decimal | None = None
    vat_rate: VatRate | None = None
    vat: Decimal | None = None
    gross: Decimal | None = None


class InvoiceData(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    number: str | None = None
    issue_date: dt.date | None = None
    sale_date: dt.date | None = None
    place_of_issue: str | None = None
    seller: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    currency: str = "PLN"
    exchange_rate: Decimal | None = None
    lines: list[InvoiceLine] = Field(default_factory=list)
    total_net: Decimal | None = None
    total_vat: Decimal | None = None
    total_gross: Decimal | None = None
    payment_method: PaymentMethod | None = None
    payment_due: dt.date | None = None
    bank_account: str | None = None
    exemption_basis: str | None = None  # P_19A, required when a line is VAT-exempt ("zw")

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("bank_account")
    @classmethod
    def _clean_account(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.replace(" ", "").upper()
        return cleaned.removeprefix("PL") or None


# Field paths used for confidence scores and validation messages (form inputs use the same).
HEADER_FIELDS = (
    "number",
    "issue_date",
    "sale_date",
    "place_of_issue",
    "seller.name",
    "seller.nip",
    "seller.address_line1",
    "seller.address_line2",
    "buyer.name",
    "buyer.nip",
    "buyer.address_line1",
    "buyer.address_line2",
    "currency",
    "total_net",
    "total_vat",
    "total_gross",
    "payment_method",
    "payment_due",
    "bank_account",
)
LINE_FIELDS = ("name", "unit", "quantity", "unit_price_net", "net", "vat_rate", "vat", "gross")
