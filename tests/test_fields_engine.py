"""From a recorded run to the data set, on the examples whose copper and currents are known."""

import json
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.sparse.linalg import LinearOperator, gmres

from tracecad.fields import METHOD, Options, calculate, engine, kernels
from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper
from tracecad.fields.currents import linked_by, patterns_of
from tracecad.fields.dataset import read
from tracecad.fields.options import stack_of
from tracecad.fields.run import Run
from tracecad.fields.solution import Solution
from tracecad.sim.placement import Placed, place
from tracecad.sim.record import record

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")

EXAMPLES = Path(__file__).parents[1] / "examples/interconnect"
LOAD_STEP, PEAK_S, STEADY_S = {"bench": "load-step", "corner": "nominal"}, 550e-9, 2.5e-6


def _example(name, settings):
    design = json.loads((EXAMPLES / name / "design.json").read_text())
    recorded = record(design, settings)
    placed = place(design, settings, {})
    return design, EXAMPLES / name / "board.kicad_pcb", recorded.moved(placed), placed


@pytest.fixture(scope="module")
def feed():
    return _example("plane-feed", LOAD_STEP)


def _read(found, folder):
    found.write(folder / "data.trcf", result="r", revision="v")
    return read((folder / "data.trcf").read_bytes())


@pytest.fixture(scope="module")
def picture(feed, tmp_path_factory):
    found = calculate(*feed, Options(), lambda text, share: None)
    folder = tmp_path_factory.mktemp("fields")
    return found, *_read(found, folder), (folder / "data.trcf").stat().st_size


def _course(header, values, basis):
    return values(header["axis"]["values"]), values(header["bases"][basis]["coefficients"])


def _entry(header, net, layer, form):
    return next(entry for entry in header["copper"] if (entry["net"], entry["layer"], entry["form"]) == (net, layer, form))


def _lengths(vectors, course):
    """Largest length over the run of vectors [pattern, place, component]."""
    return np.linalg.norm(np.einsum("qpc,qt->ptc", vectors, course), axis=-1).max(axis=-1)


def test_the_header_keeps_its_promises(picture, feed):
    found, header, _, size = picture
    assert (header["version"], header["result"], header["revision"]) == (1, "r", "v")
    assert size <= 8 * 2**20
    assert header["stack"]["assumed"] is False and header["stack"]["layers"]["In1.Cu"] == [0.235, 0.0175]
    assert header["nets"]["V5"]["state"] == "ok" and header["nets"]["V5"]["reference"] == ["J1", "1"]
    assert {entry["kind"] for entry in found.summary["places"]} == {"drop", "density", "detour", "gap", "loss", "impedance", "magnetic"}
    assert all(place["text"].startswith(place["title"]) and "detail" in place for place in header["places"])
    assert [layer["name"] for layer in header["layers"]] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert METHOD


def test_places_come_in_the_order_of_the_approved_picture(picture):
    kinds = [place["kind"] for place in picture[1]["places"]]
    assert kinds[:7] == ["drop", "detour", "impedance", "gap", "density", "magnetic", "loss"]
    assert kinds[7:10] == ["drop", "gap", "density"]


def test_the_impedance_place_says_why(picture):
    place = next(place for place in picture[1]["places"] if place["kind"] == "impedance")
    assert place["detail"] == "54.8 Ω on the front. The ground plane is 1.3 mm away here, not 0.2 mm."
    assert place["text"].endswith(f": 118 Ω. {place['detail']}")


def test_pads_show_the_voltage_of_the_circuit(picture, feed):
    _, header, values, _ = picture
    recorded = feed[2]
    entry = _entry(header, "V5", "F.Cu", "mesh")
    points, potential = values(entry["positions"]), values(entry["potential"])
    axis, course = _course(header, values, "voltage")
    volts = potential.T @ course
    for pin, at in ((("J1", "1"), (5, 10)), (("J2", "1"), (44, 10)), (("C1", "1"), (26, 5.525))):
        shown = volts[np.linalg.norm(points - at, axis=1).argmin()]
        np.testing.assert_allclose(shown, np.interp(axis, recorded.x, recorded.volts(pin, "V5")), atol=3e-4)


