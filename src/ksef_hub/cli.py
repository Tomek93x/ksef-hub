"""Command line: ``ksef-hub <command>``.

* ``make-test-cert`` – a self-signed certificate accepted by the KSeF TEST environment
  (written to files with owner-only permissions; never printed unless asked for);
* ``check-ksef`` – authenticate against KSeF TEST with the configured certificate;
* ``seed-purchases`` – send invoices from the fictional suppliers to the demo company in KSeF
  TEST (self-signed certificates of the suppliers), so purchase sync has something to find;
* ``cleanup-guests`` – remove expired demo accounts now (the worker also does it on a schedule).
"""

import argparse
import asyncio
import base64
import os
import sys
from pathlib import Path

from ksef_hub.config import get_settings
from ksef_hub.domain import nip as nip_rules
from ksef_hub.ksef.certs import self_signed_person, self_signed_seal


def _write_private(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)


def make_test_cert(args: argparse.Namespace) -> int:
    nip = nip_rules.normalize(args.nip)
    if not nip_rules.is_valid(nip):
        print(f"Niepoprawny NIP: {args.nip}", file=sys.stderr)
        return 2
    if args.kind == "seal":
        credentials = self_signed_seal(nip, args.organization, key_type=args.key_type)
    else:
        credentials = self_signed_person(nip, key_type=args.key_type)
    out = Path(args.out)
    cert_path, key_path = out / "ksef-test-cert.pem", out / "ksef-test-key.pem"
    _write_private(cert_path, credentials.cert_pem())
    _write_private(key_path, credentials.key_pem())
    print(f"Zapisano: {cert_path} i {key_path} (tylko środowisko TEST KSeF, NIP {nip}).")
    print("Ustaw w .env lub w Secret (wartości base64, jedna linia):")
    print("  KSEFHUB_KSEF_MODE=test")
    print(f"  KSEFHUB_KSEF_NIP={nip}")
    if args.print_env:
        cert_b64 = base64.b64encode(credentials.cert_pem()).decode()
        key_b64 = base64.b64encode(credentials.key_pem()).decode()
        print(f"  KSEFHUB_KSEF_CERT_PEM={cert_b64}")
        print(f"  KSEFHUB_KSEF_KEY_PEM={key_b64}")
    else:
        print("  KSEFHUB_KSEF_CERT_PEM=<base64 pliku certyfikatu>")
        print("  KSEFHUB_KSEF_KEY_PEM=<base64 pliku klucza>")
        print("  (np. base64 -w0 ksef-test-key.pem; nie wklejaj klucza do repozytorium ani logów)")
    return 0


async def _check_ksef() -> int:
    from ksef_hub.ksef.auth import KsefAuthenticator
    from ksef_hub.ksef.certs import load_pem
    from ksef_hub.ksef.client import KsefClient

    settings = get_settings()
    if not settings.ksef_configured:
        print("Brak certyfikatu (KSEFHUB_KSEF_CERT_PEM / KSEFHUB_KSEF_KEY_PEM): tryb symulatora.")
        return 1
    password = settings.ksef_key_password
    credentials = load_pem(
        settings.ksef_cert_bytes(),
        settings.ksef_key_bytes(),
        password.get_secret_value().encode() if password else None,
    )
    client = KsefClient(settings.ksef_base_url)
    try:
        authenticator = KsefAuthenticator(client, credentials, settings.ksef_nip)
        await authenticator.access_token()
        certificates = await client.public_key_certificates()
    finally:
        await client.aclose()
    print(f"OK: uwierzytelniono w {settings.ksef_base_url} (NIP {settings.ksef_nip}).")
    print(f"Certyfikaty MF do szyfrowania: {len(certificates)}.")
    return 0


