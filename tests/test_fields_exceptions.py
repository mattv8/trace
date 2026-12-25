"""Runs and boards on which a part of the calculation has nothing to work on, or no time."""

from types import SimpleNamespace

import numpy as np
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText

from tracecad.fields import Options, calculate, engine, multigrid, picture
from tracecad.fields.conduction import Copper
from tracecad.fields.dataset import read
from tracecad.fields.solution import Solution, highest_hz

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
    return calculate(design, text.write(tmp_path), record, [], Options(heights_mm=heights, **options), lambda text, share: None).summary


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
    found = calculate(design, text.write(tmp_path), _record(pads), [], Options(heights_mm=(0.5,)), lambda text, share: None)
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
    calculate(design, text.write(tmp_path), record, [], Options(heights_mm=(0.5,), **options), lambda text, share: None).write(tmp_path / "data.trcf")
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
    header, _ = _drawn(tmp_path, record, mesh_mm=0.4)
    assert _entry(header, "SIG:F.Cu:tracks")["potential"]["type"] == "f4"
    assert _entry(header, "GND:F.Cu:tracks")["density"]["type"] == "i2"


def test_fields_keep_some_room_whatever_the_tracks_take(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "MOST_BYTES", 40_000)
    text = _board()
    found = calculate({**text.design}, text.write(tmp_path), _record(_pads(STEP)), [], Options(mesh_mm=0.4, heights_mm=(0.5,)), lambda text, share: None)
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


@pytest.mark.parametrize("cells, lack", [(1, "not enough memory"), (1e9, "no time")])
def test_the_note_about_a_missing_second_mesh_names_the_reason(tmp_path, monkeypatch, cells, lack):
    monkeypatch.setattr(engine, "_MOST_CELLS", cells)
    monkeypatch.setattr(engine, "_GROWTH", 1e9)
    notes = _summary(tmp_path, _record(_pads(STEP)))["limits"]["notes"]
    assert f"There was {lack} for a second, finer mesh, so the error of this one is unknown." in notes


@pytest.mark.parametrize("layers, gaps", [(("F.Cu", "B.Cu"), "1.53"), (("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"), "0.2, 1.09 and 0.2")])
def test_the_note_about_an_assumed_stack_names_its_distances(tmp_path, layers, gaps):
    text = BoardText(layers).part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 27, 5)).track("SIG", (3, 5), (27, 5))
    text.plane("GND", (0, 0, 30, 10), layer="B.Cu")
    record = _record({("J1", "1"): STEP, ("R1", "1"): -STEP})
    assert f"The layer stack is assumed: {gaps} mm between the copper layers and 1 oz of copper outside." in _summary(tmp_path, record, text)["limits"]["notes"]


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
    for entry in header["copper"]:
        if entry["form"] == "mesh" and entry["density"] and entry["highest"]:
            sizes = np.linalg.norm(np.einsum("qvc,qt->vct", values(entry["density"]), course), axis=1)
            assert sizes.max() <= 1.001 * entry["highest"]


def test_current_between_touching_pads_only_is_no_reason_to_refuse(tmp_path):
    """It causes no loss in the copper, so the run has no pattern of current."""
    text = BoardText().part("J1", p1=("SIG", 3, 5)).part("R1", p1=("SIG", 3.2, 5)).track("SIG", (3.2, 5), (27, 5))
    summary = _summary(tmp_path, _record({("J1", "1"): STEP, ("R1", "1"): -STEP}), text, mesh_mm=0.4)
    assert summary["nets"]["SIG"]["state"] != "missing"
