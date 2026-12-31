"""From a recorded run to the data set, on the examples whose copper and currents are known."""

import json
import shutil
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fields_boards import MIB, ROOM, quiet
from recorded import record
from scipy.sparse.linalg import LinearOperator, gmres
from shapely.geometry import box

from tracecad.fields import METHOD, Options, calculate, engine, memory, volumes
from tracecad.fields.board import Board
from tracecad.fields.conduction import Conductor, Copper
from tracecad.fields.currents import linked_by, patterns_of
from tracecad.fields.dataset import read
from tracecad.fields.options import stack_of
from tracecad.fields.response import MOST_RATES, Response, respond_at
from tracecad.fields.run import Run
from tracecad.fields.solution import Solution
from tracecad.sim.placement import Placed, place

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")

EXAMPLES = Path(__file__).parents[1] / "examples/interconnect"
LOAD_STEP, STEADY_S = {"bench": "load-step", "corner": "nominal"}, 2.5e-6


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
    found = calculate(*feed, Options(), quiet, ROOM)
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
    assert METHOD == "fields-8"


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
    found = calculate(*feed, Options(heights_mm=(0.5, -0.5)), quiet, ROOM)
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


def _run(feed):
    design, path, recorded, placed = feed
    stack, _ = stack_of(design, Options(), ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"], 1.6)
    return Run.of(design, Board.read(design, path, stack), recorded, placed)


def _solution(feed, pitch, divisions):
    run = _run(feed)
    return Solution.of(Copper(run.board, pitch, divisions), "tran", run.record.x, run.amperes, run.joined, lambda text, share: None)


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
    largest = {kind: max(value for (category, _), value in (*chosen.items(), *finer.items()) if category == kind)
               for kind, _ in chosen.keys() | finer.keys()}
    ranked = {key for key in chosen.keys() | finer.keys()
              if max(chosen.get(key, 0), finer.get(key, 0)) > 0.1 * largest[key[0]]}
    assert ranked <= chosen.keys() & finer.keys()
    differences = [abs(chosen[key] - finer[key]) /
                   (finer[key] if finer[key] > 0.1 * largest[key[0]] else chosen[key]) for key in ranked]
    assert differences and 100 * max(differences) <= mesh["error_pct"]


ONE_HEIGHT, PICTURES_S = Options(heights_mm=(1.0,)), 5.0


@pytest.fixture
def clock(monkeypatch):
    """Seconds that pass only with a mesh, 1 for each, and with the pictures, `PICTURES_S` as expected."""
    solve, draw, clock = Solution.of.__func__, engine.Picture.field_set, SimpleNamespace(now=0.0, meshes=[])
    monkeypatch.setattr(engine, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(engine, "expected_seconds", lambda *_: PICTURES_S - engine._DRAWING)

    def slow(cls, copper, *given):
        clock.now += 1.0
        clock.meshes.append(copper.grid.pitch)
        return solve(cls, copper, *given)

    def slowly_drawn(picture, most_bytes):
        clock.now += PICTURES_S
        return draw(picture, most_bytes)

    monkeypatch.setattr(Solution, "of", classmethod(slow))
    monkeypatch.setattr(engine.Picture, "field_set", slowly_drawn)
    return clock


def _limits(feed, room, progress=quiet, options=ONE_HEIGHT):
    return calculate(*feed, options, progress, room).summary["limits"]


@pytest.mark.parametrize("beyond, pitch, limited", [(-0.1, 0.4, "time"), (0.1, 0.2, "agreement")])
def test_no_mesh_begins_that_would_end_after_the_limit(feed, clock, beyond, pitch, limited):
    """The second mesh has four times the cells."""
    end = 1 + engine._SLOWER_WITH_MORE_RATES * 4 + PICTURES_S + beyond
    limits = _limits(feed, replace(ROOM, seconds_left=lambda: end - clock.now))
    assert (limits["mesh"]["pitch_mm"], limits["mesh"]["limited_by"]) == (pitch, limited)
    assert ("There was no time for a second, finer mesh, so the error of this one is unknown." in limits["notes"]) == (limited == "time")


def test_the_first_mesh_finishes_when_the_time_is_over(feed, clock):
    mesh = _limits(feed, replace(ROOM, seconds_left=lambda: -100.0))["mesh"]
    assert (mesh["pitch_mm"], mesh["limited_by"], mesh["error_pct"]) == (0.4, "time", None)


def test_a_mesh_that_somebody_asked_for_keeps_to_the_limit_too(feed, clock):
    mesh = _limits(feed, replace(ROOM, seconds_left=lambda: 3 - clock.now), options=replace(ONE_HEIGHT, mesh_mm=0.4))["mesh"]
    assert (mesh["pitch_mm"], mesh["limited_by"], mesh["automatic"]) == (0.8, "time", False)


@pytest.mark.parametrize("step", ["Return current under the tracks", "Magnetic field", "Places"])
def test_a_limit_that_is_raised_in_the_middle_leads_to_the_finer_mesh(feed, clock, step):
    """Also when the pictures of the coarse mesh have begun."""
    limit, shares, texts = SimpleNamespace(end=3.0), [], []

    def progress(text, share):
        shares.append(share)
        texts.append(text)
        if text == step:
            limit.end = 1e6

    mesh = _limits(feed, replace(ROOM, seconds_left=lambda: limit.end - clock.now), progress)["mesh"]
    assert (mesh["pitch_mm"], mesh["limited_by"], clock.meshes) == (0.2, "agreement", [0.4, 0.2])
    assert shares == sorted(shares) and shares[-1] == 1.0
    assert max(shares[:-1]) < 1.0 and texts.count("Done") == 1
    if step != "Return current under the tracks":
        again = len(shares) - texts[::-1].index("Places") - 1 - texts.index("Places")
        assert len(set(shares[texts.index("Places"):])) > again / 3  # The bar still moves.


def test_the_note_at_the_limit_says_how_wrong_the_values_may_be(feed, clock, monkeypatch):
    monkeypatch.setattr(engine, "_AGREE", 0.0)
    end = 1 + 1 + engine._SLOWER_WITH_MORE_RATES * 4 + PICTURES_S - 0.1
    limits = _limits(feed, replace(ROOM, seconds_left=lambda: end - clock.now))
    assert (limits["mesh"]["pitch_mm"], limits["mesh"]["limited_by"], limits["mesh"]["error_pct"]) == (0.2, "time", 2.0)
    assert "The time limit ended the refinement before two meshes agreed. Values may be wrong by up to 2.0 %." in limits["notes"]


def test_memory_decides_how_fine_a_mesh_may_be(feed, monkeypatch):
    monkeypatch.setattr(engine, "_AGREE", 0.0)
    found = {mib: _limits(feed, replace(ROOM, memory_bytes=mib * MIB)) for mib in (395, 450, 1400)}
    assert [(limits["mesh"]["pitch_mm"], limits["mesh"]["limited_by"]) for limits in found.values()] == [(0.4, "memory"), (0.2, "memory"), (0.1, "finest")]
    assert "There was not enough memory for a second, finer mesh, so the error of this one is unknown." in found[395]["notes"]
    assert any(note.startswith("The memory ended the refinement before two meshes agreed.") for note in found[450]["notes"])


@pytest.mark.parametrize("analysis", ["tran", "op"])
def test_a_finer_mesh_holds_no_more_than_was_expected(feed, analysis, monkeypatch):
    """Steady currents have no eddies, so there the planes and tracks count alone, without what the grid itself takes."""
    monkeypatch.setattr(memory, "_GRID_BYTES", 0)
    monkeypatch.setattr(memory, "_PAIR_BYTES", 0)
    run = _run(feed)
    coarse, fine = (Solution.of(Copper(run.board, pitch, divisions), analysis, run.record.x, run.amperes, run.joined, quiet)
                    for pitch, divisions in ((0.4, 2), (0.2, 3)))

    def kept(solution):
        eddies = solution.currents.eddies
        vectors = 3 * 4 * MOST_RATES * len(solution.currents.eddy_course) * eddies.unknowns if eddies else 0
        return vectors + memory._held([net.flow.planes for net in solution.currents.nets])

    expected = memory.needed(run, coarse, 0.2, 3, (), 0) - memory.needed(run, coarse, 0.4, 2, (), 0)
    assert kept(fine) - kept(coarse) < expected


def test_what_a_solution_has_kept_counts_as_held(feed):
    solution = _solution(feed, 0.4, 2)
    before = memory._held(solution)
    assert memory._held(solution) - before == 0 and before > memory._held(solution.currents.eddies) > 0
    faces = solution.faces.nbytes
    assert memory._held(solution) >= before + faces


@pytest.mark.parametrize("one, other, difference", [(1.0, 0.01, 0.99), (0.01, 1.0, 0.99), (1.0, 0.8, 0.25), (0.01, 0.02, 0.0)])
def test_a_value_counts_if_it_matters_on_either_mesh(one, other, difference):
    steady = {("density", "B"): 1.0}
    assert engine._compared({("density", "A"): one, **steady}, {("density", "A"): other, **steady}) == (pytest.approx(difference), [])


def test_a_tiny_mesh_that_somebody_asked_for_ends_with_a_coarse_result_and_a_reason(feed):
    limits = _limits(feed, replace(ROOM, memory_bytes=700 * MIB), options=replace(ONE_HEIGHT, mesh_mm=0.02))
    assert (limits["mesh"]["pitch_mm"], limits["mesh"]["limited_by"], limits["mesh"]["error_pct"]) == (0.4, "memory", None)


@pytest.mark.parametrize("refine", [((None, None, 0.02),), (("V5", None, 0.03),), ((None, box(24, 4, 28, 8), 0.02),)])
def test_small_cells_that_somebody_asked_for_are_counted_before_they_exist(feed, refine):
    run, triangles = _run(feed), {}
    plain, asked = ({(net.name, layer): mesh for net in run.board.nets.values() for layer, mesh, _ in Conductor(copper, net).meshes}
                    for copper in (Copper(run.board, 0.4, 2), Copper(run.board, 0.4, 2, refine)))
    for (net, layer), mesh in plain.items():
        expected = memory._more_triangles(net, mesh, 1.0, refine) * len(mesh.triangles)
        assert len(asked[net, layer].triangles) <= expected
        if len(mesh.triangles):
            triangles[net, layer] = len(asked[net, layer].triangles) / len(mesh.triangles)
    assert max(triangles.values()) > 2


def test_a_long_record_leaves_less_memory_for_the_mesh(feed):
    """The copper is the same, but the record has four million numbers more."""
    run, solution = _run(feed), _solution(feed, 0.4, 2)
    longer = replace(run, record=replace(run.record, nets={"V5": np.zeros(4_000_000)}))
    assert memory.needed(longer, solution, 0.2, 3, (), 0) > memory.needed(run, solution, 0.2, 3, (), 0) + 32e6


def test_one_side_of_the_board_after_the_other_gives_the_same_field(feed, monkeypatch):
    levels, at_once = volumes.levels, []

    def counted(bounds, step, depths, *sources):
        at_once.append(len(depths))
        return levels(bounds, step, depths, *sources)

    monkeypatch.setattr(volumes, "levels", counted)
    solution = _solution(feed, 0.4, 2)
    given, held = (solution, solution.copper.board.bounds, 1.6, (0.5, -0.5), 1e6), []
    count_bytes = volumes.level_bytes
    monkeypatch.setattr(volumes, "level_bytes", lambda *given: held.append(count_bytes(*given)[0]) or count_bytes(*given))
    (both,), peak, is_coarse = volumes.magnetic_levels(*given, spare_bytes=1e12)
    (single,), same_peak, is_still_coarse = volumes.magnetic_levels(*given, spare_bytes=0.75 * max(held))
    assert at_once == [2, 1, 1] and not is_coarse and not is_still_coarse
    assert peak == same_peak and both["highest"] == single["highest"] and both["heights_mm"] == single["heights_mm"] == [0.5, -0.5]
    np.testing.assert_array_equal(both["values"], single["values"])


def test_a_known_response_changes_no_answer(feed):
    """It only gives the search a start."""
    currents = _solution(feed, 0.4, 2).currents
    linked = linked_by(currents, currents.eddies, np.eye(currents.resistive))
    nothing = Response(np.zeros((currents.eddies.unknowns, 0)), np.zeros(0), np.zeros((0, currents.resistive)), 0.0, ())
    hertz, one = np.array([1e6]), np.eye(currents.resistive)[:, :1] + 0j
    with_start, without = (currents.eddies.currents((found.shapes @ found.at_frequencies(hertz, one)[:, 0]).real)
                           for found in (respond_at(currents.eddies, linked, (6e6, 6e5), known) for known in (currents.response, nothing)))
    assert np.linalg.norm(with_start - without) < 0.02 * np.linalg.norm(without)


def test_points_lie_further_apart_where_one_side_does_not_fit(feed):
    solution = _solution(feed, 0.4, 2)
    given = solution, solution.copper.board.bounds, 1.6, (0.5, -0.5), 1e6
    (usual,), peak, _ = volumes.magnetic_levels(*given, spare_bytes=1e12)
    (coarse,), other_peak, is_coarse = volumes.magnetic_levels(*given, spare_bytes=0)
    assert is_coarse and coarse["values"].shape == usual["values"].shape
    assert other_peak[1].value == pytest.approx(peak[1].value, rel=0.1)


def test_fewer_patterns_need_no_new_return_paths(feed):
    solution = _solution(feed, 0.4, 2)
    fewer = solution.with_patterns(2)
    assert len(fewer.reduced.course) == 2 < len(solution.reduced.course)
    assert fewer.returns is solution.returns


def test_the_number_of_threads_changes_no_number(feed, tmp_path):
    files = []
    for threads in (1, 2, 5, 8):
        calculate(*feed, Options(), quiet, replace(ROOM, threads=threads)).write(tmp_path / "data.trcf")
        files.append((tmp_path / "data.trcf").read_bytes())
    assert all(file == files[0] for file in files)


def test_nets_say_what_is_wrong_with_them(feed):
    design, path, recorded, placed = feed
    doubtful = replace(recorded, missing={"V5": "its source has no model"}, pads={pin: current for pin, current in recorded.pads.items() if pin[1] == "2"},
                       approximate={"GND": "An ideal part returns its current here."})
    summary = calculate(design, path, doubtful, placed, Options(mesh_mm=0.4, heights_mm=(1.0,)), quiet, ROOM).summary
    assert summary["nets"]["V5"]["state"] == "missing" and "no model" in summary["nets"]["V5"]["reason"]
    assert summary["nets"]["GND"]["state"] == "approximate"
    assert summary["nets"]["GND"]["reason"].startswith("An ideal part returns its current here. ")


def test_a_board_without_planes(tmp_path):
    found = calculate(*_example("routed-return", {"bench": "step", "corner": "nominal"}), Options(), quiet, ROOM)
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
    header, values = _read(calculate(design, path, small, placed, Options(), quiet, ROOM), tmp_path)
    plane = _entry(header, "GND", "In1.Cu", "raster")
    course = values(header["bases"]["current"]["coefficients"])
    assert course.shape[1:] == (3, 2)
    through = np.einsum("qij,qt->it", values(plane["density"])[..., 0], course[..., 0] + 1j * course[..., 1]) * plane["pitch_mm"] * 0.0175
    np.testing.assert_allclose(through[int(37 / plane["pitch_mm"])], -ones, atol=0.02)


def test_steady_runs_have_no_eddies(feed, tmp_path):
    design, path, recorded, placed = feed
    first = replace(recorded, analysis="op", x=recorded.x[:1], nets={net: volts[:1] for net, volts in recorded.nets.items()},
                    pads={pin: current[:1] for pin, current in recorded.pads.items()}, pad_volts={pin: volts[:1] for pin, volts in recorded.pad_volts.items()})
    header, values = _read(calculate(design, path, first, placed, Options(), quiet, ROOM), tmp_path)
    assert values(header["bases"]["current"]["coefficients"]).shape[1] == 1
    assert not any(place["kind"] == "detour" for place in header["places"])


def test_options_refine_where_asked(feed):
    options = Options.from_json({"mesh_mm": 0.4, "refine": [{"net": "V5", "mesh_mm": 0.05}], "heights_mm": [1.0]})
    coarse = calculate(*feed, Options(mesh_mm=0.4, heights_mm=(1.0,)), quiet, ROOM).summary["limits"]["mesh"]
    fine = calculate(*feed, options, quiet, ROOM).summary["limits"]["mesh"]
    assert fine["triangles"] > 1.5 * coarse["triangles"] and fine["limited_by"] == "request"


@pytest.mark.parametrize("options, message", [
    ({"detail": "superb"}, "detail"), ({"mesh_mm": 0}, "mesh_mm"), ({"mesh": 1}, "unknown option mesh"), ({"heights_mm": []}, "heights_mm"),
    ({"refine": [{"net": "V5"}]}, "refine"), ({"stack": {"layers": {}}}, "stack"), ({"heights_mm": [0.01]}, "heights_mm"), ({"detail": ["fine"]}, "detail"),
    ({"mesh_mm": 10**400}, "mesh_mm"), ({"mesh_mm": float("nan")}, "mesh_mm"), ({"max_seconds": 9.9}, "at least 10"), ({"max_seconds": float("inf")}, "at least 10"),
    ({"max_seconds": float("nan")}, "at least 10"), ({"max_seconds": 10**400}, "at least 10"), ({"max_seconds": True}, "at least 10"), ({"heights_mm": [1.0] * 9}, "at most 8"),
    ({"refine": [{"net": "V5", "mesh_mm": 0.1, "cell": 1}]}, "refine"), ({"refine": [{"net": "", "mesh_mm": 0.1}]}, "refine"),
    ({"refine": [{"box_mm": [3, 0, 1, 2], "mesh_mm": 0.1}]}, "box_mm"), ({"placement": "J1"}, "placement"), ({"placement": {"load:1": [["J1"], "1"]}}, "placement"),
    ({"stack": 5}, "^stack: "), ({"stack": {"layers": [1]}}, "^stack: "), ({"stack": {"assumed": True}}, "^stack: leave out assumed"),
    ({"placement": {"\ud800": ["J2", "1"]}}, "placement"), ({"refine": [{"net": "\ud800", "mesh_mm": 0.1}]}, "refine: net")])
def test_unusable_options_are_named(options, message):
    with pytest.raises(ValueError, match=message):
        Options.from_json(options)


@pytest.mark.parametrize("seconds", [10, 1200.5, 1e300])
def test_a_calculation_may_have_any_time(seconds):
    assert Options.from_json({"max_seconds": seconds}).max_seconds == seconds


def test_a_place_of_one_contact_with_two_pads(feed):
    """Both pads of a contact share its current by the resistance of the copper, whatever shares the record has."""
    design, path, recorded, placed = feed
    joined = (Placed("load:device", "load", "V5", (("J2", "1"), ("C1", "1")), (("J2", "2"),), "bench", ()), *placed[:1])
    halves = {**recorded.pads, ("J2", "1"): recorded.pads["J2", "1"] / 2, ("C1", "1"): recorded.pads["C1", "1"] + recorded.pads["J2", "1"] / 2}
    run = Run.of(design, Board.read(design, path, stack_of(design, Options(), [], 1.6)[0]), replace(recorded, pads=halves), joined)
    solution = Solution.of(Copper(run.board, 0.4, 2), "tran", recorded.x, run.amperes, run.joined, lambda text, share: None)
    volts = next(net for net in solution.currents.nets if net.net == "V5").flow.pad_volts
    np.testing.assert_allclose(volts["J2", "1"], volts["C1", "1"], atol=1e-12)