async def _seed_purchases(months: int) -> int:
    import datetime as dt

    from ksef_hub.demo.purchases import supplier_invoices
    from ksef_hub.fa3.builder import build_fa3
    from ksef_hub.ksef.auth import KsefAuthenticator
    from ksef_hub.ksef.client import KsefClient
    from ksef_hub.ksef.gateway import KsefTestGateway, OutcomeState

    settings = get_settings()
    today = dt.date.today()
    sent = 0
    by_supplier: dict[str, list[tuple[str, bytes]]] = {}
    for supplier, data in supplier_invoices(settings.ksef_nip, today, months=months):
        by_supplier.setdefault(supplier.nip, []).append(
            (data.number or "", build_fa3(data, today=today))
        )
    from ksef_hub.demo.companies import SUPPLIERS

    for supplier in SUPPLIERS:
        credentials = self_signed_seal(supplier.nip, supplier.name)
        client = KsefClient(settings.ksef_base_url)
        gateway = KsefTestGateway(client, KsefAuthenticator(client, credentials, supplier.nip))
        try:
            for number, xml in by_supplier.get(supplier.nip, []):
                submission = await gateway.submit(xml)
                for _ in range(40):
                    outcome = await gateway.outcome(submission)
                    if outcome.state is not OutcomeState.PENDING:
                        break
                    await asyncio.sleep(2)
                label = outcome.ksef_number or f"{outcome.code} {outcome.message}"
                extra = " (już była w KSeF)" if outcome.duplicate else ""
                print(f"{supplier.name}: {number} -> {label}{extra}")
                sent += outcome.state is OutcomeState.ACCEPTED
        finally:
            await gateway.aclose()
    print(f"Przyjęte faktury zakupowe dla NIP {settings.ksef_nip}: {sent}.")
    return 0


async def _wait_for_db(max_seconds: float, migrated: bool) -> int:
    """Init containers: wait until the database answers (and is at the newest migration)."""
    import time

    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    engine = create_async_engine(get_settings().database_url, pool_pre_ping=True)
    deadline = time.monotonic() + max_seconds
    last = ""
    try:
        while time.monotonic() < deadline:
            try:
                async with engine.connect() as conn:
                    if not migrated:
                        print("database ready")
                        return 0
                    version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
                    if version == head:
                        print(f"database at migration {head}")
                        return 0
                    last = f"migration {version} != {head}"
            except Exception as exc:
                last = type(exc).__name__
            await asyncio.sleep(2)
    finally:
        await engine.dispose()
    print(f"database not ready after {max_seconds:.0f}s: {last}", file=sys.stderr)
    return 1


async def _cleanup() -> int:
    from ksef_hub.db import get_sessionmaker
    from ksef_hub.services.guests import purge_expired

    async with get_sessionmaker()() as session:
        removed = await purge_expired(session)
        await session.commit()
    print(f"Usunięto kont demo: {removed}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ksef-hub", description="KSeF Hub – narzędzia")
    commands = parser.add_subparsers(dest="command", required=True)

    cert = commands.add_parser("make-test-cert", help="certyfikat self-signed dla KSeF TEST")
    cert.add_argument("--nip", default=get_settings().ksef_nip, help="NIP kontekstu (firmy)")
    cert.add_argument("--kind", choices=("person", "seal"), default="seal")
    cert.add_argument("--organization", default="Pixel Forge Sp. z o.o.")
    cert.add_argument("--key-type", choices=("rsa", "ec"), default="rsa")
    cert.add_argument("--out", default="secrets", help="katalog (ignorowany przez git)")
    cert.add_argument(
        "--print-env", action="store_true", help="wypisz gotowe zmienne z kluczem (ostrożnie)"
    )

    commands.add_parser("check-ksef", help="sprawdź uwierzytelnienie w KSeF TEST")
    seed = commands.add_parser(
        "seed-purchases", help="wyślij do KSeF TEST faktury od fikcyjnych dostawców"
    )
    seed.add_argument("--months", type=int, default=2, help="ile miesięcy wstecz (domyślnie 2)")
    commands.add_parser("cleanup-guests", help="usuń wygasłe konta demo")
    wait = commands.add_parser("wait-for-db", help="czekaj na bazę (init container)")
    wait.add_argument("--timeout", type=float, default=300)
    wait.add_argument("--migrated", action="store_true", help="czekaj też na najnowszą migrację")

    args = parser.parse_args(argv)
    if args.command == "make-test-cert":
        return make_test_cert(args)
    if args.command == "check-ksef":
        return asyncio.run(_check_ksef())
    if args.command == "seed-purchases":
        return asyncio.run(_seed_purchases(args.months))
    if args.command == "wait-for-db":
        return asyncio.run(_wait_for_db(args.timeout, args.migrated))
    return asyncio.run(_cleanup())


if __name__ == "__main__":
    raise SystemExit(main())
