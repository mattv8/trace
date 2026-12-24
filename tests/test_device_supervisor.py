"""The reset supervisors on real ngspice, judged by their published thresholds and delays on the solver's own samples."""

import hashlib
import math
import shutil
import subprocess
from dataclasses import dataclass
from itertools import pairwise, product

import pytest

from tracecad.sim import models
from tracecad.sim.connectivity import Element
from tracecad.sim.devices import DEVICES, supervisor, versions
from tracecad.sim.service import inspect_design, solve

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


@dataclass(frozen=True)
class Published:
    """Typical values of a part, and the net that it watches."""

    net: str
    good: float
    falling: float
    rising: float
    delay: float
    shortest_dip: float  # At 5 % overdrive.


PARTS = {
    "tlv803ea29": Published("VDD", 3.3, 2.93, 2.93 * 1.012, 0.2, 10e-6),  # SLVSES2J sections 7.5 and 7.6.
    "tps3808g01": Published("SENSE", 0.45, 0.405, 0.405 * 1.015, 0.02, 20e-6),  # SBVS050N sections 6.5 and 6.6.
}
NETS = {"gnd": "GND", "reset": "RESET", "vdd": "VDD", "mr": "VDD", "sense": "SENSE"}

def test_tps3808_package_and_transient(tmp_path):
    from tracecad.sim.devices import describe, tps3808

    assert describe("tps3808g01")["pin_map"] == {
        "reset": "1", "gnd": "2", "mr": "3", "sense": "5", "vdd": "6",
    }
    part = Element("U7", "tps3808g01", ("reset", "0", "supply", "sense", "supply"), {}, {})
    deck = [
        "TPS3808 transient", *tps3808.emit(part, 0, None),
        "Vdd supply 0 3.3",
        "Vs sense 0 PWL(0 0 1u 0.42 0.03 0.42 0.030001 0.4 0.031 0.4)",
        "Rpull supply reset 56k",
        ".control", "tran 1u 0.031", "wrdata result.txt v(reset)", "quit", ".endc", ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]
    def at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))[1]
    assert at(0.01) < 0.1
    assert at(0.019) < 0.1
    assert at(0.022) > 3
    assert at(0.03001) > 2
    assert at(0.0301) < 0.1


def test_tps3808_rejects_manual_reset_not_tied_to_supply():
    from tracecad.sim.devices import tps3808

    part = Element("U7", "tps3808g01", ("reset", "0", "mr", "sense", "supply"), {}, {})
    with pytest.raises(ValueError, match="MR"):
        tps3808.emit(part, 0, None)


def test_tps3808_rejects_connected_ct():
    from tracecad.sim import models

    manifest = models.inspect("tps3808g01")
    component = {"mpn": manifest["mpn"], "footprint": manifest["footprint"],
                 "pins": {"1": "reset", "2": "GND", "3": "vdd",
                          "4": "ct", "5": "sense", "6": "vdd"}}
    with pytest.raises(ValueError, match="connected pads"):
        models.resolve(component, {"model": "tps3808g01", "pin_map": manifest["pin_map"]})


def test_supervisor_rejects_invalid_parameters():
    for value in (0, -1, math.inf, math.nan, 1000):
        with pytest.raises(ValueError):
            supervisor.validate({"threshold": value})


