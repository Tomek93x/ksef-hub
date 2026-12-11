import base64
import datetime as dt
import json

import pytest
import respx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.padding import MGF1, OAEP
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import Encoding

from factories import TODAY, invoice
from ksef_hub.domain import ksef_number
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.ksef import crypto
from ksef_hub.ksef.auth import KsefAuthenticator
from ksef_hub.ksef.certs import self_signed_person, self_signed_seal
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.gateway import KsefTestGateway, OutcomeState, Submission, outcome_from_status
from ksef_hub.ksef.ratelimit import SlidingWindowLimiter
from recorded import BASE, body, response

NIP = "5260250274"
MF = self_signed_seal("1111111111", "Ministerstwo Finansów (test double)")


class FakeAuth(KsefAuthenticator):
    def __init__(self) -> None:
        self.nip = NIP

    async def access_token(self) -> str:
        return "tok"


def mf_keys() -> list[dict[str, object]]:
    der = base64.b64encode(MF.certificate.public_bytes(Encoding.DER)).decode()
    now = dt.datetime.now(dt.UTC)
    return [
        {
            "certificate": der,
            "certificateId": "x",
            "publicKeyId": crypto.public_key_id(MF.certificate),
            "validFrom": (now - dt.timedelta(days=1)).isoformat(),
            "validTo": (now + dt.timedelta(days=365)).isoformat(),
            "usage": ["SymmetricKeyEncryption"],
        }
    ]


def gateway() -> KsefTestGateway:
    client = KsefClient(limiter=SlidingWindowLimiter([(1000, 1.0)]))
    return KsefTestGateway(client, FakeAuth())


@respx.mock
async def test_submit_encrypts_the_invoice_so_that_mf_can_decrypt_it() -> None:
    respx.get(f"{BASE}/security/public-key-certificates").mock(
        return_value=respx.MockResponse(200, json=mf_keys())
    )
    opened = respx.post(f"{BASE}/sessions/online").mock(return_value=response("open_session"))
    sent = respx.post(url__regex=rf"{BASE}/sessions/online/[^/]+/invoices").mock(
        return_value=response("send_invoice")
    )
    closed = respx.post(url__regex=rf"{BASE}/sessions/online/[^/]+/close").mock(
        return_value=response("close_session")
    )
    xml = build_fa3(invoice(), today=TODAY)
    submission = await gateway().submit(xml)

    assert submission.session_ref == body("open_session")["referenceNumber"]
    assert submission.invoice_ref == body("send_invoice")["referenceNumber"]
    assert closed.call_count == 1
    # Decrypt like KSeF would: RSA-OAEP for the key, AES-256-CBC for the invoice.
    encryption = json.loads(opened.calls.last.request.content)["encryption"]
    private = MF.private_key
    assert isinstance(private, RSAPrivateKey)
    aes_key = private.decrypt(
        base64.b64decode(encryption["encryptedSymmetricKey"]),
        OAEP(mgf=MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    payload = json.loads(sent.calls.last.request.content)
    key = crypto.SessionKey(aes_key, base64.b64decode(encryption["initializationVector"]))
    encrypted = base64.b64decode(payload["encryptedInvoiceContent"])
    assert crypto.aes_decrypt(encrypted, key) == xml
    assert payload["invoiceHash"] == crypto.metadata(xml).sha256_b64
    assert payload["encryptedInvoiceSize"] == len(encrypted)


@respx.mock
async def test_outcome_and_upo_from_recorded_responses() -> None:
    respx.get(url__regex=rf"{BASE}/sessions/[^/]+/invoices/[^/]+/upo").mock(
        return_value=response("invoice_upo")
    )
    respx.get(url__regex=rf"{BASE}/sessions/[^/]+/invoices/[^/]+$").mock(
        return_value=response("invoice_status")
    )
    sub = Submission("S", "I", dt.datetime.now(dt.UTC))
    result = await gateway().outcome(sub)
    assert result.state is OutcomeState.ACCEPTED
    assert result.ksef_number and ksef_number.is_valid(result.ksef_number)
    assert b"NumerKSeFDokumentu" in await gateway().upo(sub)


@respx.mock
async def test_purchases_query_as_buyer_and_page() -> None:
    page = body("query_metadata")
    first = {**page, "hasMore": True}
    route = respx.post(f"{BASE}/invoices/query/metadata").mock(
        side_effect=[respx.MockResponse(200, json=first), respx.MockResponse(200, json=page)]
    )
    now = dt.datetime.now(dt.UTC)
    found = await gateway().purchases(now - dt.timedelta(days=30), now)
    assert len(found) == 2
    sent = json.loads(route.calls[0].request.content)
    assert sent["subjectType"] == "Subject2" and sent["dateRange"]["dateType"] == "Invoicing"
    assert route.calls[1].request.url.params["pageOffset"] == "1"


def test_outcome_mapping() -> None:
    assert outcome_from_status(150, "", []).state is OutcomeState.PENDING
    duplicate = outcome_from_status(440, "", [], original_ksef_number="N")
    assert duplicate.state is OutcomeState.ACCEPTED and duplicate.duplicate
    rejected = outcome_from_status(450, "", ["bad"])
    assert rejected.state is OutcomeState.REJECTED and not rejected.retryable
    assert outcome_from_status(550, "", []).retryable


def test_ksef_number_checksum() -> None:
    recorded = body("invoice_status")["ksefNumber"]
    assert ksef_number.is_valid(recorded)  # real number from KSeF TEST
    assert ksef_number.is_valid("5265877635-20250826-0100001AF629-AF")  # example from the docs
    assert not ksef_number.is_valid(recorded[:-2] + "00")
    made = ksef_number.make(NIP, TODAY, "abcdef012345")
    assert ksef_number.is_valid(made) and made.startswith(f"{NIP}-20261210-ABCDEF012345-")
    with pytest.raises(ValueError):
        ksef_number.make(NIP, TODAY, "abc")


def test_unused_person_credentials_helper() -> None:
    assert self_signed_person(NIP).certificate is not None
