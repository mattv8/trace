"""Runs and boards on which a part of the calculation has nothing to work on, or no time."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from fields_boards import ROOM, quiet
from parasitics_boards import FOUR_LAYERS, BoardText
from shapely.geometry import box

from tracecad.fields import (
    Options,
    calculate,
    electric,
    engine,
    memory,
    multigrid,
    picture,
)
from tracecad.fields.board import Board, layers_of
from tracecad.fields.conduction import Copper
from tracecad.fields.dataset import read
from tracecad.fields.options import Refinement, stack_of
from tracecad.fields.raster import Grid
from tracecad.fields.response import MOST_RATES
from tracecad.fields.run import Run
from tracecad.fields.solution import Solution, highest_hz
from tracecad.sim.parasitics.stack import Stackup

AXIS = np.linspace(0, 1e-6, 41)
STEP = 1 / (1 + np.exp(-(AXIS - 3e-7) / 1e-8))


def _board(pads_on_plane=True):
    """A line over a ground plane, and a second one whose current returns at the pad where it came from."""
    ground = "GND" if pads_on_plane else "OTHER"
    text = BoardText().part("J1", p1=("SIG", 3, 5), p2=(ground, 3, 8)).part("R1", p1=("SIG", 27, 5), p2=(ground, 27, 8))
    text.part("U1", p1=("LOOP", 8, 14)).part("U2", p1=("LOOP", 22, 14)).part("U3", p1=(ground, 15, 16.5)).track("SIG", (3, 5), (27, 5)).track("LOOP", (8, 14), (22, 14))
    for x, y in ((3, 8), (27, 8), (15, 16.5)):
        text.via(ground, x, y)
    holes = [] if pads_on_plane else [(x, y, 1.2) for x, y in ((3, 8), (27, 8), (15, 16.5))]
    return text.plane("GND", (0, 0, 30, 20), *holes)


def _record(pads, analysis="tran", axis=AXIS, **more):
    volts = {net: 1.0 * np.ones(len(axis)) for net in ("SIG", "LOOP")} | {"GND": np.zeros(len(axis))}
    return SimpleNamespace(analysis=analysis, axis="Hz" if analysis == "ac" else "s", x=axis, nets=volts, pads=pads, pad_volts={}, missing={}, approximate={}, **more)


def _pads(current, loop=None):
    loop = current / 10 if loop is None else loop
    return {("J1", "1"): current, ("J1", "2"): -current, ("R1", "1"): -current, ("R1", "2"): current,
            ("U1", "1"): loop, ("U2", "1"): -loop, ("U3", "1"): 0 * loop}


def _summary(tmp_path, record, text=None, heights=(1.0,), **options):
    text = text or _board()
    design = {**text.design, "simulation_spec": {"ground": "GND"}}
    return calculate(design, text.write(tmp_path), record, [], Options(heights_mm=heights, **options), quiet, ROOM).summary


def _detours(summary):
    return {place["net"]: place["value"] for place in summary["places"] if place["kind"] == "detour"}


def test_a_net_that_returns_at_one_pad_costs_no_other_net_its_return_path(tmp_path, monkeypatch):
    """The plane's current of LOOP is rounding only. The solver for large networks never settles on that."""
    record = _record(_pads(STEP, STEP / 3))
    known = _detours(_summary(tmp_path, record, mesh_mm=0.2))
    monkeypatch.setattr(multigrid, "_DIRECT", 100)
    summary = _summary(tmp_path, record, mesh_mm=0.2)
    assert set(known) == {"SIG", "LOOP"}
    assert _detours(summary) == pytest.approx(known, rel=1e-3)
    assert not any("return path" in note for note in summary["limits"]["notes"])


def test_a_return_path_that_fails_is_named_and_the_others_stay(tmp_path, monkeypatch):
    conduct = Copper.conduct

    def failing(self, net, drive):
        if net == "GND" and drive.amperes.shape[1] == 2 and np.abs(drive.amperes[:, 1]).any():
            raise ValueError("does not settle")
        if net == "GND" and drive.amperes.shape[1] == 1 and np.abs(drive.amperes).max() < 0.5:
            raise ValueError("does not settle")
        return conduct(self, net, drive)

    text, record = _board(), _record(_pads(STEP, STEP / 3))
    monkeypatch.setattr(Solution, "_ground_beside", lambda self, plane, net, pin: ("J1", "2") if pin in (("J1", "1"), ("U1", "1")) else ("R1", "2"))
    monkeypatch.setattr(Copper, "conduct", failing)
    summary = _summary(tmp_path, record, text, mesh_mm=0.4)
    assert set(_detours(summary)) == {"SIG"}
    assert "The return path of LOOP could not be calculated." in summary["limits"]["notes"]


