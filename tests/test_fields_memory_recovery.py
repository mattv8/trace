"""Memory recovery: scope validation, availability and the recovery options that a memory-limited calculation offers."""

import hashlib
import json
import re
import shutil
import uuid
import weakref
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shapely
from fields_boards import MIB, ROOM, quiet
from recorded import record as simulate
from test_fields_engine import EXAMPLES, LOAD_STEP, _example

from tracecad.fields import Options, calculate, engine, memory
from tracecad.fields.board import Board
from tracecad.fields.recovery import (
    ScopeInfo,
    build_availability,
    build_scope,
    scoped_inputs,
    suggest_recovery_options,
)
from tracecad.fields.run import Run
from tracecad.sim.placement import place
from tracecad.sim.record import Record

ONE_HEIGHT = Options(heights_mm=(1.0,))
TIGHT_MIB = 410  # The window of the plane feed fits its second mesh here; the whole run gets only the first mesh.
SCARCE_MIB = 300  # Not even the scoped second mesh fits.
THREE_NET_MIB = 414  # The whole run stops after its first mesh here and the hotspot window fits.


def test_scope_options_round_trip():
    options = Options.from_json({"nets": ["V5"], "time_window_s": [0.1, 0.2]})
    assert options.nets == ("V5",)
    assert options.time_window_s == (0.1, 0.2)


@pytest.mark.parametrize("value", [[], ["V5", "V5"], [""], ["\ud800"], ["x"] * 17])
def test_invalid_net_scope(value):
    with pytest.raises(ValueError, match="nets"):
        Options.from_json({"nets": value})


@pytest.mark.parametrize("value", [[], [0, 0], [-1, 2], [0, float("inf")], [True, 2]])
def test_invalid_time_scope(value):
    with pytest.raises(ValueError, match="time_window_s"):
        Options.from_json({"time_window_s": value})


def test_unknown_mesh_error_remains_unknown():
    result = build_availability({"error_pct": None, "limited_by": "memory"}, is_magnetic_coarse=True,
                                electric_present=False, electric_note="memory", is_scoped=False)
    assert result["mesh_convergence"] == {"state": "unknown", "error_pct": None, "limited_by": "memory"}
    assert result["magnetic_field"]["state"] == "reduced"
    assert result["electric_field"]["state"] == "omitted"


def test_return_path_omitted_by_scope_when_its_net_is_excluded():
    result = build_availability({"error_pct": None, "limited_by": "memory"}, is_magnetic_coarse=False,
                                electric_present=False, electric_note="", is_scoped=True, has_returns=False, has_without_return=True,
                                excluded_return_plane=True)
    assert result["return_path"] == {"state": "omitted", "reason": "scope", "note": "Return plane net excluded by selected net scope."}


def test_partial_return_availability():
    result = build_availability({"error_pct": None, "limited_by": "memory"}, is_magnetic_coarse=False,
                                electric_present=False, electric_note="", is_scoped=True,
                                has_returns=True, has_without_return=True, excluded_return_plane=True)
    assert result["return_path"] == {"state": "reduced", "reason": "partial_return",
                                     "note": "Return path could not be calculated for every net."}


def test_time_scope_without_return_plane_is_no_return():
    result = build_availability({"error_pct": None, "limited_by": "memory"}, is_magnetic_coarse=False,
                                electric_present=False, electric_note="", is_scoped=True,
                                has_returns=False, has_without_return=False)
    assert result["return_path"] == {"state": "omitted", "reason": "no_return",
                                     "note": "No return path could be calculated."}


def test_clipped_window_reports_effective_and_requested_bounds():
    record = Record("tran", "s", np.arange(11.0), {"A": np.arange(11.0)}, {}, {}, {}, "", (), {})
    board = Board("", None, {"A": SimpleNamespace()}, {}, (0, 0, 1, 1), None)
    options = Options(time_window_s=(8.0, 12.0))
    _, sliced = scoped_inputs(board, record, options)
    scope = build_scope(options, omitted_nets=[], full_span_s=(0.0, 10.0),
                        effective_window_s=(float(sliced.x[0]), float(sliced.x[-1])))
    assert scope["time_window_s"] == [8.0, 10.0]
    assert scope["requested_time_window_s"] == [8.0, 12.0]


def test_no_recovery_option_for_a_known_mesh_error():
    known = {"error_pct": 2.0, "limited_by": "agreement"}
    scope = ScopeInfo({}, None, None, (), 1.0, 1.0)
    assert suggest_recovery_options(scope, solution=None, places=[], mesh=known, options=Options(), room_bytes=1.0) == []


