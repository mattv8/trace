"""PostgreSQL integration tests use a fresh schema, never the application DSN."""

import os
import shutil
import sys
import warnings
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
import shards
from psycopg import sql
from psycopg.conninfo import make_conninfo

_TESTS_DIR = Path(__file__).resolve().parent


@pytest.fixture(autouse=True)
def cleanup_lab_runs():
    module = sys.modules.get("tracecad.lab_runs")
    existing = set(module._runs) if module else set()
    yield
    module = sys.modules.get("tracecad.lab_runs")
    if module is not None:
        for key in set(module._runs) - existing:
            runs = module._runs.pop(key)
            try:
                try:
                    with runs._lock:
                        open_runs = list(runs._open)
                    for name, run_id in open_runs:
                        runs.stop(name, run_id)
                finally:
                    runs.release()
            except Exception as error:  # noqa: BLE001 - clean the remaining entries too
                warnings.warn(f"Could not release lab runs for {key}: {error}", stacklevel=1)


def pytest_runtest_setup(item):
    marker = item.get_closest_marker("kicad")
    if marker:
        missing = ([] if shutil.which(os.getenv("KICAD_CLI", "")) else ["KICAD_CLI"])
        missing.extend(name for name in marker.args if not os.getenv(name))
        if missing:
            pytest.skip(f"Set {', '.join(missing)} for KiCad tests")


def pytest_addoption(parser):
    parser.addoption("--shard", metavar="K/N", type=shards.parse, help="run part K of N of the test files")


def _shard_assignment(config) -> tuple[int, int, dict[str, int]] | None:
    if hasattr(config, "_trace_shard_assignment"):
        return config._trace_shard_assignment
    if not (shard := config.getoption("--shard")):
        assigned = None
    else:
        part, count = shard
        files = [path.name for path in _TESTS_DIR.glob("test_*.py")]
        assigned = (part, count, shards.assign(files, count))
    config._trace_shard_assignment = assigned
    return assigned


def pytest_ignore_collect(collection_path, config):
    if (assigned := _shard_assignment(config)) is not None:
        part, _, parts = assigned
        resolved = collection_path.resolve()
        if resolved.parent == _TESTS_DIR and parts.get(resolved.name, part) != part:
            return True
    return None


def pytest_collection_modifyitems(config, items):
    if (assigned := _shard_assignment(config)) is None:
        return
    part, count, known_parts = assigned
    outside = {
        item.path.name
        for item in items
        if not (item.path.resolve().parent == _TESTS_DIR and item.path.name in known_parts)
    }
    outside_parts = shards.assign(outside, count) if outside else {}

    def assigned_part(item) -> int:
        if item.path.resolve().parent == _TESTS_DIR and item.path.name in known_parts:
            return known_parts[item.path.name]
        return outside_parts[item.path.name]

    deselected = [item for item in items if assigned_part(item) != part]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = [item for item in items if assigned_part(item) == part]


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