def test_supervisor_delays_release_and_reasserts(tmp_path):
    part = Element("U1", "tlv803ea29", ("0", "reset", "supply"), {}, {})
    deck = [
        "Supervisor transient",
        *supervisor.emit(part, 0, None),
        "Vdd supply 0 PWL(0 0 1u 3.3 0.3 3.3 0.300001 2.8 0.31 2.8)",
        "Rpull supply reset 10k",
        ".control",
        "tran 0.0001 0.31",
        "wrdata result.txt v(reset)",
        "quit",
        ".endc",
        ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(
        ["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]

    def voltage_at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))[1]

    assert voltage_at(0.1) < 0.1
    assert next(time for time, voltage in samples if time > 0.1 and voltage > 1.5) == pytest.approx(0.2, abs=0.005)
    assert voltage_at(0.25) > 3.0
    assert voltage_at(0.305) < 0.1


def test_hysteresis_delay_and_sink_with_offset_ground(tmp_path):
    part = Element("U1", "tlv803ea29", ("base", "reset", "supply"), {}, {})
    deck = [
        "Supervisor hysteresis",
        *supervisor.emit(part, 4, None),
        "Vbase base 0 2",
        ("Vdd supply base PWL(0 0 1u 2.95 0.24 2.95 0.240001 3.0 "
         "0.50 3.0 0.500001 2.95 0.52 2.95 0.520001 2.90 0.54 2.90)"),
        "Rpull supply reset 10k",
        ".control",
        "tran 0.0001 0.54",
        "wrdata result.txt v(reset,base) i(vsinkz4)",
        "quit",
        ".endc",
        ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(
        ["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]
    def at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))
    assert at(0.22)[1] < 0.1
    assert at(0.35)[1] < 0.1
    assert at(0.49)[1] > 2.8
    assert at(0.51)[1] > 2.8
    assert at(0.53)[1] < 0.1
    assert at(0.53)[3] > 0


@pytest.mark.parametrize(("model", "digest", "text"), [
    ("tlv803ea29", "600c8dd46791c81b7ba93b696a5b2e2885f4e668b9f1bd0469e2ac5c93960265",
     "ebdc1ad1bf5bb5397b218895279d7859eecf89955a3eeb16da98362a8f5a09c3"),
    ("tps3808g01", "46a1d20e4d0d266eedf2dac8ec3ae5548a2010dbaad9fc1f2a830b38f9c7a1fd",
     "4a5e519f482482140ddb4d6ddc71bef8a2e0340e327ac80ce53f8269ae53de21"),
])
def test_first_versions_keep_their_text(model, digest, text):
    """Saved designs pin them, so neither their manifests nor their circuits may change."""
    released = models._released(model, versions(model)["1"]["digest"])
    assert released["digest"] == digest
    nodes = {"gnd": "5", "reset": "2", "vdd": "3", "mr": "3", "sense": "4"}
    part = Element("U1", model, tuple(nodes[terminal] for terminal in released["terminals"]), released["parameters"], released)
    assert hashlib.sha256("\n".join(DEVICES[model].emit(part, 7, None)).encode()).hexdigest() == text


def _steps(levels: list[tuple[float, float]]) -> list[list[float]]:
    """A source that moves to each level within 10 ns."""
    corners = [[0.0, levels[0][1]]]
    for time, volts in levels[1:]:
        corners += [[time, corners[-1][1]], [time + 1e-8, volts]]
    return [*corners, [100.0, corners[-1][1]]]


def _supervised(model: str, levels: list[tuple[float, float]], *, supply: float = 3.3, pull: str = "47k", version: str | None = None,
                parameters: dict | None = None, **bench) -> dict:
    """A supervisor whose watched net steps through these levels. RESET has a pull-up to VDD and no capacitor."""
    digest = versions(model)[version].get("digest") if version else None
    manifest = (models._released(model, digest) if digest else None) or models.inspect(model)
    watched = PARTS[model].net
    sources = [{"id": "watched", "net": watched, "kind": "pwl", "value": levels[0][1], "points": _steps(levels)}]
    if watched != "VDD":
        sources.append({"id": "supply", "net": "VDD", "kind": "dc", "value": supply})
    return {"name": "supervised", "components": [
        {"ref": "U1", "mpn": manifest["mpn"], "footprint": manifest["footprint"],
         "pins": {pad: NETS[terminal] for terminal, pad in manifest["pin_map"].items()}},
        {"ref": "R1", "value": pull, "pins": {"1": "VDD", "2": "RESET"}},
    ], "simulation_spec": {"version": 1, "ground": "GND", "bindings": {
        "U1": {"model": model, "pin_map": manifest["pin_map"], "digest": manifest["digest"], "parameters": parameters or {}},
        "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    }, "testbenches": [{"id": "b", "analysis": "tran", "sources": sources, "probes": [
        {"id": "supply", "kind": "voltage", "net": "VDD"}, {"id": "reset", "kind": "voltage", "net": "RESET"}], **bench}]}}


def _add(design: dict, ref: str, model: str, nets: tuple[str, ...], value: str = "", **parameters: float) -> None:
    """Another part, connected in the terminal order of its model."""
    pads = {terminal: str(number) for number, terminal in enumerate(models.inspect(model)["terminals"], 1)}
    design["components"].append({"ref": ref, "value": value or model, "pins": dict(zip(pads.values(), nets, strict=True))})
    design["simulation_spec"]["bindings"][ref] = {"model": model, "pin_map": pads, "parameters": parameters}