def test_time_scope_does_not_mutate_record():
    record = Record("tran", "s", np.arange(5.0), {"A": np.arange(5.0)}, {}, {}, {}, "", (), {})
    board = Board("", None, {"A": SimpleNamespace()}, {}, (0, 0, 1, 1), None)
    _, sliced = scoped_inputs(board, record, Options.from_json({"time_window_s": [1.2, 2.2]}))
    np.testing.assert_array_equal(sliced.x, [1.2, 2, 2.2])
    np.testing.assert_array_equal(sliced.nets["A"], sliced.x)
    assert len(record.x) == 5
    with pytest.raises(ValueError, match="transient"):
        scoped_inputs(board, replace(record, analysis="ac"), Options(time_window_s=(1, 2)))


def test_sample_memory_counts_retained_and_interpolated_arrays_once():
    samples = np.arange(11.0)
    record = Record("tran", "s", samples, {"A": samples}, {}, {}, {}, "", (), {})
    board = Board("", None, {"A": SimpleNamespace(pads={})}, {}, (0, 0, 1, 1), None)
    _, sliced = scoped_inputs(board, record, Options(time_window_s=(2.5, 8.5)))
    run = Run(board, sliced, (), {}, {}, retained=record)
    solution = SimpleNamespace(course=np.empty((0, len(sliced.x))), axis=sliced.x)
    assert memory._for_samples(run, solution) == memory._held([record, sliced, run.amperes])
    assert memory._for_samples(run, solution) > memory._held([sliced, run.amperes])


def test_missing_current_and_return_are_reported_truthfully():
    result = build_availability({"error_pct": None, "limited_by": "memory"}, is_magnetic_coarse=False,
                                electric_present=False, electric_note="", is_scoped=True, has_returns=False,
                                has_without_return=True, magnetic_present=False)
    assert result["return_path"]["reason"] == "no_return"
    assert result["magnetic_field"]["reason"] == "no_current"


def test_net_scope_prunes_recorded_pins_and_nets():
    a, b = ("A", "1"), ("B", "1")
    board = Board("", None, {"A": SimpleNamespace(pads={a: None}), "B": SimpleNamespace(pads={b: None})},
                  {}, (0, 0, 1, 1), None)
    samples = np.arange(5.0)
    record = Record("tran", "s", samples, {"A": samples, "B": samples},
                    {a: samples, b: samples}, {a: samples, b: samples}, {}, "", (), {})
    scoped_board, scoped = scoped_inputs(board, record, Options(nets=("A",)))
    assert list(scoped_board.nets) == ["A"]
    assert list(scoped.nets) == ["A"]
    assert list(scoped.pads) == [a]
    assert list(scoped.pad_volts) == [a]
    assert len(record.pads) == 2


@pytest.fixture(scope="module")
def feed():
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    return _example("plane-feed", LOAD_STEP)


def _calculate(feed, mib, options=ONE_HEIGHT):
    return calculate(*feed, options, quiet, replace(ROOM, memory_bytes=mib * MIB))


def test_picture_released_before_extra_refinement(feed, monkeypatch):
    seconds = [0.0]
    pictures = []
    original_picture, original_go_on = engine.Picture, engine._Refinement.go_on

    class TrackedPicture(original_picture):
        def field_set(self, most_bytes):
            result = super().field_set(most_bytes)
            pictures.append(weakref.ref(self))
            seconds[0] = 10000.0
            return result

    def go_on(refinement):
        if pictures:
            assert pictures[-1]() is None
        return original_go_on(refinement)

    monkeypatch.setattr(engine, "Picture", TrackedPicture)
    monkeypatch.setattr(engine._Refinement, "go_on", go_on)
    room = replace(ROOM, memory_bytes=1400 * MIB, seconds_left=lambda: seconds[0])
    result = calculate(*feed, ONE_HEIGHT, quiet, room)
    assert result.summary["limits"]["mesh"]["error_pct"] is not None
    assert len(pictures) >= 2


def test_full_room_completes_two_meshes_and_offers_no_recovery(feed):
    limits = _calculate(feed, 1400).summary["limits"]
    assert limits["mesh"]["error_pct"] is not None
    assert limits["recovery_options"] == []


def test_window_discloses_prior_history_and_clamps_places(feed):
    axis = feed[2].x
    start = float(axis[0] + 0.7 * (axis[-1] - axis[0]))
    stop = float(axis[0] + 0.9 * (axis[-1] - axis[0]))
    result = _calculate(feed, 1400, replace(ONE_HEIGHT, time_window_s=(start, stop))).summary
    limits = result["limits"]
    assert limits["scope"]["missing_prefix_history"] is True
    assert limits["availability"]["current_density"]["reason"] == "window_history"
    assert any("decaying plane eddy currents" in note for note in limits["notes"])
    assert all(start <= place["at"] <= stop for place in result["places"] if place["at"] is not None)


