"""Audit log: every state change of an invoice and account-level actions."""

from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from ksef_hub.models import Event

Actor = Literal["user", "system", "worker"]


def record(
    session: AsyncSession,
    *,
    user_id: int,
    kind: str,
    message: str,
    actor: Actor = "user",
    invoice_id: int | None = None,
    data: dict[str, Any] | None = None,
) -> Event:
    event = Event(
        user_id=user_id,
        invoice_id=invoice_id,
        actor=actor,
        kind=kind,
        message=message,
        data=data or {},
    )
    session.add(event)
    return event
