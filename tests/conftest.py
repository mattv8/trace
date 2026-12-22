"""PostgreSQL integration tests use a fresh schema, never the application DSN."""

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


@pytest.fixture
def empty_identity_db():
    dsn = os.getenv("TRACE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set TRACE_TEST_DATABASE_URL for PostgreSQL integration tests")
    schema = f"trace_test_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        identifier = sql.Identifier(schema)
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        try:
            yield make_conninfo(dsn, options=f"-csearch_path={schema}")
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(identifier))


@pytest.fixture
def identity_db(empty_identity_db):
    from tracecad.identity.db import migrate

    migrate(empty_identity_db)
    return empty_identity_db
