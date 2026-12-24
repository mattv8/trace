"""The example boards: valid designs whose declared chip fits the reviewed module."""

import json
from pathlib import Path

import pytest

from tracecad.engine import Design
from tracecad.sim.firmware.circuit import BenchCircuit, select
from tracecad.sim.firmware.coupling_contracts import Coupling, check_links
from tracecad.sim.firmware.esp32 import check_mapping

EXAMPLES = Path(__file__).parents[1] / "examples" / "coupling"


@pytest.mark.parametrize("name", ["oscillator", "pump"])
def test_example_board_is_valid_and_its_coupling_fits(name):
    raw = json.loads((EXAMPLES / f"{name}.json").read_text())
    spec = raw["simulation_spec"]
    coupling = Coupling.model_validate(select(raw))
    benches = {bench["id"]: [corner["id"] for corner in bench["corners"]] for bench in spec["testbenches"]}
    check_links([coupling], benches, spec["bindings"])
    check_mapping(raw, coupling.model_dump(exclude_none=True))
    couplings = spec.pop("couplings")
    Design.model_validate(raw)
    spec["couplings"] = couplings
    for corner in benches[coupling.bench]:
        for refined in (False, True):
            BenchCircuit(raw, coupling.model_dump(exclude_none=True), corner, refined=refined)
