"""Demo guests: one-click accounts with sample data, removed with all their data after 24 h."""

import datetime as dt
import random
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.demo.companies import CUSTOMERS, DEMO_COMPANY, SERVICES
from ksef_hub.demo.samples import sample_number
from ksef_hub.domain import ksef_number
from ksef_hub.domain.calc import priced_line, with_totals
from ksef_hub.domain.invoice import InvoiceData, Party, PaymentMethod
from ksef_hub.models import Direction, Invoice, InvoiceStatus, User, utcnow
from ksef_hub.services import events
from ksef_hub.services.invoices import _store_data, validate_and_build

GUEST_NAMES = ["Gość", "Rekruter", "Odwiedzający"]


def own_party(nip: str) -> Party:
    party = DEMO_COMPANY.party()
    party.nip = nip
    return party


def _sale(rng: random.Random, number: str, day: dt.date, own_nip: str) -> InvoiceData:
    customer = rng.choice(CUSTOMERS)
    lines = [
        priced_line(p.name, p.unit, Decimal(rng.randint(1, 12)), p.price, p.rate)
        for p in rng.sample(SERVICES, k=rng.randint(1, 3))
    ]
    return with_totals(
        InvoiceData(
            number=number,
            issue_date=day,
            sale_date=day,
            place_of_issue="Warszawa",
            seller=own_party(own_nip),
            buyer=customer.party(),
            lines=lines,
            payment_method=PaymentMethod.TRANSFER,
            payment_due=day + dt.timedelta(days=14),
            bank_account=DEMO_COMPANY.bank_account,
        )
    )


def _history(rng: random.Random, user: User, own_nip: str, today: dt.date) -> list[Invoice]:
    """Six months of sales already "in KSeF" (sample history, clearly marked as such)."""
    invoices: list[Invoice] = []
    for months_back in range(6, -1, -1):
        index = today.year * 12 + today.month - 1 - months_back
        # The current month only up to yesterday (nothing dated in the future).
        last_day = 26 if months_back else today.day - 1
        if last_day < 1:
            continue
        for n in range(rng.randint(2, 4) if months_back else rng.randint(1, 2)):
            day = dt.date(index // 12, index % 12 + 1, rng.randint(1, last_day))
            number = f"FV/{n + 1}/{day:%m/%Y}"
            data = _sale(rng, number, day, own_nip)
            invoice = Invoice(
                user_id=user.id,
                source="seed",
                direction=Direction.SALE,
                status=InvoiceStatus.ACCEPTED,
                confidence={},
                send_attempts=1,
                ksef_mode="simulator",
                ksef_number=ksef_number.make(
                    own_nip, day, f"{user.id:06X}{index % 256:02X}{n:04X}"
                ),
                ksef_acquired_at=dt.datetime.combine(day, dt.time(10, 0), tzinfo=dt.UTC),
                ksef_status_code=200,
                ksef_message="Przykładowa historia (dane demo).",
            )
            _store_data(invoice, data)
            invoices.append(invoice)
    return invoices


async def create_guest(session: AsyncSession, *, own_nip: str, ttl_hours: int) -> User:
    rng = random.Random()
    user = User(
        display_name=rng.choice(GUEST_NAMES),
        is_guest=True,
        expires_at=utcnow() + dt.timedelta(hours=ttl_hours),
    )
    session.add(user)
    await session.flush()
    today = dt.date.today()
    session.add_all(_history(rng, user, own_nip, today))

    # Current month: one draft to finish and one invoice ready to send.
    draft_data = _sale(rng, sample_number(user.id * 10 + 1, today), today, own_nip)
    draft_data.buyer.nip = None  # missing: the draft shows a validation warning to fix
    draft_data.payment_due = None
    draft = Invoice(user_id=user.id, source="manual", direction=Direction.SALE,
                    status=InvoiceStatus.DRAFT, confidence={}, send_attempts=0)  # fmt: skip
    _store_data(draft, draft_data)
    ready = Invoice(user_id=user.id, source="manual", direction=Direction.SALE,
                    status=InvoiceStatus.DRAFT, confidence={}, send_attempts=0)  # fmt: skip
    _store_data(ready, _sale(rng, sample_number(user.id * 10 + 2, today), today, own_nip))
    session.add_all([draft, ready])
    await session.flush()
    validate_and_build(session, ready, own_nip)
    events.record(
        session,
        user_id=user.id,
        actor="system",
        kind="guest_created",
        message="Utworzono konto demo z przykładowymi danymi (usunięcie po 24 h).",
    )
    return user


async def purge_expired(session: AsyncSession, now: dt.datetime | None = None) -> int:
    """Delete expired guests; invoices, files and events go with them (ON DELETE CASCADE)."""
    moment = now or utcnow()
    count = await session.scalar(
        select(func.count()).select_from(User).where(User.expires_at < moment)
    )
    await session.execute(delete(User).where(User.expires_at < moment))
    return int(count or 0)