@pytest.mark.parametrize("pads", [{}, _pads(5e-10 * STEP)])
def test_a_run_without_current_still_has_voltages_and_an_electric_field(tmp_path, pads):
    text = _board()
    design = {**text.design, "simulation_spec": {"ground": "GND"}}
    found = calculate(design, text.write(tmp_path), _record(pads), [], Options(heights_mm=(0.5,)), quiet, ROOM)
    found.write(tmp_path / "data.trcf")
    assert found.header["electric"] and found.header["electric_surface"] and found.header["magnetic"] is None
    assert {place["kind"] for place in found.summary["places"]} <= {"gap", "impedance", "drop"}


def test_a_plane_without_pads_only_loses_the_return_path(tmp_path):
    text = _board(pads_on_plane=False)
    summary = _summary(tmp_path, _record(_pads(STEP)), text)
    assert not _detours(summary)
    assert {"density", "loss"} <= {place["kind"] for place in summary["places"]}


def test_heat_of_a_sine_is_the_mean_over_a_period(tmp_path):
    axis = np.array([1.0, 10.0])
    steady = _summary(tmp_path, _record(_pads(np.ones(1)), "op", AXIS[:1]), mesh_mm=0.4)
    sine = _summary(tmp_path, _record(_pads(np.ones(2) + 0j), "ac", axis), mesh_mm=0.4)
    one, other = (next(place for place in summary["places"] if (place["kind"], place["net"]) == ("loss", "SIG")) for summary in (steady, sine))
    assert other["value"] == pytest.approx(one["value"] / 2, rel=1e-3)
    assert other["detail"] == "All of the net together, as the mean over a period"


@pytest.mark.parametrize("highest, covered", [(1e9, True), (5e9, False)])
def test_a_sweep_is_ranked_up_to_the_highest_valid_frequency(tmp_path, highest, covered):
    """The current doubles at the last frequency, above what the board allows."""
    axis = np.array([1e6, 1e7, highest]) if covered else np.array([4e9, highest])
    current = np.ones(len(axis)) + 0j
    current[-1] = 2
    summary = _summary(tmp_path, _record(_pads(current), "ac", axis), mesh_mm=0.4)
    assert summary["limits"]["highest_hz"] < 1e9
    ranked = [place["at"] for place in summary["places"] if place["at"] is not None and place["kind"] != "gap"]
    assert ranked and (max(ranked) == 1e7 if covered else max(ranked) == highest)
    first = next(place for place in summary["places"] if place["kind"] == "drop")
    assert summary["nets"][first["net"]]["drop_range"][1] == pytest.approx(first["value"])
    assert any(note.startswith("Places and highest values cover the sweep up to" if covered else "Nothing in this sweep is covered.")
               for note in summary["limits"]["notes"])


def test_a_value_of_one_mesh_only_is_no_difference():
    one = {("detour", "A"): 0.5, ("drop", "A"): 1.0}
    other = {("detour", "B"): 0.5, ("drop", "A"): 1.1, ("detour", "C"): 0.01}
    difference, unsure = engine._compared(one, other)
    assert difference == pytest.approx(0.1 / 1.1)
    assert unsure == [("detour", "A"), ("detour", "B")]


def test_notes_name_what_only_one_mesh_has(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "_compared", lambda one, other: (0.1, [("detour", "SIG")]))
    notes = _summary(tmp_path, _record(_pads(STEP)))["limits"]["notes"]
    assert "Only one of the last two meshes gives the return path of SIG, so its error is unknown." in notes
    assert "Refinement stopped before two meshes agreed. Values may be wrong by up to 20.0 %." in notes


def test_the_valid_frequency_follows_the_diagonal(tmp_path):
    board = SimpleNamespace(bounds=(0.0, 0.0, 30.0, 40.0), stack=FOUR_LAYERS)
    assert highest_hz(board) == pytest.approx(2.998e11 / (20 * 50 * 4.6**0.5), rel=1e-3)