def _feed_through(design: dict, resistance: str) -> None:
    """Move the source of the watched net behind a resistor."""
    source = design["simulation_spec"]["testbenches"][0]["sources"][0]
    _add(design, "R2", "resistor", ("IN", source["net"]), resistance)
    source["net"] = "IN"


def _samples(design: dict) -> tuple[list[float], list[float], list[float]]:
    """Times, supply and RESET of every accepted step."""
    wave = solve(design, {}).wave
    supply, reset = (trace["values"] for trace in wave["traces"])
    return wave["x"], supply, reset


def _resets(design: dict) -> list[tuple[float, float]]:
    """When RESET is below half its supply: first sample, and first sample after it."""
    times, supply, reset = _samples(design)
    found, begin = [], None
    for time, rail, volts in zip(times, supply, reset, strict=True):
        low = volts < 0.5 * rail
        if low and begin is None:
            begin = time
        elif not low and begin is not None:
            found.append((begin, time))
            begin = None
    return found if begin is None else [*found, (begin, math.inf)]


def _dip(model: str, width: float, overdrive: float = 0.05, start: float = 1e-3) -> list[tuple[float, float]]:
    part = PARTS[model]
    return [(0.0, part.good), (start, part.falling * (1 - overdrive)), (start + width, part.good)]


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("pull", ["1k", "47k", "1M"])
@pytest.mark.parametrize(("method", "reltol", "step"), [
    ("trap", 1e-3, 5e-4), ("trap", 1e-7, 5e-5), ("gear", 1e-2, 5e-3), ("gear", 1e-7, 5e-4)])
def test_reset_stays_within_its_rails(model, pull, method, reltol, step):
    """Supply on, a dip of 50 us after the release, supply off."""
    part = PARTS[model]
    released = 1.5 * part.delay
    levels = [(0.0, 0.0), (1e-3, part.good), (released, 0.9 * part.falling), (released + 5e-5, part.good), (2 * released, 0.0)]
    duration = 2.1 * released
    design = _supervised(model, levels, pull=pull, duration_s=duration, step_s=min(step, duration / 10),
                         solver={"method": method, "reltol": reltol})
    _, supply, reset = _samples(design)
    assert max(reset) > 3.26
    assert all(-1e-3 <= volts <= rail + 1e-3 for rail, volts in zip(supply, reset, strict=True))


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("share", [1.2, 5, 100])
def test_every_noticed_dip_restarts_the_whole_delay(model, share):
    part = PARTS[model]
    width = share * part.shortest_dip
    [(asserted, released)] = _resets(_supervised(model, _dip(model, width), duration_s=1.2 * part.delay, step_s=part.delay / 200))
    assert 1e-3 < asserted < 1e-3 + max(width, 40e-6)
    assert released - (1e-3 + width) == pytest.approx(part.delay, rel=2e-3)


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
def test_a_second_dip_restarts_the_delay_unless_it_is_too_short(model):
    part = PARTS[model]
    halfway = 1e-3 + part.delay / 2
    for share, counted_from in ((1.5, halfway), (0.5, 1e-3)):
        width = share * part.shortest_dip
        levels = _dip(model, 1.5 * part.shortest_dip) + _dip(model, width, start=halfway)[1:]
        [(_, released)] = _resets(_supervised(model, levels, duration_s=2 * part.delay, step_s=part.delay / 200))
        assert released - counted_from == pytest.approx(part.delay, rel=5e-3), share


@requires_ngspice
@pytest.mark.parametrize(("model", "overdrive", "share"), [
    # Shortest noticed dip relative to 5 % overdrive, read from SLVSES2J figure 7-26 and SBVS050N figure 6-5.
    ("tlv803ea29", 0.05, 1.0), ("tlv803ea29", 0.10, 0.70), ("tlv803ea29", 0.25, 0.44), ("tlv803ea29", 0.50, 0.31),
    ("tps3808g01", 0.01, 2.38), ("tps3808g01", 0.05, 1.0), ("tps3808g01", 0.10, 0.61), ("tps3808g01", 0.45, 0.19),
])
def test_deeper_dips_are_noticed_sooner(model, overdrive, share):
    part = PARTS[model]
    for factor, noticed in ((0.85, False), (1.15, True)):
        width = factor * share * part.shortest_dip
        design = _supervised(model, _dip(model, width, overdrive), duration_s=2e-3, step_s=1e-4)
        assert any(released == math.inf for _, released in _resets(design)) is noticed, factor