def test_the_steady_drop_is_that_of_the_simulation(picture):
    """Read from the file, 75.3 mV in the circuit. Copper alone gives 70 mV, as the extractor counts tracks to the middle of pads."""
    _, header, values, _ = picture
    entry = _entry(header, "V5", "F.Cu", "mesh")
    axis, course = _course(header, values, "voltage")
    points, volts = values(entry["positions"]), values(entry["potential"]).T @ course[:, [np.abs(axis - STEADY_S).argmin()]]
    from_, to = (volts[np.linalg.norm(points - at, axis=1).argmin(), 0] for at in ((5, 10), (44, 10)))
    assert from_ - to == pytest.approx(75.3e-3, rel=0.01)
    assert header["nets"]["V5"]["drop_range"] == pytest.approx((-0.121, 0.203), rel=0.01)


def test_the_plane_returns_what_the_track_carries(picture, feed):
    """Through any cut across the board, at every stored moment."""
    _, header, values, _ = picture
    recorded = feed[2]
    plane = _entry(header, "GND", "In1.Cu", "raster")
    axis, course = _course(header, values, "current")
    density = values(plane["density"])[..., 0]
    amperes = np.einsum("qij,qt->it", density, course) * plane["pitch_mm"] * 0.0175
    into = {pin: np.interp(axis, recorded.x, current) for pin, current in recorded.pads.items()}
    most = max(np.abs(current).max() for current in into.values())
    for x, beyond in ((37.0, [("J2", "1")]), (16.0, [("J2", "1"), ("C1", "1")]), (9.0, [("J2", "1"), ("C1", "1")])):
        column = int((x - plane["origin_mm"][0]) / plane["pitch_mm"])
        expected = sum(into[pin] for pin in beyond)
        assert np.abs(amperes[column] - expected).max() < 0.02 * most


def test_legend_and_places_show_the_same_highest_values(picture):
    _, header, _, _ = picture
    first = {}
    for entry in header["places"]:
        first.setdefault(entry["kind"], entry)
    assert max(entry["highest"] or 0 for entry in header["copper"]) == first["density"]["value"]
    assert header["magnetic"][0]["highest"][0] == first["magnetic"]["value"]
    assert header["nets"]["V5"]["drop_range"][1] == pytest.approx(first["drop"]["value"])


def test_the_magnetic_field_above_the_track_is_that_of_the_strip_and_its_mirror(picture):
    """About 360 uT in closed form: 1.1 A in 0.3 mm, and a return that fades into a 17.5 um plane."""
    place = next(place for place in picture[1]["places"] if place["kind"] == "magnetic")
    assert place["value"] == pytest.approx(360e-6, rel=0.03)
    assert place["at_mm"][1] == pytest.approx(10, abs=0.1) and 31 < place["at_mm"][0] < 42


def test_flat_parts_make_no_hot_spots(picture):
    _, header, values, _ = picture
    level = header["magnetic"][0]
    course = _course(header, values, "current")[1]
    above = values(level["values"])[:, 0]
    sizes = _lengths(above.reshape(len(above), -1, 3), course)
    assert sizes.max() < 1.2 * level["highest"][0]


