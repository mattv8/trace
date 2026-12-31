"""Return currents in planes against PyPEEC solutions that tests/data/fields holds."""

import builtins
from types import SimpleNamespace

import fields_boards
import fields_reference as reference
import numpy as np
import pytest
from parasitics_boards import FOUR_LAYERS, BoardText

from tracecad.fields import solution as solution_module
from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper
from tracecad.fields.currents import currents_of
from tracecad.fields.solution import Solution, cell_densities


@pytest.mark.parametrize("analysis, expected", [("tran", [[10., 20.], [15., 51.]]),
                                                ("ac", [[5., 10.], [7.5, 25.5]])])
def test_losses_compute_forms_once_and_preserve_complex_values(monkeypatch, analysis, expected):
    nets = [SimpleNamespace(net="A", columns=slice(0, 1)), SimpleNamespace(net="B", columns=slice(1, 2))]
    currents = SimpleNamespace(nets=nets, resistive=2)
    course = np.array([[1 + 2j, 3 - 1j], [2 - 1j, -1 + 4j]])
    solution = Solution(None, currents, np.array([1., 2.]), analysis, course)
    forms = {"A": np.array([[2.]]), "B": np.array([[3.]])}
    calls = []

    def build_forms(self):
        calls.append(1)
        return forms

    monkeypatch.setattr(Solution, "_forms", build_forms)
    losses = solution.losses
    assert list(losses) == ["A", "B"]
    np.testing.assert_array_equal(list(losses.values()), expected)
    assert len(calls) == 1


def test_empty_losses_have_no_forms():
    solution = Solution(None, SimpleNamespace(nets=[], resistive=0), np.array([1.]), "tran", np.empty((0, 1)))
    assert solution.losses == {}


def test_straight_track_loss_is_current_squared_times_resistance(tmp_path):
    text = BoardText().part("J1", p1=("SIG", 5, 5)).part("R1", p1=("SIG", 25, 5)).track("SIG", (5, 5), (25, 5), width=0.3)
    copper = Copper(Board.read(text.design, text.write(tmp_path), FOUR_LAYERS), 0.25)
    amps = {"SIG": {("J1", "1"): np.ones(1), ("R1", "1"): -np.ones(1)}}
    solution = Solution.of(copper, "tran", np.array([0.0]), amps, [], lambda *_: None)
    resistance = FOUR_LAYERS.resistivity_ohm_m / 35e-6 * 19.2 / 0.3
    assert solution.losses["SIG"][0] == pytest.approx(resistance, rel=0.015, abs=0)


def test_return_ranking_once_keeps_ties_and_original_net_order(monkeypatch):
    class StopAfterSelection(Exception):
        pass

    names = ["GND", *[f"N{i}" for i in range(10)]]
    nets = [SimpleNamespace(net=name, columns=slice(i, i + 1),
                            drive=SimpleNamespace(amperes=np.ones((1, 1)), pins=((name, "1"),)),
                            flow=SimpleNamespace(mixed=lambda mixing: mixing))
            for i, name in enumerate(names)]
    currents = SimpleNamespace(nets=nets, response=True)
    copper = SimpleNamespace(board=SimpleNamespace(nets={"GND": SimpleNamespace(pads=[1])}))
    strengths = [0, 11, 9, 4, 8, 7, 6, 5, 4, 10, 1]
    answer = Solution(copper, currents, np.array([1.]), "tran", np.array(strengths, dtype=float)[:, None])
    monkeypatch.setattr(Solution, "main_plane", property(lambda self: "GND"))
    monkeypatch.setattr(Solution, "_strips", lambda self, net: True)
    monkeypatch.setattr(Solution, "_ground_beside", lambda self, plane, net, pin: pin)
    rankings = []
    original_sorted = builtins.sorted

    def counted_sorted(values, *args, **kwargs):
        rankings.append(1)
        return original_sorted(values, *args, **kwargs)

    monkeypatch.setattr(solution_module, "sorted", counted_sorted, raising=False)

    def inspect_selection(self, plane, pins, amperes):
        assert pins == tuple((name, "1") for name in ("N0", "N1", "N2", "N3", "N4", "N5", "N6", "N8"))
        np.testing.assert_array_equal(amperes, -np.diag([11., 9., 4., 8., 7., 6., 5., 10.]))
        raise StopAfterSelection

    monkeypatch.setattr(Solution, "_ground_flow", inspect_selection)
    with pytest.raises(StopAfterSelection):
        _ = answer.returns
    assert len(rankings) == 1


def _currents(name, tmp_path, pitch=0.125):
    text = fields_boards.board(name)
    copper = Copper(Board.read(text.design, text.write(tmp_path), fields_boards.stack(name)), pitch)
    ones = np.ones(1)
    amperes = {"SIG": {("J1", "1"): ones, ("R1", "1"): -ones}, "GND": {("J1", "2"): -ones, ("R1", "2"): ones}}
    return currents_of(copper, amperes, [], (2 * np.pi * 1e4, 2 * np.pi * 3e7), lambda text, share: None)