def test_clipped_window_is_published_in_scope_and_notes(feed):
    design, path, record, placed = feed
    record = replace(record, x=np.linspace(0.0, 10.0, len(record.x)))
    limits = _calculate((design, path, record, placed), 1400, replace(ONE_HEIGHT, time_window_s=(8.0, 12.0))).summary["limits"]
    assert limits["scope"]["time_window_s"] == [8.0, 10.0]
    assert limits["scope"]["requested_time_window_s"] == [8.0, 12.0]
    assert any("time window [8.0, 10.0]" in note for note in limits["notes"])


def test_time_only_run_without_plane_reports_no_return(feed, monkeypatch):
    original = Board.read

    def read(cls, design, path, stack):
        board = original(design, path, stack)
        return replace(board, nets={name: replace(net, fills={}) for name, net in board.nets.items()})

    monkeypatch.setattr(Board, "read", classmethod(read))
    axis = feed[2].x
    window = (float(axis[1]), float(axis[-1]))
    limits = _calculate(feed, 1400, replace(ONE_HEIGHT, time_window_s=window)).summary["limits"]
    assert limits["availability"]["return_path"]["reason"] == "no_return"


def test_tight_room_offers_a_fitting_option_that_completes_two_meshes_in_the_same_room(feed):
    limits = _calculate(feed, TIGHT_MIB).summary["limits"]
    assert (limits["mesh"]["error_pct"], limits["mesh"]["limited_by"]) == (None, "memory")
    option = next(option for option in limits["recovery_options"] if option["fits_memory"])
    assert option["estimated_mib"] <= option["budget_mib"] == TIGHT_MIB
    assert "time outside the window" in option["omits"][0]

    recovered = _calculate(feed, TIGHT_MIB, Options.from_json(option["options"])).summary
    assert recovered["limits"]["mesh"]["error_pct"] is not None
    assert recovered["limits"]["scope"]["time_window_s"] == option["options"]["time_window_s"]
    assert recovered["limits"]["scope"]["omitted_nets"] == []
    assert recovered["limits"]["availability"]["voltage_drop"]["state"] == "scoped"


def test_scarce_room_reports_options_that_do_not_fit(feed):
    options = _calculate(feed, SCARCE_MIB).summary["limits"]["recovery_options"]
    assert options
    assert all(not option["fits_memory"] and option["estimated_mib"] > option["budget_mib"] for option in options)


def test_fine_refinement_estimates_all_mesh_transitions(feed, monkeypatch):
    estimates = []
    original = memory.estimate_scoped_second_mesh

    def estimate(run, solution, pitch, divisions, refine, room_bytes):
        estimates.append((pitch, bool(refine), bool(solution.currents.eddies)))
        return original(run, solution, pitch, divisions, refine, room_bytes)

    monkeypatch.setattr(memory, "estimate_scoped_second_mesh", estimate)
    options = Options.from_json({"heights_mm": [1.0], "refine": [{"net": "V5", "mesh_mm": 0.05}]})
    result = _calculate(feed, TIGHT_MIB, options).summary["limits"]
    assert result["mesh"]["limited_by"] == "memory"
    assert result["recovery_options"]
    assert len(estimates) >= 2
    assert all(has_eddies for _, _, has_eddies in estimates)
    assert all(refined for _, refined, _ in estimates)
    candidate = next(option for option in result["recovery_options"] if option["fits_memory"])
    replay = _calculate(feed, TIGHT_MIB, Options.from_json(candidate["options"])).summary["limits"]["mesh"]
    assert replay["error_pct"] is not None