@pytest.mark.parametrize("most_bytes", [2**20, 2 * 2**20])
def test_small_files_keep_every_peak(feed, picture, tmp_path, monkeypatch, most_bytes):
    monkeypatch.setattr(engine, "MOST_BYTES", most_bytes)
    found = calculate(*feed, Options(heights_mm=(0.5, -0.5)), lambda text, share: None)
    header, values = _read(found, tmp_path)
    assert (tmp_path / "data.trcf").stat().st_size <= most_bytes
    assert header["magnetic"][0]["highest"] == pytest.approx(picture[1]["magnetic"][0]["highest"], rel=0.03)
    for level, basis, track in ((header["magnetic"][0], "current", 0.5 * header["magnetic"][0]["highest"][0]),
                                (header["electric_surface"], "voltage", 9.0)):
        course = _course(header, values, basis)[1]
        field = values(level["values"])[:, 0]
        sizes = _lengths(field.reshape(len(field), -1, 3), course).reshape(level["size"])
        pitch, origin = level["pitch_mm"], level["origin_mm"]
        rows = slice(int((9.2 - origin[1]) / pitch), int((10.8 - origin[1]) / pitch) + 1)
        for x in np.arange(32, 42, 1.0):
            assert sizes[int((x - origin[0]) / pitch), rows].max() > track


def test_the_electric_field_beside_a_track(picture):
    """The approved picture has 18.6 V/mm one square of 0.1 mm beside the V5 track, and nothing on it."""
    _, header, values, _ = picture
    surface = header["electric_surface"]
    field = values(surface["values"])[:, 0]
    sizes = _lengths(field.reshape(len(field), -1, 3), _course(header, values, "voltage")[1]).reshape(surface["size"])
    row = sizes[int(37 / surface["pitch_mm"])]
    middle = int(10 / surface["pitch_mm"])
    assert row[middle] == 0
    assert row[middle - 4:middle + 4].max() == pytest.approx(18.6, rel=0.15)


