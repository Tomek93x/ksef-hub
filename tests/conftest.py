"""Shared fixtures. Tests never use the network; the database tests use a separate database
(``KSEFHUB_TEST_DATABASE_URL``, created on demand). Without a reachable Postgres they are skipped
locally and fail in CI (``KSEFHUB_REQUIRE_DB=1``)."""

import asyncio
import os
from collections.abc import AsyncIterator, Iterator

import pytest

TEST_DB_URL = os.environ.get(
    "KSEFHUB_TEST_DATABASE_URL", "postgresql+asyncpg://ksefhub:ksefhub@localhost:5434/ksefhub_test"
)
# Settings are read lazily; point everything at the test database and safe defaults.
os.environ["KSEFHUB_DATABASE_URL"] = TEST_DB_URL
os.environ["KSEFHUB_ENVIRONMENT"] = "test"
os.environ["KSEFHUB_LLM_PROVIDER"] = "fake"
os.environ["KSEFHUB_KSEF_MODE"] = "simulator"
os.environ.setdefault("KSEFHUB_REDIS_URL", "redis://localhost:6381/15")
for key in ("KSEFHUB_KSEF_CERT_PEM", "KSEFHUB_KSEF_KEY_PEM", "KSEFHUB_GEMINI_API_KEY"):
    os.environ.pop(key, None)


async def _ensure_database() -> None:
    import asyncpg

    raw = TEST_DB_URL.replace("postgresql+asyncpg://", "postgresql://")
    base, name = raw.rsplit("/", 1)
    conn = await asyncpg.connect(f"{base}/postgres", timeout=3)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


@pytest.fixture(scope="session")
def migrated_db() -> Iterator[str]:
    try:
        asyncio.run(_ensure_database())
    except (OSError, ConnectionError, TimeoutError) as exc:
        if os.environ.get("KSEFHUB_REQUIRE_DB") == "1":
            raise
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    from alembic import command
    from alembic.config import Config

    config = Config("alembic.ini")
    config.attributes["database_url"] = TEST_DB_URL
    config.attributes["configure_logger"] = False
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    yield TEST_DB_URL


@pytest.fixture
async def db(migrated_db: str) -> AsyncIterator[None]:
    """A clean database for one test (tables truncated afterwards)."""
    from sqlalchemy import text

    from ksef_hub.db import get_engine, get_sessionmaker

    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    yield
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.execute(
            text("TRUNCATE users, uploaded_files, invoices, events RESTART IDENTITY CASCADE")
        )
    await engine.dispose()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
