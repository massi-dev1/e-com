"""Shared test configuration and fixtures."""

import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@localhost:5432/ecommerce_test",
)
