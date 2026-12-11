import datetime as dt

import pytest

from factories import TODAY, invoice
from ksef_hub.demo.companies import DEMO_COMPANY
from ksef_hub.domain import ksef_number
from ksef_hub.fa3.builder import build_fa3
from ksef_hub.fa3.schema import validate_fa3
from ksef_hub.ksef.errors import KsefBadRequestError
from ksef_hub.ksef.gateway import OutcomeState
from ksef_hub.ksef.simulator import SimulatedKsef


class Clock:
    def __init__(self) -> None:
        self.value = dt.datetime(2026, 12, 11, 12, 0, tzinfo=dt.UTC)

    def __call__(self) -> dt.datetime:
        return self.value


FROZEN = dt.datetime(2026, 12, 11, 12, 0, tzinfo=dt.UTC)


def demo_xml() -> bytes:
    data = invoice()
    data.seller = DEMO_COMPANY.party()
    return build_fa3(data, today=TODAY)


async def test_accepts_after_processing_delay_with_valid_number() -> None:
    clock = Clock()
    sim = SimulatedKsef(now=clock)
    submission = await sim.submit(demo_xml())
    assert (await sim.outcome(submission)).state is OutcomeState.PENDING
    clock.value += dt.timedelta(seconds=5)
    result = await sim.outcome(submission)
    assert result.state is OutcomeState.ACCEPTED
    assert result.ksef_number and ksef_number.is_valid(result.ksef_number)
    assert result.ksef_number.startswith(DEMO_COMPANY.nip)
    upo = await sim.upo(submission)
    assert result.ksef_number.encode() in upo and b"SYMULATOR" in upo


async def test_same_invoice_gets_the_same_number() -> None:
    sim = SimulatedKsef(processing_delay=dt.timedelta(0))
    first = await sim.outcome(await sim.submit(demo_xml()))
    second = await sim.outcome(await sim.submit(demo_xml()))
    assert first.ksef_number == second.ksef_number


async def test_rejects_invalid_xml_and_foreign_seller() -> None:
    sim = SimulatedKsef(processing_delay=dt.timedelta(0))
    broken = await sim.outcome(await sim.submit(b"<Faktura/>"))
    assert broken.state is OutcomeState.REJECTED and broken.code == 430
    foreign = await sim.outcome(await sim.submit(build_fa3(invoice(), today=TODAY)))
    assert foreign.code == 410
    with pytest.raises(KsefBadRequestError):
        await sim.upo(await sim.submit(b"<Faktura/>"))
    with pytest.raises(KsefBadRequestError):
        await sim.outcome(type(await sim.submit(b"x"))("s", "bogus", FROZEN))


async def test_purchases_are_valid_fa3_addressed_to_the_buyer() -> None:
    sim = SimulatedKsef()
    now = dt.datetime.now(dt.UTC)
    found = await sim.purchases(now - dt.timedelta(days=200), now)
    assert len(found) >= 12
    assert all(ksef_number.is_valid(p.ksef_number) for p in found)
    xml = await sim.download(found[0].ksef_number)
    assert validate_fa3(xml) == []
    assert DEMO_COMPANY.nip.encode() in xml
    with pytest.raises(KsefBadRequestError):
        await sim.download("0000000000-20260101-000000000000-00")
