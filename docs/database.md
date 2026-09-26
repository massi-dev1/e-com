# Database Foundation

- Authority: PostgreSQL.
- Application tables: 107.
- Public tables after migration: 108 including `alembic_version`.
- Baseline revision: `47cdbbf91b02`.
- Required extension: `btree_gist`.
- Driver: psycopg through asynchronous SQLAlchemy.
- Development database: `ecomdb`.
- Automated tests derive or require a separate database ending in `_test`; they refuse to use the development database.

The accepted baseline migration is not edited. Every later model change gets a reviewed incremental Alembic revision. Services own commits; `get_db()` only supplies and rolls back sessions.