def _drawn(tmp_path, record, **options):
    text = _board()
    design = {**text.design, "simulation_spec": {"ground": "GND"}}
    calculate(design, text.write(tmp_path), record, [], Options(heights_mm=(0.5,), **options), quiet, ROOM).write(tmp_path / "data.trcf")
    return read((tmp_path / "data.trcf").read_bytes())


def _entry(header, name):
    return next(entry for entry in header["copper"] if entry["id"] == name)


def test_tracks_that_need_too_much_room_get_fewer_triangles_and_a_note(tmp_path, monkeypatch):
    record, stored = _record(_pads(STEP)), []
    for share in (0.5, 1e-4):
        monkeypatch.setattr(picture, "_TRACK_SHARE", share)
        header, values = _drawn(tmp_path, record, mesh_mm=0.1)
        entry = _entry(header, "SIG:F.Cu:tracks")
        course = values(header["bases"]["voltage"]["coefficients"])[:, -1]
        stored.append((values(entry["positions"]), values(entry["potential"]).T @ course, len(values(entry["triangles"])), entry["highest"], header["limits"]))
    (fine, fine_volts, many, highest, whole), (few, few_volts, less, same, limits) = stored
    assert less < many / 2 and same == highest
    nearest = np.linalg.norm(fine[:, None] - few[None], axis=2).argmin(axis=0)
    np.testing.assert_allclose(few_volts, fine_volts[nearest], atol=1e-4)
    note = "To fit the file, tracks are drawn with fewer triangles than calculated."
    assert not any(text.startswith(note) for text in whole["notes"])
    stated = next(float(text.split("up to ")[1].split(" %")[0]) for text in limits["notes"] if text.startswith(note))
    assert limits["reproduction_error_pct"] >= max(whole["reproduction_error_pct"], stated - 1)


def test_a_board_with_very_much_copper_gets_fewer_patterns_or_is_refused(tmp_path, monkeypatch):
    """As many as fit by the bytes of every corner, whatever number the run has."""
    waves = [1 / (1 + np.exp(-(AXIS - at) / 1e-8)) for at in (2e-7, 4e-7, 6e-7, 8e-7)]
    record, drawings, fitting = _record(_pads(waves[0] + waves[2], waves[1] - waves[3])), [], picture.Picture._fitting
    record.nets.update(SIG=1 + waves[0], LOOP=waves[1])

    def kept(self, most_bytes):
        volts, drawing = fitting(self, most_bytes)
        drawings.append(drawing)
        return volts, drawing

    def patterns():
        header, _ = _drawn(tmp_path, record, mesh_mm=0.4)
        return max(header["bases"][name]["coefficients"]["shape"][0] for name in ("current", "voltage"))

    monkeypatch.setattr(picture.Picture, "_fitting", kept)
    monkeypatch.setattr(picture, "_FEWEST_PATTERNS", 2)
    present = patterns()
    assert present > 3
    for count in (present - 1, 2):
        monkeypatch.setattr(picture, "_MOST_TRACK_SHARE", (drawings[0].least_bytes(count) + 1) / engine.MOST_BYTES)
        assert patterns() == count
        assert drawings[-1].least_bytes() <= drawings[0].least_bytes(count)
    monkeypatch.setattr(picture, "_MOST_TRACK_SHARE", (drawings[0].least_bytes(2) - 1) / engine.MOST_BYTES)
    with pytest.raises(ValueError, match="more copper than one field picture can hold"):
        patterns()


def test_small_drops_on_a_high_voltage_are_stored_in_full(tmp_path):
    """16 bits of 5 kV are 0.15 V. The drop of SIG is a few millivolts."""
    record = _record(_pads(STEP))
    record.nets["SIG"] = 5e3 * np.ones(len(AXIS))
    header, values = _drawn(tmp_path, record, mesh_mm=0.4)
    tracks = _entry(header, "SIG:F.Cu:tracks")
    assert tracks["potential"]["type"] == "f4"
    positions = values(tracks["positions"])
    potentials = values(tracks["potential"]).T @ values(header["bases"]["voltage"]["coefficients"])
    source = np.linalg.norm(positions - [3, 5], axis=1).argmin()
    sink = np.linalg.norm(positions - [27, 5], axis=1).argmin()
    assert 0.001 < potentials[source, -1] - potentials[sink, -1] < 0.1
    assert _entry(header, "GND:F.Cu:tracks")["density"]["type"] == "i2"


