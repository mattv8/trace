"""PostgreSQL integration tests use a fresh schema, never the application DSN."""

import os
from copy import deepcopy
from uuid import uuid4

import psycopg
import pytest
import shards
from psycopg import sql
from psycopg.conninfo import make_conninfo


def pytest_addoption(parser):
    parser.addoption("--shard", metavar="K/N", type=shards.parse, help="run part K of N of the test files")


def pytest_collection_modifyitems(config, items):
    if not (shard := config.getoption("--shard")):
        return
    part, count = shard
    parts = shards.assign({item.path.name for item in items}, count)
    config.hook.pytest_deselected(items=[item for item in items if parts[item.path.name] != part])
    items[:] = [item for item in items if parts[item.path.name] == part]


@pytest.fixture
def original_garage():
    """Electrical fixture from 08c26cf, before the accessory supervisor."""
    from tracecad.cli import example

    design = example("garage-controller")
    design.pop("routing", None)
    design.pop("schematic_groups", None)
    parts = {part["ref"]: part for part in design["components"]
             if part["ref"] not in {"U7", "Q3", "R14", "R15", "C27", "C28"}}
    parts["C13"] = dict(deepcopy(parts["C16"]), ref="C13", x=20.8, y=13.2, rotation=0)
    for ref in ("C13", "C16", "C17", "C25"):
        parts[ref].update(value="22uF 10V", mpn="GRM31CR71A226KE15L")
    parts["R10"].update(value="100k", mpn="RC0402FR-07100KL")
    parts["R11"].update(value="43.2k", mpn="RC0402FR-0743K2L")
    parts["R12"].update(value="180k", mpn="RC0402FR-07180KL", pins={"1": "BUCK_3V3", "2": "MUX_PR1"})
    parts["R13"].update(value="100k", mpn="RC0402FR-07100KL", pins={"1": "MUX_PR1", "2": "GND"})
    parts["C19"].update(value="100nF 50V", mpn="CL10B104KB8NNNC", pins={"1": "MUX_PR1", "2": "GND"},
                        footprint="Capacitor_SMD:C_0603_1608Metric")
    design["components"] = list(parts.values())
    return design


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
