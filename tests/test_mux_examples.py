"""The power multiplexer circuits in examples/power-mux, solved from their files like any user design."""

import json
from pathlib import Path

import pytest

from tracecad.engine import Design
from tracecad.sim.service import inspect_design, solve

DIRECTORY = Path(__file__).parents[1] / "examples/power-mux"
# Every bench and corner, with the checks that fail on purpose.
CASES = {
    ("usb-battery", "usb-unplugged", "nominal"): set(),
    ("usb-battery", "usb-unplugged", "low-cell"): set(),
    ("usb-battery", "usb-unplugged", "low-cell-little-storage"): {"rail-minimum"},
    ("usb-battery", "usb-plugged-in", "bouncing-plug"): set(),
    ("usb-battery", "disabled", "nominal"): set(),
    ("usb-battery", "equal-weak-sources", "hunting"): {"one-takeover"},
    ("backup-supply", "main-lost", "nominal"): set(),
    ("backup-supply", "main-lost", "aged-cell"): {"rail-minimum", "backup-carries-load"},
    ("backup-supply", "main-lost", "divider-too-low"): {"rail-minimum"},
    ("backup-supply", "main-lost", "no-cell"): {"rail-minimum", "backup-carries-load"},
    ("backup-supply", "main-returns", "nominal"): set(),
    ("backup-supply", "short-main-dips", "filtered"): set(),
    ("backup-supply", "short-main-dips", "filter-missing"): {"no-takeover"},
    ("backup-supply", "start-on-main", "nominal"): set(),
    ("backup-supply", "start-on-backup", "nominal"): set(),
    ("dual-adapter", "adapter-removed", "nominal"): set(),
    ("dual-adapter", "adapter-removed", "slow-mux"): {"rail-minimum"},
    ("dual-adapter", "adapter-removed", "little-storage"): {"rail-minimum"},
}


def load(name: str) -> dict:
    return Design.model_validate_json((DIRECTORY / f"{name}.json").read_text()).model_dump(mode="json", exclude_none=True)


def checks(name: str, bench: str, corner: str) -> dict[str, dict]:
    design = load(name)
    declared = next(item for item in design["simulation_spec"]["testbenches"] if item["id"] == bench)
    expected = {check["id"] for check in declared["assertions"]}
    assert expected
    results = {check["name"]: check for check in solve(design, {"bench": bench, "corner": corner}).checks()}
    assert results.keys() == expected
    return results


def test_every_case_in_the_files_is_listed():
    found = {(path.stem, bench["id"], corner["id"])
             for path in DIRECTORY.glob("*.json")
             for bench in json.loads(path.read_text())["simulation_spec"]["testbenches"]
             for corner in bench.get("corners") or [{"id": "nominal"}]}
    assert found == set(CASES)


@pytest.mark.parametrize("name", ["usb-battery", "backup-supply", "dual-adapter"])
def test_every_part_pin_and_requirement_is_covered(name):
    report = inspect_design(load(name))
    coverage = report["coverage"]
    assert not coverage["missing"]
    assert {diagnostic["code"] for diagnostic in report["diagnostics"]} == {"UNVERIFIED"}
    for kind in ("terminals", "requirements"):
        assert coverage[kind]["covered"] == coverage[kind]["total"]


@pytest.mark.parametrize("case", CASES, ids="/".join)
def test_example_passes_and_fails_where_it_should(case):
    results = checks(*case)
    assert {name for name, check in results.items() if check["status"] != "pass"} == CASES[case]
    assert {check["status"] for check in results.values()} <= {"pass", "fail"}


@pytest.mark.parametrize(("name", "bench", "missing", "noticed"), [
    ("usb-battery", "disabled", {"usb": 0.0, "cell": 0.0}, "rail-before"),
    ("backup-supply", "short-main-dips", {"main": 2.95}, "dips-happen")])
def test_check_notices_that_nothing_happened(name, bench, missing, noticed):
    """Without a supply the output is off as asked, and without dips nothing takes over. That must not pass."""
    design = load(name)
    bench = next(entry for entry in design["simulation_spec"]["testbenches"] if entry["id"] == bench)
    for source in bench["sources"]:
        source["value"] = missing.get(source["id"], source["value"])
    corner = (bench.get("corners") or [{"id": "nominal"}])[0]["id"]
    results = solve(design, {"bench": bench["id"], "corner": corner}).checks()
    assert {check["name"] for check in results if check["status"] == "fail"} == {noticed}


@pytest.mark.parametrize(("corner", "cell_v", "delay_s", "stored_f"), [
    ("nominal", 3.8, 6.73e-6, 23.5e-6), ("low-cell", 3.3, 6.2e-6, 23.5e-6), ("low-cell-little-storage", 3.3, 6.2e-6, 4.7e-6)])
def test_cell_takeover_follows_from_the_margin_and_the_storage(corner, cell_v, delay_s, stored_f):
    """USB is given up 0.2 V below the cell. The storage then carries the load alone for one delay."""
    load_a, input_f = 0.4, 10e-6
    path_drop = load_a * input_f / (input_f + stored_f) * 0.04
    droop = load_a * delay_s / stored_f
    lowest = checks("usb-battery", "usb-unplugged", corner)["rail-minimum"]["value"]
    assert lowest == pytest.approx(cell_v - 0.2 - path_drop - droop, abs=0.02 * droop + 4e-3)


@pytest.mark.parametrize(("corner", "delay_s", "stored_f"), [
    ("nominal", 1e-4, 800e-6), ("slow-mux", 1e-3, 800e-6), ("little-storage", 1e-4, 100e-6)])
def test_adapter_takeover_follows_from_the_divider_and_the_storage(corner, delay_s, stored_f):
    """The generic model on a 12 V rail: the divider trips at 1.15 V, then 3 A discharge the storage."""
    load_a, input_f, esr, path_ohm = 3.0, 100e-6, 0.03, 0.02
    tripped = 1.15 * (68e3 + 8.2e3) / 8.2e3
    path_a = load_a * input_f / (input_f + stored_f)
    droop = load_a * delay_s / stored_f
    lowest = checks("dual-adapter", "adapter-removed", corner)["rail-minimum"]["value"]
    # Losing the path also shifts its share of the load onto the series resistance of the storage.
    assert lowest == pytest.approx(tripped - path_a * path_ohm - path_a * esr - droop, abs=0.02 * droop + 0.03)
