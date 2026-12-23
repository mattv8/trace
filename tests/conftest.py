"""PostgreSQL integration tests use a fresh schema, never the application DSN."""

import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo


@pytest.fixture(autouse=True)
def no_machine_kicad(monkeypatch):
    """Keep tests independent of any library installed on the machine."""
    monkeypatch.delenv("KICAD10_SYMBOL_DIR", raising=False)


@pytest.fixture
def clear_chip_library(tmp_path, monkeypatch):
    directory = tmp_path / "symbols"
    directory.mkdir()
    (directory / "Amplifier_Operational.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "LM358"\n'
        '\t\t(property "Description" "Amplifier <catalog>")\n'
        '\t\t(property "Datasheet" "https://example.com/lm358")\n'
        '\t\t(symbol "unit" (pin input line (name "VCC")))\n\t)\n)\n')
    (directory / "MCU_Test.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "STM32F103C8"\n\t)\n'
        '\t(symbol "ESP32-WROOM"\n\t)\n\t(symbol "ATtiny85"\n\t)\n\t(symbol "Z80CPU"\n\t)\n)\n')
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(directory))
    return directory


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