def _three_net_board(folder: Path) -> tuple[dict, Path]:
    """The plane feed with a second rail, V3V3, from J3 to J4: a copy of J1's footprint and a straight track on the front copper."""
    design = json.loads((EXAMPLES / "plane-feed" / "design.json").read_text())
    source = (EXAMPLES / "plane-feed" / "board.kicad_pcb").read_text()
    first = source.index("\n\t(footprint ")
    j1 = source[first:source.index("\n\t(footprint ", first + 1)]

    def copy_of_j1(ref: str, x: float) -> str:
        block = j1.replace('"J1"', f'"{ref}"').replace("(at 5 10)", f"(at {x} 15)").replace('(net "V5")', '(net "V3V3")')
        return re.sub(r'\(uuid "[^"]+"\)', lambda _: f'(uuid "{uuid.uuid4()}")', block)

    track = (f'\n\t(segment\n\t\t(start 5 15)\n\t\t(end 44 15)\n\t\t(width 0.3)\n\t\t(layer "F.Cu")\n\t\t(net "V3V3")\n'
             f'\t\t(uuid "{uuid.uuid4()}")\n\t)')
    path = folder / "board.kicad_pcb"
    path.write_text(source.rstrip()[:-1] + copy_of_j1("J3", 5) + copy_of_j1("J4", 44) + track + "\n)\n")
    design["components"] += [{"ref": ref, "value": "Aux", "footprint": "copy", "x": x, "y": 15, "rotation": 0,
                              "pins": {"1": "V3V3", "2": "GND"}} for ref, x in (("J3", 5), ("J4", 44))]
    spec = design["simulation_spec"]
    spec["bindings"]["J3"] = {"model": "port", "pin_map": {"supply": "1", "ground": "2"}}
    spec["bindings"]["J4"] = {"model": "port", "pin_map": {"load": "1", "ground": "2"}}
    bench = spec["testbenches"][0]
    bench["sources"].append({"id": "supply3", "net": "V3V3", "kind": "dc", "value": 3.3, "resistance_ohm": 0.02})
    bench["loads"].append({"id": "device3", "net": "V3V3", "at": {"ref": "J4", "pad": "1"},
                           "current": {"kind": "dc", "value": 0.5, "knee_v": 1.0}})
    bench["probes"].append({"id": "aux-load", "kind": "voltage", "net": "V3V3", "at": {"ref": "J4", "pad": "1"}})
    bench["probes"].append({"id": "aux-current", "kind": "current", "source": "supply3"})
    spec["interconnect"][0]["provenance"]["board_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return design, path


@pytest.fixture(scope="module")
def three_nets(tmp_path_factory):
    if not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    design, path = _three_net_board(tmp_path_factory.mktemp("three-nets"))
    placed = place(design, LOAD_STEP, {})
    return design, path, simulate(design, LOAD_STEP).moved(placed), placed


def test_net_scoped_replay_completes_two_meshes_at_the_same_budget(three_nets):
    design, path, recorded, placed = three_nets
    room = replace(ROOM, memory_bytes=THREE_NET_MIB * MIB)
    limits = calculate(design, path, recorded, placed, ONE_HEIGHT, quiet, room).summary["limits"]
    assert (limits["mesh"]["error_pct"], limits["mesh"]["limited_by"]) == (None, "memory")
    candidate = next(option for option in limits["recovery_options"]
                     if option["fits_memory"] and set(option["options"].get("nets", ())) < {"V5", "V3V3", "GND"})

    options = Options.from_json(json.loads(json.dumps(candidate["options"])))
    recovered = calculate(design, path, recorded, placed, options, quiet, room)
    summary = recovered.summary
    omitted = summary["limits"]["scope"]["omitted_nets"]
    assert summary["limits"]["mesh"]["error_pct"] is not None
    assert omitted
    for net in omitted:
        assert summary["nets"][net]["state"] == "omitted"
        assert recovered.header["nets"][net]["state"] == "omitted"
    assert any(f"omitted nets: {', '.join(omitted)}" in note for note in summary["limits"]["notes"])


def test_return_net_excluded_by_scope_is_reported_as_scope(three_nets):
    design, path, recorded, placed = three_nets
    room = replace(ROOM, memory_bytes=1400 * MIB)
    limits = calculate(design, path, recorded, placed, replace(ONE_HEIGHT, nets=("V5",)), quiet, room).summary["limits"]
    assert set(limits["scope"]["omitted_nets"]) == {"GND", "V3V3"}
    assert limits["availability"]["return_path"] == {"state": "omitted", "reason": "scope",
                                                     "note": "Return plane net excluded by selected net scope."}


def test_unrelated_omitted_pour_does_not_exclude_return_plane(three_nets, monkeypatch):
    original = Board.read

    def read(cls, design, path, stack):
        board = original(design, path, stack)
        rail = board.nets["V3V3"]
        rail.fills["F.Cu"] = shapely.box(1, 1, 5, 5)
        return board

    monkeypatch.setattr(Board, "read", classmethod(read))
    limits = _calculate(three_nets, 1400, replace(ONE_HEIGHT, nets=("V5", "GND"))).summary["limits"]
    assert limits["scope"]["omitted_nets"] == ["V3V3"]
    assert limits["availability"]["return_path"].get("reason") != "scope"
