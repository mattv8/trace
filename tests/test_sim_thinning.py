"""What a plot of very many samples loses, and what it never does."""

import tracemalloc

import numpy as np
import pytest
from recorded import plot, repeated, table_of
from test_sim_record import assert_balanced, circuit, example, port

from tracecad.sim import record as records
from tracecad.sim.backends import recording, thinning

ROWS = 150_000


def write_plot(path, table, names):
    listed = "".join(f"\t{number}\t{name}\tvoltage\n" for number, name in enumerate(names))
    path.write_bytes(f"Title: t\nFlags: real\nNo. Variables: {len(names)}\nNo. Points: {len(table)}      \nVariables:\n{listed}Binary:\n".encode()
                     + table.astype("<f8").tobytes())
    return path


@pytest.fixture
def run(tmp_path):
    """A sawtooth with ringing after each edge, on steps that shrink there; a slow voltage; rounding; and a first sample that no circuit draws."""
    steps = np.tile(np.geomspace(1e-10, 2e-8, 150), ROWS // 150)
    x = np.cumsum(steps)
    period = steps[:150].sum()
    phase = np.arange(ROWS) // 150 * -period + x
    ripple = 2 * phase / period + 0.3 * np.exp(-phase / 3e-8) * np.sin(phase / 2e-8)
    slow = 5 + 0.01 * np.sin(x * 2e4)
    rounding = 1e-20 * np.random.default_rng(1).normal(size=ROWS)
    spike = np.zeros(ROWS)
    spike[70_001] = -4.0
    jump = np.arange(ROWS) * 2 / ROWS + 0.0008 * (np.arange(ROWS) >= 150)  # Too small to bend a line, but steeper than all else.
    table = np.column_stack([x, ripple, slow, rounding, spike, jump])
    table[0, 1] = 1e6
    return write_plot(tmp_path / "record.raw", table, ["time", "i(l1)", "v(1)", "@r1[i]", "@r2[i]", "@r3[i]"])


def missed(full, kept):
    """The largest distance of a sample from the straight line between its kept neighbours, for each quantity."""
    return np.array([np.max(np.abs(np.interp(full[1:, 0], kept[1:, 0], kept[1:, column]) - full[1:, column])) for column in range(1, full.shape[1])])


def test_a_plot_of_up_to_100000_samples_is_copied(tmp_path, run):
    short = write_plot(tmp_path / "short.raw", table_of(run)[:100_000], ["time", "a", "b", "c", "d", "e"])
    assert records.thin(short, tmp_path / "thin.raw", 100_000) == 0
    assert (tmp_path / "thin.raw").read_bytes() == short.read_bytes()


def test_a_straight_line_replaces_every_sample_that_is_left_out(tmp_path, run):
    share = records.thin(run, tmp_path / "thin.raw", 140_000)
    full, kept = table_of(run), table_of(tmp_path / "thin.raw")
    assert share == 0.0005
    assert len(kept) < ROWS / 2, "rounding far below 1 uA keeps no sample"
    assert set(map(bytes, kept)) <= set(map(bytes, full))
    assert np.all(np.diff(kept[:, 0]) > 0)
    peaks = np.max(np.abs(full[1:, 1:]), axis=0)
    assert np.all(missed(full, kept) <= np.maximum(share * peaks, 1e-6) * (1 + 1e-9))
    assert missed(full, kept)[0] > 0.2 * share * peaks[0], "the first sample, a million times larger, is no measure"


def test_ends_extremes_and_the_steepest_change_stay(tmp_path, run):
    records.thin(run, tmp_path / "thin.raw", 140_000)
    full, kept = table_of(run), table_of(tmp_path / "thin.raw")
    assert kept[:2].tolist() == full[:2].tolist()
    assert kept[-1].tolist() == full[-1].tolist()
    for column in range(1, full.shape[1]):
        for extreme in (np.argmax, np.argmin):
            assert kept[1:][extreme(kept[1:, column])].tolist() == full[1:][extreme(full[1:, column])].tolist()
        steepest = [np.max(np.abs(np.diff(table[1:, column]) / np.diff(table[1:, 0]))) for table in (full, kept)]
        assert steepest[1] == steepest[0]


def test_the_share_grows_only_as_far_as_it_must(tmp_path, run):
    unforced = records.thin(run, tmp_path / "thin.raw", 140_000)
    room = len(table_of(tmp_path / "thin.raw"))
    assert records.thin(run, tmp_path / "thin.raw", room) == unforced
    share = records.thin(run, tmp_path / "less.raw", room * 2 // 3)
    kept = len(table_of(tmp_path / "less.raw"))
    assert unforced < share <= 0.01
    assert 0.85 * (room * 2 // 3) < kept <= room * 2 // 3


def test_a_plot_that_does_not_fit_with_one_percent_is_refused(tmp_path, run):
    with pytest.raises(ValueError, match=r"^This run has too many samples for the fields\. Record a shorter part of it\.$"):
        records.thin(run, tmp_path / "thin.raw", 5000)
    assert not (tmp_path / "thin.raw").exists()


def test_a_plot_with_a_value_that_is_no_number_is_refused(tmp_path, run):
    """Also one in a sample that would be left out, or the rest would look sound."""
    for value in (np.nan, np.inf):
        table = table_of(run)
        table[70_500, 2] = value
        with pytest.raises(ValueError, match=r"^The record of all currents has a value that is no number\.$"):
            records.thin(write_plot(tmp_path / "bad.raw", table, ["time", "a", "b", "c", "d", "e"]), tmp_path / "thin.raw", 140_000)
        assert not (tmp_path / "thin.raw").exists()


def test_thinning_again_counts_what_was_lost_before(tmp_path, run, monkeypatch):
    monkeypatch.setattr(thinning, "ALWAYS_KEPT", 1000)
    once, twice = tmp_path / "once.raw", tmp_path / "twice.raw"
    share = records.thin(run, once, 140_000)
    rows = len(table_of(once))
    before = thinning.Loss(share, thinning.ROUNDING)
    both = records.thin(once, twice, rows * 9 // 10, before)
    full, kept = table_of(run), table_of(twice)
    assert share + 0.0005 <= both <= 0.01 and len(kept) <= rows * 9 // 10
    peaks = np.max(np.abs(full[1:, 1:]), axis=0)
    assert np.all(missed(full, kept) <= np.maximum(both * peaks, 2e-6) * (1 + 1e-9))
    left_of_it = thinning.Loss(both, 2e-6).tolerance(peaks) - before.tolerance(peaks)
    assert np.all(missed(table_of(once), kept) <= left_of_it * (1 + 1e-9)), "what the first time cost is taken off"
    with pytest.raises(thinning.TooManySamples):
        records.thin(once, tmp_path / "third.raw", rows - 1, thinning.Loss(0.01, thinning.ROUNDING))


def test_the_size_of_the_pieces_does_not_change_the_landmarks(run, monkeypatch):
    source = recording.Plot.open(run)
    at_once = thinning.Landmarks.of(source)
    monkeypatch.setattr(recording, "PIECE_BYTES", 48 * 777)
    in_pieces = thinning.Landmarks.of(source)
    assert at_once.rows.tolist() == in_pieces.rows.tolist()
    assert at_once.peaks.tolist() == in_pieces.peaks.tolist()


def test_thinning_needs_no_memory_for_the_length_of_the_run(tmp_path, run, monkeypatch):
    monkeypatch.setattr(recording, "PIECE_BYTES", 1 << 16)
    tracemalloc.start()
    records.thin(run, tmp_path / "thin.raw", 140_000)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < run.stat().st_size / 2


def test_a_plot_whose_axis_turns_round_is_refused(tmp_path, run):
    table = table_of(run)
    table[90_000, 0] = 0
    with pytest.raises(ValueError, match="axis"):
        records.thin(write_plot(run, table, ["time", "a", "b", "c", "d", "e"]), tmp_path / "thin.raw", 140_000)


def test_the_start_from_declared_voltages_keeps_its_second_sample(tmp_path):
    """The first current of such a run is a copy of the second one, so a later one in its place would be wrong."""
    design = circuit({"J1": port("IN"), "R1": ("resistor", "10", {"p": "IN", "n": "OUT"}), "C1": ("capacitor", "1uF", {"p": "OUT", "n": "GND"})},
                     {"analysis": "tran", "duration_s": 5e-4, "step_s": 1e-7, "initial_v": {"OUT": 3.0},
                      "sources": [{"id": "s", "net": "IN", "kind": "sine", "value": 5.0, "amplitude": 4.0, "frequency_hz": 1e4}]})
    whole, proof = repeated(*plot(design, {}, tmp_path), 25)
    full = records.read(design, {}, whole, proof)
    thin = tmp_path / "thin.raw"
    assert records.thin(whole, thin, 100_000) > 0
    found = records.read(design, {}, thin, {**proof, "rows": recording.Plot.open(thin).rows})
    assert len(found.x) < len(full.x) / 10
    assert found.x[:2].tolist() == full.x[:2].tolist()
    for pin, current in full.pads.items():
        assert found.pads[pin][0] == current[0]


def test_the_second_sample_stays_although_a_line_would_replace_it(tmp_path):
    x = np.arange(ROWS) * 1e-9
    whole = write_plot(tmp_path / "record.raw", np.column_stack([x, np.sin(x * 1e6 + 0.7)]), ["time", "i(l1)"])
    records.thin(whole, tmp_path / "thin.raw", 140_000)
    assert table_of(tmp_path / "thin.raw")[:2].tolist() == table_of(whole)[:2].tolist()


def integral(x, first, second):
    """Of the product of two courses that are straight lines between their samples."""
    a, b, c, d = first[:-1], first[1:], second[:-1], second[1:]
    return float(np.sum(np.diff(x) * (2 * a * c + a * d + b * c + 2 * b * d)) / 6)


def assert_as_accurate(full, thin, share):
    length = full.x[-1] - full.x[0]
    assert thin.x[-1] - thin.x[0] == length
    assert thin.missing == full.missing
    for pin, current in full.pads.items():
        largest = np.max(np.abs(current))
        if largest <= 1e-3:
            continue
        kept, one, other = thin.pads[pin], np.ones_like(current), np.ones_like(thin.pads[pin])
        assert np.sqrt(integral(thin.x, kept, kept) / length) == pytest.approx(np.sqrt(integral(full.x, current, current) / length), abs=share * largest), pin
        assert integral(thin.x, kept, other) / length == pytest.approx(integral(full.x, current, one) / length, abs=share * largest), pin
        assert np.max(np.abs(kept)) == pytest.approx(largest, abs=share * largest), pin
        steepest = [np.max(np.abs(np.diff(course) / np.diff(x))) for x, course in ((full.x[1:], current[1:]), (thin.x[1:], kept[1:]))]
        assert steepest[1] == pytest.approx(steepest[0], rel=0.02), pin


@pytest.mark.parametrize(("path", "bench", "times"), [("interconnect/plane-feed/design.json", "load-step", 30),
                                                      ("converters/step-down-1v8-switching.json", "ripple", 40)])
def test_pad_currents_keep_their_size_and_balance(tmp_path, path, bench, times):
    design, settings = example(path), {"bench": bench}
    whole, proof = repeated(*plot(design, settings, tmp_path), times)
    assert proof["rows"] > 100_000
    thin = tmp_path / "thin.raw"
    share = records.thin(whole, thin, 100_000)
    found = records.read(design, settings, thin, {**proof, "rows": recording.Plot.open(thin).rows})
    assert_balanced(design, found)
    assert_as_accurate(records.read(design, settings, whole, proof), found, share)