def _sheet_currents(currents, hertz):
    """A / m averaged over the reference's 1 mm cells: [plane, x or y, i, j]."""
    size = currents.resistive
    base = currents.on_planes(np.vstack([currents.coefficients, np.zeros((len(currents.response.seconds), 1))]))[0]
    answer = currents.response.at_frequencies(np.array([hertz]), currents.eddy_course.astype(complex))
    mixing = np.vstack([np.zeros((size, 2)), np.concatenate([answer.real, answer.imag], axis=1)])
    real, imaginary = currents.on_planes(mixing)
    total = (base + real + 1j * imaginary) / currents.copper.grid.pitch * 1e3
    cells = np.stack([(total[0][:, :-1, :-1] + total[0][:, 1:, :-1]) / 2, (total[1][:, :-1, :-1] + total[1][:, :-1, 1:]) / 2], axis=1)
    parts = round(1 / currents.copper.grid.pitch)
    return cells.reshape(*cells.shape[:2], 30, parts, 20, parts).mean(axis=(3, 5)), answer


def _reference(name, hertz, plane):
    data = fields_boards.reference(name)["results"][str(int(hertz))]["planes"][plane]
    first, end = data["x_index_range"]
    values = np.array([np.array(data[f"{axis}_re"]) + 1j * np.array(data[f"{axis}_im"]) for axis in ("kx", "ky")])
    return slice(first, end), values


def test_return_current_under_a_strip_equals_the_closed_form(tmp_path):
    """At 10 MHz, halfway between the ends, where the images of the ends are far away."""
    currents = _currents("strip", tmp_path)
    answer = currents.response.at_frequencies(np.array([1e7]), currents.eddy_course + 0j)
    mixing = np.vstack([currents.coefficients, np.zeros((len(answer), 1))]).astype(complex)
    mixing[currents.resistive:] = answer
    real, imaginary = currents.on_planes(np.concatenate([mixing.real, mixing.imag], axis=1))
    grid = currents.copper.grid
    got = -(real + 1j * imaginary)[0, 0, round(15 / grid.pitch), :-1] / grid.pitch * 1e3
    y = (grid.centres[1] - 10) * 1e-3
    known = reference.strip_over_plane(y, 1e-3, 0.245e-3, 1.0)
    assert np.abs(got - known).max() < 0.05 * known.max()


@pytest.mark.parametrize("hertz, limit", [(1e5, 0.05), (1e6, 0.05), (1e7, 0.10)])
def test_return_current_around_a_slot(tmp_path, hertz, limit):
    currents = _currents("slot", tmp_path)
    got, _ = _sheet_currents(currents, hertz)
    span, expected = _reference("slot", hertz, "gnd")
    difference = np.linalg.norm(got[0][:, span] - expected) / np.linalg.norm(expected)
    assert difference < limit


@pytest.mark.parametrize("hertz", [1e5, 1e6, 1e7])
def test_ten_stitching_vias_share_the_return_current(tmp_path, hertz):
    currents = _currents("vias", tmp_path)
    got, answer = _sheet_currents(currents, hertz)
    for index, plane in enumerate(("gnd_upper", "gnd_lower")):
        span, expected = _reference("vias", hertz, plane)
        difference = np.linalg.norm(got[index][:, span] - expected) / np.linalg.norm(expected)
        assert difference < 0.1
    known = np.array([complex(*pair) for pair in fields_boards.reference("vias")["results"][str(int(hertz))]["stitching_via_currents_A"]])
    ground = next(net for net in currents.nets if net.net == "GND")
    base = currents.off_planes(ground, np.vstack([currents.coefficients, np.zeros_like(answer.real)]))[1][:, 0]
    mixing = np.vstack([np.zeros((currents.resistive, 2)), np.concatenate([answer.real, answer.imag], axis=1)])
    eddy = currents.off_planes(ground, mixing)[1]
    through = base + eddy[:, 0] + 1j * eddy[:, 1]
    np.testing.assert_allclose(through, -known, atol=0.1 * np.abs(known).max())


def test_a_pad_number_with_two_pins_makes_no_hot_spot_between_them(tmp_path):
    """The current to the second pin runs flat between both, not through one point halfway, however fine the mesh is."""
    highest = []
    for pitch in (0.4, 0.2, 0.1):
        text = BoardText().part("R1", p1=("SIG", 5, 10), p2=("GND", 5, 13)).track("SIG", (5, 10), (20, 10)).via("GND", 5, 13)
        text.components.append({"ref": "J1", "pins": {"1": "SIG", "2": "GND"}})
        pins = " ".join(f'(pad "{number}" thru_hole circle (at {x} {y}) (size 1.4 1.4) (drill 0.9) (layers "*.Cu") (net "{net}"))'
                        for number, net, x, y in ((1, "SIG", 20, 10), (2, "GND", 20, 4), (2, "GND", 20, 16)))
        text.raw(f'(footprint "Test:J1" (layer "F.Cu") (at 0 0) (property "Reference" "J1") {pins})')
        text.plane("GND", (0, 0, 30, 20), (20, 10, 2.0))
        copper = Copper(Board.read(text.design, text.write(tmp_path), fields_boards.stack("slot")), pitch)
        step = np.array([0.0, 0.0, 1.0, 1.0])
        amperes = {"SIG": {("R1", "1"): step, ("J1", "1"): -step}, "GND": {("R1", "2"): -step, ("J1", "2"): step}}
        axis = np.array([0.0, 1e-7, 1.01e-7, 2e-7])
        solution = Solution.of(copper, "tran", axis, amperes, [], lambda text, share: None)
        cells = np.linalg.norm(cell_densities(solution.faces[:, :, 0], pitch), axis=1).max(axis=0)
        between = cells[round(19 / pitch):round(21 / pitch), round(6 / pitch):round(8 / pitch)].max()
        highest.append(between / cells[round(8 / pitch):round(16 / pitch), round(9 / pitch):round(11 / pitch)].max())
    assert max(highest) < 1
    assert highest[2] < 1.2 * highest[1]