@requires_ngspice
@pytest.mark.parametrize(("model", "until", "resets"), [
    ("tlv803ea29", 47e-3, False), ("tlv803ea29", 50e-3, True), ("tps3808g01", 52e-3, False), ("tps3808g01", 61e-3, True)])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_shallow_dip_counts_from_the_threshold_on(model, until, resets, method):
    """0.05 % below the threshold a dip needs 23.9 (TLV) and 33.9 ms (TPS) with a notice time of 10 ms. This one lasts from 24.3 ms on."""
    part = PARTS[model]
    times = {"glitch_immunity": 1e-2, "assertion_delay": 1e-2} if model == "tlv803ea29" else {"assertion_delay": 1e-2}
    design = _supervised(model, [(0.0, part.good)], parameters={**times, "release_delay": 3e-2}, duration_s=0.15, step_s=4e-2,
                         solver={"method": method, "reltol": 1e-2})
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [
        [0.0, part.good], [1e-3, 1.001 * part.falling], [36e-3, 0.9995 * part.falling], [until, 0.9995 * part.falling],
        [until + 1e-5, part.good], [1.0, part.good]]
    assert bool(_resets(design)) is resets


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("visits", "fraction"), [(1000, 2e-4), (100, 1e-3), (10, 1e-2)])
@pytest.mark.parametrize(("share", "resets"), [(0.95, False), (1.05, True)])
def test_many_short_visits_below_the_threshold_add_up(model, method, visits, fraction, share, resets):
    """95 or 105 % of the shortest dip, at the end in visits of this fraction of it with a supply between the thresholds after each."""
    part = PARTS[model]
    width = fraction * part.shortest_dip
    low, between, time = 0.95 * part.falling, 1.005 * part.falling, 1e-3 + (share - visits * fraction) * part.shortest_dip
    points = [[0.0, part.good], [1e-3, part.good], [1e-3 + 1e-11, low], [time, low], [time + 1e-11, between]]
    for _ in range(visits):
        time += 3 * width
        points += [[time, between], [time + 1e-11, low], [time + width, low], [time + width + 1e-11, between]]
    design = _supervised(model, [(0.0, part.good)], duration_s=2e-3, step_s=5e-4, solver={"method": method})
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [
        *points, [time + 5 * width, between], [time + 5 * width + 1e-9, part.good], [1.0, part.good]]
    assert bool(_resets(design)) is resets


@requires_ngspice
@pytest.mark.parametrize(("model", "exponent"), [("tlv803ea29", 0.6), ("tps3808g01", 0.85)])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("pieces", "steps"), [(6, 10), (1, 0.1)])
@pytest.mark.parametrize(("share", "resets"), [(0.985, False), (1.015, True)])
def test_a_dip_with_slopes_counts_within_1_percent(model, exponent, method, pieces, steps, share, resets):
    """Triangles from between the thresholds to half the threshold and back. Six need ten steps for each slope, one needs no such care."""
    part = PARTS[model]
    top, bottom, shape = 1.005 * part.falling, 0.5 * part.falling, exponent + 1
    # The mean speed on a slope from the threshold to 50 % overdrive, relative to 5 % overdrive.
    mean = 0.065 / shape * ((0.515 / 0.065) ** shape - (0.015 / 0.065) ** shape) / 0.5
    slope = share * part.shortest_dip / mean / (2 * pieces) * (top - bottom) / (part.falling - bottom)
    points, time = [[0.0, part.good], [1e-3, part.good], [1e-3 + 1e-9, top]], 1e-3 + 1e-9
    for _ in range(pieces):
        points += [[time + 1e-7, top], [time + 1e-7 + slope, bottom], [time + 1e-7 + 2 * slope, top]]
        time += 1e-7 + 2 * slope
    design = _supervised(model, [(0.0, part.good)], duration_s=1.1e-3, step_s=slope / steps, solver={"method": method})
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [*points, [time + 1e-7, top], [time + 2e-7, part.good], [1.0, part.good]]
    assert bool(_resets(design)) is resets


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize(("method", "reltol", "step"), [(method, reltol, step) for method in ("trap", "gear") for reltol in (1e-2, 1e-3, 1e-7)
                                                        for step in (1e-5, 1e-3)])