def test_fields_keep_some_room_whatever_the_tracks_take(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MOST_BYTES", 40_000)
    text = _board()
    found = calculate({**text.design}, text.write(tmp_path), _record(_pads(STEP)), [], Options(mesh_mm=0.4, heights_mm=(0.5,)), quiet, ROOM)
    assert found.header["magnetic"][0]["pitch_mm"] < 15


@pytest.mark.parametrize("height, text", [(5.0, "5 mm above the top copper."), (0.5, "0.5 mm above the top copper.")])
def test_the_magnetic_place_names_its_own_height(tmp_path, height, text):
    summary = _summary(tmp_path, _record(_pads(STEP)), heights=(-1.0, 7.0, height))
    assert text in next(place["text"] for place in summary["places"] if place["kind"] == "magnetic")


def test_the_axis_keeps_moments_apart_that_single_precision_would_join(tmp_path):
    axis = np.sort(np.concatenate([np.linspace(0, 0.1, 41), 0.05 + np.arange(1, 9) * 1e-12]))
    header, values = _drawn(tmp_path, _record(_pads(1.0 * (axis > 0.05 + 4e-12)), axis=axis), mesh_mm=0.4)
    stored = values(header["axis"]["values"])
    assert header["axis"]["values"]["type"] == "f8" and (np.diff(stored) > 0).all() and set(stored) <= set(axis)


@pytest.mark.parametrize("layers, gaps", [(("F.Cu", "B.Cu"), "1.53"), (("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), "0.2, 1.09 and 0.2")])
def test_the_note_about_an_assumed_stack_names_its_distances(tmp_path, layers, gaps):
    text = BoardText(layers).part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 27, 5)).track("SIG", (3, 5), (27, 5))
    text.plane("GND", (0, 0, 30, 10), layer="B.Cu")
    record = _record({("J1", "1"): STEP, ("R1", "1"): -STEP})
    assert f"The layer stack is assumed: {gaps} mm between the copper layers and 1 oz of copper outside." in _summary(tmp_path, record, text)["limits"]["notes"]


def test_a_run_in_which_nothing_happens(tmp_path):
    """All voltages and currents are zero from start to end."""
    record = _record(_pads(0 * STEP))
    record.nets.update(dict.fromkeys(record.nets, 0 * STEP))
    header, _ = _drawn(tmp_path, record)
    assert header["copper"] and header["places"] == [] and header["magnetic"] is None and header["electric"] is None


def test_the_voltage_error_contains_the_rounding(tmp_path):
    """16 bits of 3 V are 46 uV per half step."""
    record = _record(_pads(100 * STEP))
    record.nets["SIG"] = 3 * np.ones(len(AXIS))
    header, _ = _drawn(tmp_path, record, mesh_mm=0.4)
    assert _entry(header, "SIG:F.Cu:tracks")["potential"]["type"] == "i2"
    assert 4e-5 < header["limits"]["voltage_error_v"] < 3e-4


def test_no_shown_moment_exceeds_the_highest_value(tmp_path):
    """Two currents whose sum is strongest between any even samples."""
    spike = np.exp(-(((AXIS - 5.13e-7) / 1.5e-8) ** 2))
    header, values = _drawn(tmp_path, _record(_pads(STEP + spike)), mesh_mm=0.2)
    course = values(header["bases"]["current"]["coefficients"])
    meshes = [entry for entry in header["copper"] if entry["id"] in {"SIG:F.Cu:tracks", "LOOP:F.Cu:tracks"}]
    assert {entry["id"] for entry in meshes} == {"SIG:F.Cu:tracks", "LOOP:F.Cu:tracks"}
    assert all(entry["form"] == "mesh" for entry in meshes)
    assert all(entry["density"] and entry["highest"] > 0 for entry in meshes)
    assert np.abs(values(_entry(header, "SIG:F.Cu:tracks")["density"])).max() > 0
    for entry in meshes:
        sizes = np.linalg.norm(np.einsum("qvc,qt->vct", values(entry["density"]), course), axis=1)
        assert sizes.max() <= 1.001 * entry["highest"]


def test_current_between_touching_pads_only_is_no_reason_to_refuse(tmp_path):
    """It causes no loss in the copper, so the run has no pattern of current."""
    text = BoardText().part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 3.2, 5)).track("SIG", (3.2, 5), (27, 5))
    summary = _summary(tmp_path, _record({("J1", "1"): STEP, ("R1", "1"): -STEP}), text, mesh_mm=0.4)
    assert summary["nets"]["SIG"]["state"] != "missing"


def test_a_routed_net_with_one_known_voltage_is_not_said_to_lack_copper(tmp_path):
    """The circuit gives SIG one voltage. Its track still has a drop and a density."""
    summary = _summary(tmp_path, _record(_pads(STEP)), mesh_mm=0.4)
    net = summary["nets"]["SIG"]
    assert {"drop", "density"} <= {place["kind"] for place in summary["places"] if place["net"] == "SIG"}
    assert net["state"] == "approximate" and net["drop_range"][1] > 0
    assert net["reason"] == (
        "The simulated circuit has one voltage for all pads of this net. The drop along its copper is therefore "
        "calculated from resistance alone, and parallel parts share its current as if their pads were joined directly.")


def test_a_net_with_open_copper_names_its_pads(tmp_path):
    text = BoardText().part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 27, 5)).track("SIG", (3, 5), (12, 5))
    text.plane("GND", (0, 0, 30, 10))
    net = _summary(tmp_path, _record({("J1", "1"): STEP, ("R1", "1"): -STEP}), text, mesh_mm=0.4)["nets"]["SIG"]
    assert (net["state"], net["reason"]) == ("missing", "the copper of SIG is open between J1.1 and R1.1")


