"""End-to-end against the real KSeF TEST environment.

Skipped by default; run with ``KSEFHUB_LIVE_TESTS=1 pytest -m live``. Uses a fresh random NIP and
a self-signed certificate (accepted only on TEST), so it needs no secrets. Expect failures
during the daily maintenance window (16:00-18:00).
"""

import asyncio
import datetime as dt
import os

import pytest

from factories import invoice
from ksef_hub.domain import ksef_number
from ksef_hub.domain.invoice import Party
from ksef_hub.domain.nip import random_test_nip
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.ksef.auth import KsefAuthenticator
from ksef_hub.ksef.certs import self_signed_person
from ksef_hub.ksef.client import KsefClient
from ksef_hub.ksef.gateway import KsefTestGateway, OutcomeState

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("KSEFHUB_LIVE_TESTS") != "1", reason="set KSEFHUB_LIVE_TESTS=1"
    ),
]


async def test_send_invoice_get_ksef_number_and_upo() -> None:
    seller, buyer = random_test_nip(), random_test_nip()
    client = KsefClient()
    gateway = KsefTestGateway(client, KsefAuthenticator(client, self_signed_person(seller), seller))
    today = dt.date.today()
    data = invoice(
        number=f"LIVE/{dt.datetime.now():%Y%m%d%H%M%S}",
        issue_date=today,
        sale_date=today,
        payment_due=today + dt.timedelta(days=7),
        seller=Party(name="Test Live Sp. z o.o.", nip=seller, address_line1="ul. Testowa 1"),
        buyer=Party(name="Nabywca Live", nip=buyer, address_line1="ul. Próbna 2"),
    )
    try:
        submission = await gateway.submit(build_fa3(data))
        for _ in range(60):
            result = await gateway.outcome(submission)
            if result.state is not OutcomeState.PENDING:
                break
            await asyncio.sleep(2)
        assert result.state is OutcomeState.ACCEPTED, result
        assert result.ksef_number and ksef_number.is_valid(result.ksef_number)
        assert result.ksef_number.startswith(seller)
        assert b"Potwierdzenie" in await gateway.upo(submission)
        # the same invoice again: KSeF reports a duplicate of the accepted one
        again = await gateway.submit(build_fa3(data))
        for _ in range(60):
            duplicate = await gateway.outcome(again)
            if duplicate.state is not OutcomeState.PENDING:
                break
            await asyncio.sleep(2)
        assert duplicate.duplicate and duplicate.ksef_number == result.ksef_number
    finally:
        await gateway.aclose()
