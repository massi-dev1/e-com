"""Shared test configuration and fixtures."""

import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5432/ecomdb_test",
)