def _strips(count=24):
    """Pours of 0.9 mm: too narrow for a plane at 0.4 mm, and wide enough at 0.2 mm."""
    text = BoardText().part("J1", p1=("SIG", 3, 5), p2=("GND", 1, 5)).part("R1", p1=("SIG", 47, 5), p2=("GND", 49, 5))
    text.track("SIG", (3, 5), (47, 5))
    for number in range(count):
        text.plane("GND", (0.5, 1.5 * number, 49.5, 1.5 * number + 0.9), layer="In1.Cu")
    return text


def _run_on(text, tmp_path):
    design, path = {**text.design, "simulation_spec": {"ground": "GND"}}, text.write(tmp_path)
    record = _record({("J1", "1"): STEP, ("J1", "2"): -STEP, ("R1", "1"): -STEP, ("R1", "2"): STEP})
    stack, _ = stack_of(design, Options(), *layers_of(path))
    return Run.of(design, Board.read(design, path, stack), record, [])


def test_pours_that_become_planes_on_the_finer_mesh_count(tmp_path):
    run = _run_on(_strips(), tmp_path)
    coarse, fine = Copper(run.board, 0.4, 2), Copper(run.board, 0.2, 3)
    assert not coarse.planes and fine.planes
    solution = Solution.of(coarse, "tran", AXIS, run.amperes, run.joined, quiet)
    narrow = _run_on(_strips(0), tmp_path)
    without = Solution.of(Copper(narrow.board, 0.4, 2), "tran", AXIS, narrow.amperes, narrow.joined, quiet)
    cells = 24 * 49 * 0.9 / 0.2**2
    more = memory.needed(run, solution, 0.2, 3, (), 0) - memory.needed(narrow, without, 0.2, 3, (), 0)
    assert more > cells * 3 * 4 * MOST_RATES


def test_too_little_memory_for_new_planes_keeps_the_coarse_result(tmp_path):
    text = _strips()
    record = _record({("J1", "1"): STEP, ("J1", "2"): -STEP, ("R1", "1"): -STEP, ("R1", "2"): STEP})
    design = {**text.design, "simulation_spec": {"ground": "GND"}}
    mesh = calculate(design, text.write(tmp_path), record, [], Options(heights_mm=(1.0,)), quiet, replace(ROOM, memory_bytes=410 * 2**20)).summary["limits"]["mesh"]
    assert (mesh["pitch_mm"], mesh["limited_by"]) == (0.4, "memory")


def _many_layers(count, bounds=(0, 0, 100, 80)):
    """A track over whole planes on all other layers."""
    names = ("F.Cu", *(f"In{number}.Cu" for number in range(1, count - 1)), "B.Cu")
    text = BoardText(names, thickness=0.2 * count).part("J1", p1=("SIG", 3, 5), p2=("GND", 1, 5)).part("R1", p1=("SIG", 97, 5), p2=("GND", 99, 5))
    text.track("SIG", (3, 5), (97, 5))
    for name in names[1:]:
        text.plane("GND", bounds, layer=name)
    return text


