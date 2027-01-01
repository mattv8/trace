from types import SimpleNamespace

import numpy as np
import pytest

from tracecad.sim.compiler import interconnect
from tracecad.sim.connectivity import Element
from tracecad.sim.placement import _Board
from tracecad.sim.record import _Circuit


@pytest.fixture
def design():
    return {
        "components": [{"ref": "U1", "pins": {"3": "V", "4": "V"}}],
        "simulation_spec": {"bindings": {"U1": {
            "pin_map": {"in": "3"}, "shared_pads": {"in": ["4"]},
        }}},
    }


def test_pad_currents_are_shared_and_balance(design):
    body = SimpleNamespace(name="U1")
    other = SimpleNamespace(name="J1")
    design["simulation_spec"]["bindings"]["J1"] = {"pin_map": {"out": "1"}}
    circuit = SimpleNamespace(
        nets_by_pad={("U1", "3"): "V", ("U1", "4"): "V", ("J1", "1"): "V"},
        case=SimpleNamespace(design=design), parts=[body, other], shunts=[],
        _terminals={"U1": ["in"], "J1": ["out"]},
        _open_pads=set(),
        _shunt_pads=lambda: (),
    )
    balance = SimpleNamespace(knows=lambda body, position: True, end=lambda body, position: body.name)
    piece = SimpleNamespace(settled={"U1": np.array([2e-9]), "J1": np.array([-2e-9])})
    pads = _Circuit.pads(circuit, balance, piece, np.zeros(1))
    assert pads["U1", "3"][0] == pytest.approx(-1e-9, abs=0)
    assert pads["U1", "4"][0] == pytest.approx(-1e-9, abs=0)
    assert sum(value[0] for value in pads.values()) == 0


def test_placement_alias_uses_terminal_name(design):
    design["simulation_spec"]["bindings"]["U1"] = {"pin_map": {"vin": "3"}, "shared_pads": {"vin": ["4"]}}
    board = SimpleNamespace(_bindings=design["simulation_spec"]["bindings"])
    assert _Board._fit(board, (("U1", "3"),), "source")[0] == 2
    assert _Board._fit(board, (("U1", "3"),), "source") == _Board._fit(
        board, (("U1", "4"),), "source"
    )


def entry(terminals):
    return {"id": "wire", "net": "V", "return_net": "GND", "anchor": "root", "terminals": terminals}


def test_joined_pads_and_anchor_alias_are_accepted(design):
    nodes = {"V": "1", "GND": "0"}
    joined = [{"ref": "U1", "pad": pad, "node": "remote"} for pad in ("3", "4")]
    interconnect._check_pads(design, entry(joined), nodes)
    interconnect._check_pads(design, entry([{"ref": "U1", "pad": "4", "node": "root"}]), nodes)
    part = Element("U1", "device", ("1",), {}, {"terminals": ["in"]})
    assert interconnect._split(design, part, {("U1", "4"): "2"}).nodes == ("2",)
    assert interconnect._split(design, part, {("U1", "3"): "2", ("U1", "4"): "2"}).nodes == ("2",)


@pytest.mark.parametrize("terminals", [
    [{"ref": "U1", "pad": "3", "node": "root"}, {"ref": "U1", "pad": "4", "node": "remote"}],
    [{"ref": "U1", "pad": "4", "node": "remote"}],
    [{"ref": "U1", "pad": "3", "node": "remote"}],
])
def test_partial_or_distinct_split_is_rejected(design, terminals):
    with pytest.raises(ValueError, match="INTERCONNECT_SHARED_PAD"):
        interconnect._check_pads(design, entry(terminals), {"V": "1", "GND": "0"})
