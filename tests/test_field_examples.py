"""The boards in examples/fields, solved from their files like any user design."""

import json
import shutil
from functools import cache
from pathlib import Path

import pytest
from shapely import LineString, box

from tracecad.engine import Design
from tracecad.sim import service

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
FIELDS = EXAMPLES / "fields"


def load(path: Path) -> dict:
    return Design.model_validate_json(path.read_text()).model_dump(mode="json", exclude_none=True)


def runs(pattern: str = "*.json") -> list[tuple[str, str, str]]:
    return [(path.stem, bench["id"], corner["id"])
            for path in sorted(FIELDS.glob(pattern))
            for bench in json.loads(path.read_text())["simulation_spec"]["testbenches"]
            for corner in bench["corners"]]


@cache
def report(name: str, bench: str, corner: str) -> dict:
    return service.run(load(FIELDS / f"{name}.json"), {"bench": bench, "corner": corner})


@requires_ngspice
@pytest.mark.parametrize("case", runs(), ids="/".join)
def test_every_bench_runs_and_passes_its_checks(case):
    result = report(*case)
    assert result["status"] == "simulated", result["limitations"]
    assert not result["coverage"]["missing"]
    assert result["checks"]
    assert {check["name"]: check["status"] for check in result["checks"]} == {
        check["name"]: "pass" for check in result["checks"]}


def test_the_plane_boards_differ_only_in_the_slot():
    solid, slotted = load(FIELDS / "solid-plane.json"), load(FIELDS / "slotted-plane.json")
    for board in (solid, slotted):
        del board["name"], board["notes"]
    assert solid["constraints"].pop("plane_cutouts") == []
    [slot] = slotted["constraints"].pop("plane_cutouts")
    assert solid == slotted
    [(_, start_x, start_y, end_x, end_y, _)] = slotted["routing"]["segments"]
    trace = LineString([(start_x, start_y), (end_x, end_y)])
    opening = box(slot["x"], slot["y"], slot["x"] + slot["width"], slot["y"] + slot["height"])
    beside_the_slot = trace.difference(opening)
    assert beside_the_slot.geom_type == "MultiLineString", "the slot does not cross the trace"


@requires_ngspice
@pytest.mark.parametrize(("bench", "corner"), [case[1:] for case in runs("solid-plane.json")])
def test_the_slot_does_not_change_the_waveform(bench, corner):
    """The slot is not in the circuit, so ngspice cannot see it."""
    solid, slotted = (report(name, bench, corner) for name in ("solid-plane", "slotted-plane"))
    assert solid["compiled_sha256"] == slotted["compiled_sha256"]
    assert solid["waveform_sha256"] == slotted["waveform_sha256"]


def test_the_converter_is_the_circuit_of_the_converter_example():
    placed, original = load(FIELDS / "switching-converter.json"), load(EXAMPLES / "converters/lmr36510a-5v-switching.json")
    for design in (placed, original):
        for component in design["components"]:
            del component["x"], component["y"], component["rotation"]
    assert placed["components"] == original["components"]
    assert placed["simulation_spec"] == original["simulation_spec"]
