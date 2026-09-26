import pytest
from pydantic import ValidationError

from app.config import Settings


def test_production_rejects_development_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://user:password@localhost/database",
            environment="production",
            cookie_secure=True,
        )


def test_production_rejects_wildcard_cors() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            database_url="postgresql+psycopg://user:password@localhost/database",
            environment="production",
            session_secret="a-strong-production-secret",
            cookie_secure=True,
            allowed_origins="*",
        )
