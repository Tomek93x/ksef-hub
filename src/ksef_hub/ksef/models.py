"""Response models of the KSeF 2.0 API (only the fields the application uses).

Names follow ``open-api.json``; unknown fields are ignored so additive API changes do not break
the client.
"""

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class StatusInfo(_Model):
    code: int
    description: str = ""
    details: list[str] = Field(default_factory=list)
    extensions: dict[str, Any] | None = None


class TokenInfo(_Model):
    token: str = Field(repr=False)
    valid_until: dt.datetime = Field(alias="validUntil")


class Challenge(_Model):
    challenge: str
    timestamp: dt.datetime
    timestamp_ms: int = Field(alias="timestampMs")


class AuthInit(_Model):
    reference_number: str = Field(alias="referenceNumber")
    authentication_token: TokenInfo = Field(alias="authenticationToken")


class AuthStatus(_Model):
    status: StatusInfo


class AuthTokens(_Model):
    access_token: TokenInfo = Field(alias="accessToken")
    refresh_token: TokenInfo = Field(alias="refreshToken")


class RefreshedToken(_Model):
    access_token: TokenInfo = Field(alias="accessToken")


class PublicKeyCertificate(_Model):
    certificate: str
    public_key_id: str | None = Field(default=None, alias="publicKeyId")
    valid_from: dt.datetime = Field(alias="validFrom")
    valid_to: dt.datetime = Field(alias="validTo")
    usage: list[str]


class OpenSession(_Model):
    reference_number: str = Field(alias="referenceNumber")
    valid_until: dt.datetime = Field(alias="validUntil")


class SentInvoice(_Model):
    reference_number: str = Field(alias="referenceNumber")


class InvoiceStatus(_Model):
    reference_number: str = Field(alias="referenceNumber")
    invoice_number: str | None = Field(default=None, alias="invoiceNumber")
    ksef_number: str | None = Field(default=None, alias="ksefNumber")
    acquisition_date: dt.datetime | None = Field(default=None, alias="acquisitionDate")
    status: StatusInfo


class UpoPage(_Model):
    reference_number: str = Field(alias="referenceNumber")
    download_url: str = Field(alias="downloadUrl")


class Upo(_Model):
    pages: list[UpoPage] = Field(default_factory=list)


class SessionStatus(_Model):
    status: StatusInfo
    invoice_count: int | None = Field(default=None, alias="invoiceCount")
    successful_invoice_count: int | None = Field(default=None, alias="successfulInvoiceCount")
    failed_invoice_count: int | None = Field(default=None, alias="failedInvoiceCount")
    upo: Upo | None = None


class MetadataSeller(_Model):
    nip: str
    name: str | None = None


class MetadataBuyerId(_Model):
    type: str
    value: str | None = None


class MetadataBuyer(_Model):
    identifier: MetadataBuyerId
    name: str | None = None


class InvoiceMetadata(_Model):
    ksef_number: str = Field(alias="ksefNumber")
    invoice_number: str = Field(alias="invoiceNumber")
    issue_date: dt.date = Field(alias="issueDate")
    acquisition_date: dt.datetime = Field(alias="acquisitionDate")
    seller: MetadataSeller
    buyer: MetadataBuyer
    net_amount: float = Field(alias="netAmount")
    gross_amount: float = Field(alias="grossAmount")
    vat_amount: float = Field(alias="vatAmount")
    currency: str
    invoice_hash: str | None = Field(default=None, alias="invoiceHash")


class InvoiceMetadataPage(_Model):
    has_more: bool = Field(alias="hasMore")
    is_truncated: bool = Field(alias="isTruncated")
    invoices: list[InvoiceMetadata]