@pytest.mark.parametrize("mib, first", [(1400, 1.6), (430, 3.2)])
def test_a_board_of_many_layers_begins_with_a_mesh_that_fits(tmp_path, monkeypatch, mib, first):
    text, pitches, copper = _many_layers(16), [], engine.Copper
    monkeypatch.setattr(engine, "Copper", lambda board, pitch, *given: pitches.append(pitch) or copper(board, pitch, *given))
    record = _record({("J1", "1"): STEP, ("J1", "2"): 0 * STEP, ("R1", "1"): -STEP, ("R1", "2"): 0 * STEP})
    design = {**text.design, "simulation_spec": {"ground": "GND"}}
    end = replace(ROOM, memory_bytes=mib * 2**20, seconds_left=lambda: -1.0)
    mesh = calculate(design, text.write(tmp_path), record, [], Options(heights_mm=(1.0,)), quiet, end).summary["limits"]["mesh"]
    assert pitches == [first] == [mesh["pitch_mm"]]


def test_planes_count_with_their_volts_and_their_search_for_eddies(tmp_path):
    """More patterns than a picture shows add only what every cell of the net holds: volts, and two copies while they are drawn."""
    run, cells = _run_on(_strips(), tmp_path), 24 * 49 * 0.9 / 0.2**2
    assert memory._plane_cells(run, 0.2) == pytest.approx(cells)
    one_more = memory._for_planes(run, 0.2, {"GND": 21}, 0, 0) - memory._for_planes(run, 0.2, {"GND": 20}, 0, 0)
    assert one_more == pytest.approx(cells * 3 * 8)
    eight_more = memory._for_planes(run, 0.2, {"GND": 1}, 16, 0) - memory._for_planes(run, 0.2, {"GND": 1}, 8, 0)
    assert eight_more == pytest.approx(8 * cells * (3 * 4 * MOST_RATES + 8 * 8))


def test_every_layer_counts_for_the_memory(tmp_path):
    runs = [_run_on(_many_layers(count), tmp_path) for count in (4, 8, 16)]
    four, eight, sixteen = (memory.needed_first(run, 0.4, 0) for run in runs)
    cells = 100 * 80 / 0.4**2
    assert eight - four > 4 * 8 * cells and sixteen - eight > 2 * (eight - four)


def test_charges_get_coarser_squares_where_the_memory_is_short(tmp_path, monkeypatch):
    record, usual = _record(_pads(STEP)), _summary(tmp_path, _record(_pads(STEP)), mesh_mm=0.4)["limits"]["notes"]
    pitches, plates = [], picture.Plates
    monkeypatch.setattr(picture, "Plates", lambda grid, *given: pitches.append(grid.pitch) or plates(grid, *given))
    monkeypatch.setattr(memory, "for_pictures", lambda *_: 5e6)
    notes = _summary(tmp_path, record, mesh_mm=0.4)["limits"]["notes"]
    assert 0.1 < pitches[0] <= 1.0
    assert not any("coarser than usual" in note for note in usual)
    assert f"The electric field is calculated on squares of {pitches[0]:.2g} mm, coarser than usual, because of the memory." in notes


def test_a_board_too_large_for_the_electric_field_keeps_everything_else(tmp_path, monkeypatch):
    usual = _summary(tmp_path, _record(_pads(STEP)), mesh_mm=0.4)
    monkeypatch.setattr(memory, "for_pictures", lambda *_: 1e4)
    header, _ = _drawn(tmp_path, _record(_pads(STEP)), mesh_mm=0.4)
    assert header["electric"] is None and header["electric_surface"] is None and header["magnetic"] and header["copper"]
    assert "The electric field is left out: this board is too large for it with the memory here." in header["limits"]["notes"]
    assert [place["kind"] for place in header["places"]] == [place["kind"] for place in usual["places"]]


def test_the_time_of_pictures_is_estimated_on_a_small_grid(tmp_path, monkeypatch):
    """One transform of any size takes 1 s here. On a sample of the board it stands for as many as the sample fits into it."""
    run, sizes, space = _run_on(_strips(0), tmp_path), [], picture.Space
    solution = Solution.of(Copper(run.board, 0.4, 2), "tran", AXIS, run.amperes, run.joined, quiet)
    monkeypatch.setattr(picture, "Space", lambda size, pitch: sizes.append(size) or space(size, pitch))
    monkeypatch.setattr(picture.timeit, "repeat", lambda work, **_: work() is None or [1.0])
    seconds = []
    for most in (1024, 64):
        monkeypatch.setattr(picture, "_MOST_TIMED", most)
        seconds.append(picture.expected_seconds(solution, Options(), 2))
    whole, sample = sizes
    assert sample == tuple(min(count, 64) for count in whole) != whole
    assert seconds[1] == pytest.approx(seconds[0] * np.prod(whole) / np.prod(sample))