def _solution(feed, pitch, divisions):
    design, path, recorded, placed = feed
    stack, _ = stack_of(design, Options(), ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"], 1.6)
    board = Board.read(design, path, stack)
    run = Run.of(design, board, recorded, placed)
    return Solution.of(Copper(board, pitch, divisions), "tran", recorded.x, run.amperes, run.joined, lambda text, share: None)


@pytest.mark.parametrize("hertz", [2.2e4, 7e5, 1.3e7])
def test_the_reduced_answer_equals_direct_solutions(feed, hertz):
    """At frequencies that played no part, with a solver for complex systems."""
    solution = _solution(feed, 0.4, 2)
    currents, eddies = solution.currents, solution.currents.eddies
    turn, _ = patterns_of(currents.coefficients, 1e-3, 16)
    linked = linked_by(currents, eddies, turn)
    rate = 2 * np.pi * hertz

    def apply(x):
        real, imaginary = x[:eddies.unknowns], x[eddies.unknowns:]
        return np.concatenate([eddies.resistive(real) - rate * eddies.inductive(imaginary), eddies.resistive(imaginary) + rate * eddies.inductive(real)])

    size = 2 * eddies.unknowns
    near = eddies._preconditioner(rate)
    both = LinearOperator((size, size), lambda x: np.concatenate([near(x[:eddies.unknowns]), near(x[eddies.unknowns:])]), dtype=float)
    one = np.eye(turn.shape[1])[:, :1]
    target = np.concatenate([np.zeros(eddies.unknowns), -rate * linked[:, 0]])
    direct, failed = gmres(LinearOperator((size, size), apply, dtype=float), target, rtol=1e-3, M=both, restart=60, maxiter=10)
    assert not failed
    reduced = currents.response.shapes @ currents.response.at_frequencies(np.array([hertz]), one + 0j)[:, 0]
    exact = eddies.currents(direct[:eddies.unknowns]) + 1j * eddies.currents(direct[eddies.unknowns:])
    got = eddies.currents(reduced.real) + 1j * eddies.currents(reduced.imag)
    assert np.linalg.norm(got - exact) < 0.02 * np.linalg.norm(exact)


def test_a_finer_mesh_changes_no_ranked_value_by_more_than_the_stated_error(feed, picture):
    mesh = picture[1]["limits"]["mesh"]
    finer = engine._values(_solution(feed, mesh["pitch_mm"] / 2, 2 * mesh["cells_across_track"]))
    chosen = engine._values(_solution(feed, mesh["pitch_mm"], mesh["cells_across_track"]))
    difference, unsure = engine._compared(chosen, finer)
    assert 100 * difference <= mesh["error_pct"] and not unsure


def test_no_mesh_begins_that_would_end_after_the_limit(feed, monkeypatch):
    """The first mesh takes 1 s here, so the second is expected to end at 3.8 s. Meshes have 60 % of the time."""
    solve, clock = Solution.of.__func__, [0.0]
    monkeypatch.setattr(engine, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def slow(cls, *given):
        clock[0] += 1.0
        return solve(cls, *given)

    monkeypatch.setattr(Solution, "of", classmethod(slow))
    ends = {}
    for seconds in (6.0, 7.0):
        clock[0] = 0.0
        limits = calculate(*feed[:4], Options(heights_mm=(1.0,), max_seconds=seconds), lambda text, share: None).summary["limits"]
        ends[seconds] = limits["mesh"]["pitch_mm"], limits["mesh"]["limited_by"]
    assert ends == {6.0: (0.4, "time"), 7.0: (0.2, "agreement")}


def test_the_number_of_threads_changes_no_number(feed, tmp_path, monkeypatch):
    files = []
    for threads in (1, 2, 5):
        monkeypatch.setattr(kernels, "THREADS", threads)
        calculate(*feed, Options(), lambda text, share: None).write(tmp_path / "data.trcf")
        files.append((tmp_path / "data.trcf").read_bytes())
    assert files[0] == files[1] == files[2]


def test_nets_say_what_is_wrong_with_them(feed):
    design, path, recorded, placed = feed
    doubtful = replace(recorded, missing={"V5": "its source has no model"}, pads={pin: current for pin, current in recorded.pads.items() if pin[1] == "2"},
                       approximate={"GND": "An ideal part returns its current here."})
    summary = calculate(design, path, doubtful, placed, Options(mesh_mm=0.4, heights_mm=(1.0,)), lambda text, share: None).summary
    assert summary["nets"]["V5"]["state"] == "missing" and "no model" in summary["nets"]["V5"]["reason"]
    assert summary["nets"]["GND"]["state"] == "approximate"
    assert summary["nets"]["GND"]["reason"].startswith("An ideal part returns its current here. ")


def test_a_board_without_planes(tmp_path):
    found = calculate(*_example("routed-return", {"bench": "step", "corner": "nominal"}), Options(), lambda text, share: None)
    header, _ = _read(found, tmp_path)
    assert {entry["form"] for entry in header["copper"]} == {"mesh"}
    first = {place["kind"]: place["value"] for place in reversed(header["places"])}
    assert first["density"] == max(entry["highest"] or 0 for entry in header["copper"])


def test_small_signals_keep_their_phase(feed, tmp_path):
    design, path, _recorded, placed = feed
    hertz = np.array([1e4, 1e6, 1e7])
    ones = np.exp(1j * np.array([0.0, 0.5, 1.0]))
    pads = {("J1", "1"): ones, ("J1", "2"): -ones, ("J2", "1"): -ones, ("J2", "2"): ones, ("C1", "1"): 0 * ones, ("C1", "2"): 0 * ones}
    small = SimpleNamespace(analysis="ac", axis="Hz", x=hertz, nets={"V5": 1 + 0 * ones, "GND": 0 * ones}, pads=pads,
                            pad_volts={}, missing={}, approximate={})
    header, values = _read(calculate(design, path, small, placed, Options(), lambda text, share: None), tmp_path)
    plane = _entry(header, "GND", "In1.Cu", "raster")
    course = values(header["bases"]["current"]["coefficients"])
    assert course.shape[1:] == (3, 2)
    through = np.einsum("qij,qt->it", values(plane["density"])[..., 0], course[..., 0] + 1j * course[..., 1]) * plane["pitch_mm"] * 0.0175
    np.testing.assert_allclose(through[int(37 / plane["pitch_mm"])], -ones, atol=0.02)


def test_steady_runs_have_no_eddies(feed, tmp_path):
    design, path, recorded, placed = feed
    first = replace(recorded, analysis="op", x=recorded.x[:1], nets={net: volts[:1] for net, volts in recorded.nets.items()},
                    pads={pin: current[:1] for pin, current in recorded.pads.items()}, pad_volts={pin: volts[:1] for pin, volts in recorded.pad_volts.items()})
    header, values = _read(calculate(design, path, first, placed, Options(), lambda text, share: None), tmp_path)
    assert values(header["bases"]["current"]["coefficients"]).shape[1] == 1
    assert not any(place["kind"] == "detour" for place in header["places"])


def test_options_refine_where_asked(feed):
    options = Options.from_json({"mesh_mm": 0.4, "refine": [{"net": "V5", "mesh_mm": 0.05}], "heights_mm": [1.0]})
    coarse = calculate(*feed, Options(mesh_mm=0.4, heights_mm=(1.0,)), lambda text, share: None).summary["limits"]["mesh"]
    fine = calculate(*feed, options, lambda text, share: None).summary["limits"]["mesh"]
    assert fine["triangles"] > 1.5 * coarse["triangles"] and fine["limited_by"] == "request"


@pytest.mark.parametrize("options, message", [
    ({"detail": "superb"}, "detail"), ({"mesh_mm": 0}, "mesh_mm"), ({"mesh": 1}, "unknown option mesh"), ({"heights_mm": []}, "heights_mm"),
    ({"refine": [{"net": "V5"}]}, "refine"), ({"stack": {"layers": {}}}, "stack"), ({"heights_mm": [0.01]}, "heights_mm"), ({"detail": ["fine"]}, "detail"),
    ({"mesh_mm": 10**400}, "mesh_mm"), ({"mesh_mm": float("nan")}, "mesh_mm"), ({"max_seconds": 601}, "max_seconds"), ({"heights_mm": [1.0] * 9}, "at most 8"),
    ({"refine": [{"net": "V5", "mesh_mm": 0.1, "cell": 1}]}, "refine"), ({"refine": [{"net": "", "mesh_mm": 0.1}]}, "refine"),
    ({"refine": [{"box_mm": [3, 0, 1, 2], "mesh_mm": 0.1}]}, "box_mm"), ({"placement": "J1"}, "placement"), ({"placement": {"load:1": [["J1"], "1"]}}, "placement"),
    ({"stack": 5}, "^stack: "), ({"stack": {"layers": [1]}}, "^stack: "), ({"stack": {"assumed": True}}, "^stack: leave out assumed"),
    ({"placement": {"\ud800": ["J2", "1"]}}, "placement"), ({"refine": [{"net": "\ud800", "mesh_mm": 0.1}]}, "refine: net")])
def test_unusable_options_are_named(options, message):
    with pytest.raises(ValueError, match=message):
        Options.from_json(options)


def test_a_place_of_one_contact_with_two_pads(feed):
    """Both pads of a contact share its current by the resistance of the copper, whatever shares the record has."""
    design, path, recorded, placed = feed
    joined = (Placed("load:device", "load", "V5", (("J2", "1"), ("C1", "1")), (("J2", "2"),), "bench", ()), *placed[:1])
    halves = {**recorded.pads, ("J2", "1"): recorded.pads["J2", "1"] / 2, ("C1", "1"): recorded.pads["C1", "1"] + recorded.pads["J2", "1"] / 2}
    run = Run.of(design, Board.read(design, path, stack_of(design, Options(), [], 1.6)[0]), replace(recorded, pads=halves), joined)
    solution = Solution.of(Copper(run.board, 0.4, 2), "tran", recorded.x, run.amperes, run.joined, lambda text, share: None)
    volts = next(net for net in solution.currents.nets if net.net == "V5").flow.pad_volts
    np.testing.assert_allclose(volts["J2", "1"], volts["C1", "1"], atol=1e-12)