def test_reset_knows_its_thresholds_within_0_05_percent(model, method, reltol, step):
    """Just above the falling threshold and just below the rising one nothing changes."""
    part = PARTS[model]
    levels = [(0.0, part.good), (1e-3, 1.0005 * part.falling), (4e-3, 0.9995 * part.falling), (5e-3, 0.9995 * part.rising), (8e-3, 1.0005 * part.rising)]
    [(asserted, released)] = _resets(_supervised(model, levels, parameters={"release_delay": 1e-3}, duration_s=1e-2, step_s=step,
                                                 solver={"method": method, "reltol": reltol}))
    assert 4e-3 < asserted < 4.1e-3
    assert released == pytest.approx(9e-3, abs=1e-5)


@requires_ngspice
@pytest.mark.parametrize(("model", "overdrive", "delay"), [("tlv803ea29", 0.10, 30e-6), ("tps3808g01", 0.05, 20e-6)])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_reset_falls_after_the_declared_time(model, overdrive, delay, method):
    """At the overdrive for which the datasheet states it."""
    levels = [(0.0, PARTS[model].good), (1e-3, (1 - overdrive) * PARTS[model].falling)]
    [(asserted, _)] = _resets(_supervised(model, levels, duration_s=2e-3, step_s=1e-4, solver={"method": method}))
    assert asserted - 1e-3 == pytest.approx(delay, rel=1e-2)


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("nanoseconds", "ends_the_dip"), [(4, False), (20.5, True)])
def test_a_very_short_recovery_may_be_overlooked_and_a_longer_one_may_not(model, method, nanoseconds, ends_the_dip):
    """Two dips of 90 % of the shortest one with a good supply between them, for 0.2 or 1.05 % of the shortest time of the part."""
    part = PARTS[model]
    points, time = [[0.0, part.good], [1e-3, part.good]], 1e-3
    for length, volts in ((0.9 * part.shortest_dip, 0.95 * part.falling), (nanoseconds * 1e-9, 1.01 * part.rising),
                          (0.9 * part.shortest_dip, 0.95 * part.falling)):
        points += [[time + 1e-11, volts], [time + length, volts]]
        time += length
    design = _supervised(model, [(0.0, part.good)], duration_s=2e-3, step_s=5e-5, solver={"method": method})
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [*points, [time + 1e-11, part.good], [1.0, part.good]]
    assert bool(_resets(design)) is not ends_the_dip


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("visits", [1, 100])
@pytest.mark.parametrize(("volts", "share", "resets"), [(1.59, 0.98, False), (1.59, 1.02, True), (1.61, 1.5, False)])
def test_dips_of_the_supply_of_the_tps3808_count_like_those_of_sense(method, visits, volts, share, resets):
    """Its supply is invalid below 1.60 V and valid again above 1.65 V. Between the visits it stays between the two."""
    width, time = share * PARTS["tps3808g01"].shortest_dip / visits, 1e-3
    points = [[0.0, 3.3], [time, 3.3]]
    for _ in range(visits):
        points += [[time + 1e-10, volts], [time + width, volts], [time + width + 1e-10, 1.625], [time + 2 * width, 1.625]]
        time += 2 * width
    design = _supervised("tps3808g01", [(0.0, PARTS["tps3808g01"].good)], duration_s=2e-3, step_s=5e-4, solver={"method": method})
    supply = design["simulation_spec"]["testbenches"][0]["sources"][1]
    supply.update(kind="pwl", points=[*points, [time + 1e-7, 3.3], [1.0, 3.3]])
    assert bool(_resets(design)) is resets


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_dips_that_are_too_fast_to_follow_are_refused(model, method):
    """500 dips in 200 ns, where the part follows within 4 ns."""
    part = PARTS[model]
    levels = (0.95 * part.falling, 0.95 * part.falling, part.good, part.good)
    design = _supervised(model, [(0.0, part.good)], duration_s=2e-3, step_s=5e-5, solver={"method": method})
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [
        [0.0, part.good], *([1e-3 + 1e-10 * number, levels[number % 4]] for number in range(2000)), [1.0, part.good]]
    with pytest.raises(ValueError, match="UNDECIDED: U1: .* keeps crossing its threshold"):
        solve(design, {})


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize(("method", "reltol", "steps"), [("trap", 1e-3, 1000), ("gear", 1e-2, 10)])
def test_a_reset_that_browns_out_its_own_supply_repeats_after_the_whole_delay(model, method, reltol, steps):
    """RESET switches on a load that pulls the watched net 13 % below its threshold, so the load goes off again."""
    part = PARTS[model]
    design = _supervised(model, [(0.0, 0.5 * part.good), (1e-6, part.good)], duration_s=4.5 * part.delay, step_s=part.delay / steps,
                         solver={"method": method, "reltol": reltol})
    _feed_through(design, "10")
    _add(design, "R3", "resistor", (part.net, "DRAIN"), "33")
    _add(design, "Q1", "nmos", ("DRAIN", "RESET", "GND"), vto=1.0, kp=10.0)
    releases = [end for _, end in _resets(design)][:4]
    rounds = [later - earlier for earlier, later in pairwise([0.0, *releases])]
    assert rounds == pytest.approx([part.delay] * 4, rel=2e-3)


