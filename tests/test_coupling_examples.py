"""The example boards: valid designs whose declared chip fits the reviewed module."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tracecad.engine import Design
from tracecad.sim.firmware.circuit import BenchCircuit, select
from tracecad.sim.firmware.coupling_contracts import Coupling
from tracecad.sim.firmware.esp32 import check_mapping
from tracecad.sim.firmware.variants import NOMINAL, REFINED

EXAMPLES = Path(__file__).parents[1] / "examples" / "coupling"


def board(name):
    return json.loads((EXAMPLES / f"{name}.json").read_text())


@pytest.mark.parametrize("name", ["oscillator", "pump", "brownout-level0", "brownout-level4"])
def test_example_board_is_valid_and_its_coupling_fits(name):
    raw = board(name)
    stored = Design.model_validate(raw).model_dump(mode="json", exclude_none=True)
    coupling = Coupling.model_validate(select(stored)).model_dump(exclude_none=True)
    assert coupling == Coupling.model_validate(select(raw)).model_dump(exclude_none=True)
    check_mapping(raw, coupling)
    bench = next(bench for bench in raw["simulation_spec"]["testbenches"] if bench["id"] == coupling["bench"])
    for corner in bench["corners"]:
        for variant in (NOMINAL, REFINED):
            BenchCircuit(raw, coupling, corner["id"], variant)


@pytest.mark.parametrize("field, message", [("bench", "unknown coupling bench"), ("ref", "unknown coupled component")])
def test_design_with_a_loose_coupling_is_refused(field, message):
    raw = board("oscillator")
    raw["simulation_spec"]["couplings"][0][field] = "missing"
    with pytest.raises(ValidationError, match=message):
        Design.model_validate(raw)