def test_the_voltage_error_contains_what_lines_between_samples_miss(tmp_path):
    """A second bend of 0.9 mV against a supply of 1 V is within what may be left out, so it needs no note, but it is not nothing."""
    record = _record(_pads(1e-6 * STEP))
    record.nets["SIG"] = record.nets["SIG"] - 0.05 * (np.arange(len(AXIS)) == 10) - 9e-4 * (np.arange(len(AXIS)) == 25)
    header, values = _drawn(tmp_path, record, mesh_mm=0.4)
    entry = _entry(header, "SIG:F.Cu:tracks")
    vertex = np.linalg.norm(values(entry["positions"]) - (3, 5), axis=1).argmin()
    stored = values(entry["potential"])[:, vertex] @ values(header["bases"]["voltage"]["coefficients"])
    shown = np.interp(AXIS, values(header["axis"]["values"]), stored)
    missed = np.abs(shown - record.nets["SIG"]).max()
    assert 7e-4 < missed <= header["limits"]["voltage_error_v"] * 1.001
    assert not any("changes more often" in note for note in header["limits"]["notes"])


def test_the_matrices_of_the_layers_do_not_depend_on_their_portions(monkeypatch):
    stack = Stackup({"F.Cu": (0.0, 0.035), "In1.Cu": (0.235, 0.0175), "B.Cu": (1.565, 0.035)}, 1.7e-8, 20.0, 0.025, 0.1, permittivity=(4.4, 4.4))
    copper = {"F.Cu": [("A", box(1, 1, 9, 3))], "B.Cu": [("B", box(0, 0, 12, 8))]}
    portions = [electric.Plates(Grid.around((0, 0, 12, 8), 0.2), stack, copper)]
    monkeypatch.setattr(electric, "_ROWS", 10**6)
    portions.append(electric.Plates(Grid.around((0, 0, 12, 8), 0.2), stack, copper))
    for name in ("_soft", "_stiff"):
        np.testing.assert_array_equal(*(getattr(plates, name) for plates in portions))


@pytest.mark.parametrize("ampere", [1.0, 1e-5])
def test_a_run_with_more_bends_than_samples_to_show_says_so(tmp_path, ampere):
    """Up and down 3200 times. A page shows at most 1500 samples of the currents. The smaller ones change no voltage that counts."""
    axis = np.linspace(0, 1e-3, 3201)
    record = _record(_pads(np.where(np.arange(3201) % 2, ampere, -ampere)), axis=axis)
    limits = _summary(tmp_path, record, mesh_mm=0.4)["limits"]
    assert limits["reproduction_error_pct"] > 150
    note = next(note for note in limits["notes"] if note.startswith("This run changes more often than the"))
    assert "currents can differ by up to 200 % of their strength" in note
    calm = _summary(tmp_path, _record(_pads(STEP)), mesh_mm=0.4)["limits"]
    assert calm["reproduction_error_pct"] < 20 and not any("changes more often" in note for note in calm["notes"])


def test_cells_wider_than_asked_for_are_named(tmp_path):
    """A pour of 6 x 6 mm that touches two pads has 3000 cells at most, which makes them 0.11 mm wide."""
    text = BoardText().part("J1", p1=("SIG", 3, 5), p2=("GND", 3, 9)).part("R1", p1=("SIG", 9, 5), p2=("GND", 9, 9)).track("GND", (3, 9), (9, 9))
    text.raw('(gr_line (start 0 0) (end 1 0) (layer "Edge.Cuts"))')
    text.plane("SIG", (3, 2, 9, 8), layer="F.Cu")
    record = _record({("J1", "1"): STEP, ("J1", "2"): -STEP, ("R1", "1"): -STEP, ("R1", "2"): STEP})
    asked = _summary(tmp_path, record, text, mesh_mm=3.0, refine=(Refinement(0.05, net="SIG"),))["limits"]["notes"]
    plain = _summary(tmp_path, record, text, mesh_mm=3.0)["limits"]["notes"]
    assert any(note.startswith("A piece of copper has at most 3000 cells, so some are up to 0.1") for note in asked)
    assert not any("A piece of copper" in note for note in plain)
