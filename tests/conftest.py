"""Safe real-PostgreSQL test configuration and shared fixtures."""

import asyncio
import os
import re
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession


def pytest_asyncio_loop_factories(config, item):
    """Use the loop async psycopg requires on Windows without global policies."""
    if sys.platform == "win32":
        return {"selector": asyncio.SelectorEventLoop}
    return {"default": asyncio.new_event_loop}


class _BootstrapSettings(BaseSettings):
    database_url: str

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


def _resolve_test_database_url() -> str:
    explicit = os.getenv("TEST_DATABASE_URL")
    development_url = make_url(_BootstrapSettings().database_url)
    test_url = make_url(explicit) if explicit else development_url.set(
        database=f"{development_url.database}_test"
    )
    database_name = test_url.database or ""
    if database_name == development_url.database or not database_name.endswith("_test"):
        raise RuntimeError("Tests require a dedicated database whose name ends with '_test'")
    if not re.fullmatch(r"[A-Za-z0-9_]+", database_name):
        raise RuntimeError("Unsafe test database name")
    return test_url.render_as_string(hide_password=False)


TEST_DATABASE_URL = _resolve_test_database_url()
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["ENVIRONMENT"] = "test"
os.environ["READINESS_CHECK_REDIS"] = "false"
os.environ["READINESS_CHECK_RABBITMQ"] = "false"

def _ensure_database_exists() -> None:
    test_url = make_url(TEST_DATABASE_URL)
    database_name = test_url.database
    admin_url = test_url.set(database="postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as connection:
            exists = connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": database_name},
            )
            if not exists:
                connection.exec_driver_sql(f'CREATE DATABASE "{database_name}"')
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def migrated_test_database() -> Iterator[None]:
    _ensure_database_exists()
    command.upgrade(Config("alembic.ini"), "head")
    yield


@pytest_asyncio.fixture
async def db_session(migrated_test_database: None) -> AsyncIterator[AsyncSession]:
    from app.database import engine

    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()


@pytest.fixture
def open_financial_period():
    async def ensure_open_period(session: AsyncSession, at: datetime):
        from app.models.governance import FinancialPeriod

        period = await session.scalar(
            select(FinancialPeriod).where(
                FinancialPeriod.period_start <= at,
                FinancialPeriod.period_end > at,
            )
        )
        if period is None:
            previous_end = await session.scalar(
                select(func.max(FinancialPeriod.period_end)).where(
                    FinancialPeriod.period_end <= at
                )
            )
            next_start = await session.scalar(
                select(func.min(FinancialPeriod.period_start)).where(
                    FinancialPeriod.period_start > at
                )
            )
            period = FinancialPeriod(
                period_start=previous_end or at - timedelta(days=1),
                period_end=next_start or at + timedelta(days=1),
                state="OPEN",
            )
            session.add(period)
        else:
            period.state = "OPEN"
        await session.flush()
        return period

    return ensure_open_period