@requires_ngspice
@pytest.mark.parametrize(("supply", "released"), [(1.5, False), (1.7, True), (6.5, True)])
def test_tps3808_works_over_its_supply_range(supply, released):
    """Specified from 1.7 V. Below that, RESET stays low although SENSE is good (SBVS050N section 7.4.2)."""
    levels = [(0.0, 0.0), (1e-3, PARTS["tps3808g01"].good)]
    [(_, end)] = _resets(_supervised("tps3808g01", levels, supply=supply, duration_s=0.03, step_s=1e-4))
    assert end == (pytest.approx(21e-3, rel=2e-3) if released else math.inf)


@requires_ngspice
@pytest.mark.parametrize(("model", "delay"), [("tlv803ea29", 10.0), ("tps3808g01", 1.0)])
def test_the_longest_delay_ends(model, delay):
    levels = [(0.0, 0.0), (1e-3, PARTS[model].good)]
    design = _supervised(model, levels, parameters={"release_delay": delay}, duration_s=1.2 * delay, step_s=delay / 100)
    assert _resets(design)[-1][1] == pytest.approx(delay + 1e-3, rel=2e-3)


@requires_ngspice
@pytest.mark.parametrize("model", PARTS)
@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("good", [False, True])
def test_a_run_starts_with_the_reset_that_its_voltages_leave(model, declared, good):
    """With settled delays, also when `initial_v` declares the voltage of the watched net."""
    part = PARTS[model]
    volts = part.good if good else 0.9 * part.falling
    design = _supervised(model, [(0.0, volts)], duration_s=1e-3, step_s=1e-5)
    if declared:
        _feed_through(design, "10")
        _add(design, "C1", "capacitor", (part.net, "GND"), "100u")
        design["simulation_spec"]["testbenches"][0]["initial_v"] = {part.net: volts}
    assert _resets(design) == ([] if good else [(0.0, math.inf)])


@requires_ngspice
def test_first_versions_have_the_faults_that_their_reports_name():
    """The report tells owners of saved designs about them. Without these faults that text would be wrong."""
    first_release, beyond = [(0.0, 0.0), (1e-3, 3.3)], []
    for pull, step in product(("22k", "47k", "100k"), (1e-3, 5e-4, 2e-4)):  # How far it runs in one of them is chance.
        _, supply, reset = _samples(_supervised("tlv803ea29", first_release, version="1", pull=pull, duration_s=0.3, step_s=step))
        beyond += [max(volts - rail, -volts) for rail, volts in zip(supply, reset, strict=True)]
    assert max(beyond) > 5
    for model, width, stated in (("tlv803ea29", 15e-6, 27e-3), ("tps3808g01", 10e-6, 7e-3)):
        delay = PARTS[model].delay
        [(_, released)] = _resets(_supervised(model, _dip(model, width), version="1", duration_s=1.2 * delay, step_s=delay / 2000))
        assert released - 1e-3 - width < stated < delay, model
    levels = [(0.0, 0.0), (1e-3, PARTS["tps3808g01"].good)]
    assert _resets(_supervised("tps3808g01", levels, supply=1.8, version="1", duration_s=0.2, step_s=1e-4)) == [(0.0, math.inf)]


