"""Fast schema smoke tests that do not require a running database."""

from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from app.models import Base


def test_all_mappers_configure() -> None:
    """Catch ambiguous relationships and unresolved model references."""

    configure_mappers()
    assert len(Base.metadata.tables) == 108


def test_all_postgresql_ddl_compiles() -> None:
    """Catch invalid PostgreSQL constraints and indexes before migration work."""

    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        str(CreateTable(table).compile(dialect=dialect))
        for index in table.indexes:
            str(CreateIndex(index).compile(dialect=dialect))