@pytest.mark.parametrize("model", PARTS)
def test_a_pinned_first_version_is_reported(model):
    saved, current = (inspect_design(_supervised(model, _dip(model, 1e-3), version=version, duration_s=2e-3, step_s=1e-4))["diagnostics"]
                      for version in ("1", None))
    [warning] = [item for item in saved if item["code"] == "KNOWN_FAULT"]
    assert warning["message"].startswith(f"U1: {model} version 1: ") and warning["message"].endswith(" Version 2 cures it.")
    assert not any(item["code"] == "KNOWN_FAULT" for item in current)


@pytest.mark.parametrize(("model", "parameters", "message"), [
    ("tlv803ea29", {"assertion_delay": 1e-2, "release_delay": 1e-5}, "a release_delay of 1e-05 s would end before RESET has fallen"),
    ("tlv803ea29", {"glitch_immunity": 1.5e-7}, "glitch_immunity of 1.5e-07 s is below 1e-06 s"),
    ("tps3808g01", {"assertion_delay": 1.5e-7}, "assertion_delay of 1.5e-07 s is below 1e-06 s"),
])
def test_times_that_cannot_be_followed_are_refused_by_name(model, parameters, message):
    design = _supervised(model, _dip(model, 1e-3), parameters=parameters, duration_s=2e-3, step_s=1e-4)
    with pytest.raises(ValueError, match=f"U1: {message}"):
        solve(design, {})


def test_a_dip_cannot_be_noticed_after_the_output_has_changed():
    supervisor.validate({"glitch_immunity": 10e-6, "assertion_delay": 30e-6})
    with pytest.raises(ValueError, match="assertion_delay"):
        supervisor.validate({"glitch_immunity": 50e-6, "assertion_delay": 30e-6})


@requires_ngspice
def test_a_recovered_dip_leaves_no_charge_in_the_band():
    """A 30 ns dip, a full recovery, then a slow return into the band before the next dip."""
    design = _supervised("tps3808g01", [(0, 0.43)], pull="10k", duration_s=230.2e-6, step_s=80e-6, solver={"method": "trap"})
    points_us = [(0, 0.43), (1, 0.43), (1.01, 0.4), (1.04, 0.4), (1.05, 0.408), (20, 0.408),
                 (20.2, 0.43), (180.2, 0.408), (185.2, 0.408), (186.2, 0.38), (230.2, 0.38)]
    design["simulation_spec"]["testbenches"][0]["sources"][0]["points"] = [[us * 1e-6, v] for us, v in points_us]
    # Integrating the 1 us ramp from the falling threshold to 380 mV, then the constant plateau, gives
    # 202.733 to 203.269 us including ±0.05 % on the threshold and ±1 % on the 20 us notice time.
    [(asserted, _)] = _resets(design)
    assert 202.73e-6 <= asserted <= 203.27e-6


@requires_ngspice
def test_a_single_curved_dip_counts_its_full_depth():
    """One valley of SENSE, with no corner to tell the solver where its bottom is."""
    period = 1 / 62_400
    design = _supervised("tps3808g01", [(0, 0.5)], pull="10k", duration_s=period, step_s=period / 4, solver={"method": "gear"})
    bench = design["simulation_spec"]["testbenches"][0]
    bench["sources"][0] = {"id": "watched", "kind": "sine", "net": "SENSE", "value": 0.5, "amplitude": 0.257, "frequency_hz": 62_400}
    bench["probes"].append({"id": "sense", "kind": "voltage", "net": "SENSE"})
    wave = solve(design, {}).wave
    supply, reset, sense = (trace["values"] for trace in wave["traces"])
    # Integrate the overdrive law between accepted samples at the lowest possible threshold. Clip each
    # crossing to its time below threshold; a linear overdrive raised to 0.85 has a 1.85-power integral.
    falling = 0.405 * 0.9995
    dose = 0.0
    for (start, a), (end, b) in pairwise(zip(wave["x"], sense, strict=True)):
        if min(a, b) >= falling:
            continue
        duration = end - start
        if max(a, b) > falling:
            duration *= (falling - min(a, b)) / abs(a - b)
        x, y = ((max(1 - v / falling, 0) + 0.015) / 0.065 for v in (a, b))
        dose += duration * ((y**1.85 - x**1.85) / (1.85 * (y - x)) if x != y else x**0.85)
    assert dose > 20e-6 * 1.01
    assert reset[-1] < 0.5 * supply[-1]
