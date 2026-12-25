"""The PhotoMOS relay on real ngspice, judged by its declared currents and delays on the solver's own samples."""

import hashlib
import math
import re
import shutil
import subprocess
from itertools import pairwise

import pytest

from tracecad.sim import models
from tracecad.sim.connectivity import Element
from tracecad.sim.devices import photomos, versions
from tracecad.sim.service import inspect_design, solve

requires_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
SPREAD = {"operate_current": 3e-3, "release_current": 0.4e-3}  # Guaranteed limits, Panasonic ASCTB136E page 3.
TYPICAL = photomos.DEFAULTS


def test_photomos_contract_and_validation():
    assert photomos.TERMINALS == ("anode", "cathode", "a", "b")
    photomos.validate(photomos.DEFAULTS)
    with pytest.raises(ValueError):
        photomos.validate({**photomos.DEFAULTS, "on_resistance": -1})
    part = Element("K", "aqy212sx", ("in", "0", "out", "0"), photomos.DEFAULTS, {})
    assert any("vledz3" in line for line in photomos.emit(part, 3, None))


def test_first_version_keeps_its_text():
    """Saved designs pin it, so neither its manifest nor its circuit may change."""
    released = models._released("aqy212sx", versions("aqy212sx")["1"]["digest"])
    assert released["digest"] == "c714e161aa5237e7247484d66037fc5a05e2c4a4286bc20f46a6a250b373a32c"
    part = Element("K", "aqy212sx", ("1", "0", "2", "0"), released["parameters"], released)
    text = "\n".join(line for fault in (None, *photomos.FAULTS) for line in photomos.emit(part, 7, fault))
    assert hashlib.sha256(text.encode()).hexdigest() == "86ec4bf522b4bf5763f45b66ac8e7178a6fba89b779f9cd6b72a6383d6004e6f"


@pytest.mark.parametrize("version", ["1", "2"])
@pytest.mark.parametrize(("fault", "closed"), [
    (None, True), ("led_open", False), ("contact_open", False), ("contact_short", True),
])
def test_real_ngspice_contact_and_faults(tmp_path, version, fault, closed):
    if not shutil.which("ngspice"):
        pytest.skip("ngspice unavailable")
    part = Element("K", "aqy212sx", ("drive", "0", "out", "0"), photomos.DEFAULTS, {"version": version})
    output = tmp_path / "result.txt"
    deck = "\n".join([
        "photomos test", *photomos.emit(part, 0, fault),
        "vdrive source 0 3.3", "rdrive source drive 430", "vload out 0 1",
        ".control", "op", f"wrdata {output} i(vcontactz0)", "quit", ".endc", ".end",
    ])
    path = tmp_path / "test.cir"
    path.write_text(deck)
    result = subprocess.run(["ngspice", "-b", str(path)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    current = float(output.read_text().split()[-1])
    assert (current > 0.1) is closed


def _relay(source: dict, parts: dict | None = None, *, version: str | None = None, thresholds: dict | None = None,
           series: str = "1k", cathode: str = "GND", **bench) -> dict:
    """The LED behind a resistor on net DRIVE, and the contact in a 24 V loop of 1 kohm."""
    digest = versions("aqy212sx")[version].get("digest") if version else None
    manifest = (models._released("aqy212sx", digest) if digest else None) or models.inspect("aqy212sx")
    nets = {"anode": "LED", "cathode": cathode, "a": "LOOP", "b": "GND"}
    ends = {"p": "1", "n": "2"}
    components = [
        {"ref": "K1", "mpn": manifest["mpn"], "footprint": manifest["footprint"],
         "pins": {pad: nets[name] for name, pad in manifest["pin_map"].items()}},
        {"ref": "R1", "value": series, "pins": {"1": "DRIVE", "2": "LED"}},
        {"ref": "R2", "value": "1k", "pins": {"1": "PANEL", "2": "LOOP"}},
    ]
    bindings = {"K1": {"model": "aqy212sx", "pin_map": manifest["pin_map"], "digest": manifest["digest"], "parameters": thresholds or {}},
                "R1": {"model": "resistor", "pin_map": ends}, "R2": {"model": "resistor", "pin_map": ends}}
    for ref, (component, binding) in (parts or {}).items():
        components.append({"ref": ref, **component})
        bindings[ref] = binding
    return {"name": "relay-drive", "components": components, "simulation_spec": {
        "version": 1, "ground": "GND", "bindings": bindings, "testbenches": [{
            "id": "b", "analysis": "tran", "duration_s": 5e-3, "step_s": 5e-5,
            "sources": [source, {"id": "panel", "net": "PANEL", "kind": "dc", "value": 24.0}],
            "probes": [{"id": "led", "kind": "device_current", "ref": "K1", "observable": "led"},
                       {"id": "contact", "kind": "device_current", "ref": "K1", "observable": "contact"}], **bench}]}}


def _steps(*points: tuple[float, float]) -> dict:
    """A source that moves to each level within 100 ns."""
    corners = [[0.0, points[0][1]]]
    for time, level in points[1:]:
        corners += [[time, corners[-1][1]], [time + 1e-7, level]]
    return {"id": "drive", "net": "DRIVE", "kind": "pwl", "value": points[0][1], "points": [*corners, [1.0, corners[-1][1]]]}


def _samples(design: dict) -> tuple[list[float], list[float], list[bool]]:
    wave = solve(design, {}).wave
    led, contact = (trace["values"] for trace in wave["traces"])
    return wave["x"], led, [current > 1e-3 for current in contact]


def _changes(times: list[float], closed: list[bool]) -> list[tuple[float, float]]:
    """The samples before and after every change of the contact."""
    return [span for span, (before, after) in zip(pairwise(times), pairwise(closed), strict=True) if after != before]


def _wire_contact(design: dict, **nets: str) -> dict:
    """The same design with the sides a and b of the contact on other nets."""
    contact = next(part for part in design["components"] if part["ref"] == "K1")
    pads = models.inspect("aqy212sx")["pin_map"]
    contact["pins"] |= {pads[side]: net for side, net in nets.items()}
    return design


def _to_ground(model: str, value: str, net: str) -> tuple[dict, dict]:
    """A resistor or capacitor from a net to ground."""
    return {"value": value, "pins": {"1": net, "2": "GND"}}, {"model": model, "pin_map": {"p": "1", "n": "2"}}


NMOS = ({"value": "nmos", "pins": {"1": "CATHODE", "2": "GATE", "3": "GND"}},
        {"model": "nmos", "pin_map": {"d": "1", "g": "2", "s": "3"}, "parameters": {"vto": 1.0, "kp": 0.3}})
NPN = ({"value": "npn", "pins": {"1": "CATHODE", "2": "BASE", "3": "GND"}},
       {"model": "npn", "pin_map": {"c": "1", "b": "2", "e": "3"}})
BASE_RESISTOR = ({"value": "4.7k", "pins": {"1": "GATE", "2": "BASE"}}, {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})
GATE_LEAK = ({"value": "100k", "pins": {"1": "GATE", "2": "GND"}}, {"model": "resistor", "pin_map": {"p": "1", "n": "2"}})
DRIVERS = {"nmos": {"Q1": NMOS, "R3": GATE_LEAK}, "npn": {"Q1": NPN, "R3": GATE_LEAK, "R4": BASE_RESISTOR}}


SETTINGS = [(method, reltol, step) for method in ("trap", "gear") for reltol in (1e-2, 1e-3, 1e-7) for step in (1e-5, 1e-3)]


def _volts(current: float) -> float:
    """What drives this current through the LED behind 1 megohm."""
    return current * 1e6 + 1.5 * 0.025865 * math.log(current / 1e-15 + 1)


def _switched(driver: str, series: str, thresholds: dict, step: float = 5e-5, version: str | None = None, **bench) -> dict:
    """A transistor connects the LED to a constant 3.3 V at 1 ms, so the resistor alone sets the current."""
    supply = {"id": "drive", "net": "DRIVE", "kind": "dc", "value": 3.3}
    design = _relay(supply, DRIVERS[driver], series=series, thresholds=thresholds, cathode="CATHODE", version=version, step_s=step, **bench)
    design["simulation_spec"]["testbenches"][0]["sources"].append({**_steps((0, 0.0), (1e-3, 3.3)), "id": "gate", "net": "GATE"})
    return design


@requires_ngspice
@pytest.mark.parametrize("step", [1e-6, 5e-5])
@pytest.mark.parametrize(("driver", "series", "thresholds"), [
    ("nmos", "1k", SPREAD), ("nmos", "4.7k", SPREAD), ("npn", "2.2k", SPREAD), ("nmos", "2.5k", {}), ("npn", "2.45k", {}),
])
def test_contact_stays_open_below_the_operate_current(driver, series, thresholds, step):
    """The first version closed in all of these: an iterate of the solver had passed the operate current, no sample had."""
    _, led, closed = _samples(_switched(driver, series, thresholds, step))
    limits = {**TYPICAL, **thresholds}
    assert limits["release_current"] < led[-1] <= max(led) < limits["operate_current"]
    assert not any(closed)


@requires_ngspice
def test_first_version_closed_without_its_operate_current():
    """The fault that the report tells owners of saved designs about. Without it that sentence would be wrong."""
    _, led, closed = _samples(_switched("nmos", "1k", SPREAD, version="1"))
    assert max(led) < SPREAD["operate_current"] and closed[-1]


@requires_ngspice
@pytest.mark.parametrize("step", [1e-5, 1e-3])
@pytest.mark.parametrize(("method", "reltol"), [("trap", 1e-2), ("trap", 1e-7), ("gear", 1e-3), ("gear", 1e-7)])
def test_contact_follows_its_declared_delays(method, reltol, step):
    """Held closed in the band, open 0.08 ms after the release current, closed 0.65 ms after the operate current."""
    source = _steps((0, 9.0), (1e-3, 2.9), (2e-3, 1.3), (3e-3, 9.0))
    times, led, closed = _samples(_relay(source, thresholds=SPREAD, step_s=step, solver={"method": method, "reltol": reltol}))
    held = [current for time, current in zip(times, led, strict=True) if 1.1e-3 < time < 1.9e-3]
    assert not held or SPREAD["release_current"] < min(held) <= max(held) < SPREAD["operate_current"]
    (_, opened), (_, reclosed) = _changes(times, closed)
    assert opened - 2e-3 == pytest.approx(TYPICAL["turn_off_time"], rel=1e-2)
    assert reclosed - 3e-3 == pytest.approx(TYPICAL["turn_on_time"], rel=1e-2)


@requires_ngspice
@pytest.mark.parametrize(("method", "reltol", "step"), SETTINGS)
def test_contact_knows_its_currents_within_0_05_percent(method, reltol, step):
    """Just below and just above the operate current, then just above and just below the release current."""
    operate, release = TYPICAL["operate_current"], TYPICAL["release_current"]
    levels = [(0, 0.0), (1e-3, 0.9995 * operate), (3e-3, 1.0005 * operate), (5e-3, 1.0005 * release), (7e-3, 0.9995 * release)]
    source = _steps(*((time, _volts(current)) for time, current in levels))
    times, _, closed = _samples(_relay(source, series="1000k", duration_s=9e-3, step_s=step, solver={"method": method, "reltol": reltol}))
    (_, on), (_, off) = _changes(times, closed)
    assert on - 3e-3 == pytest.approx(TYPICAL["turn_on_time"], rel=1e-2)
    assert off - 7e-3 == pytest.approx(TYPICAL["turn_off_time"], rel=1e-2)


@requires_ngspice
@pytest.mark.parametrize(("share", "of_the_turn_off_time"), [(1.2, 0.2), (1.6, 0.6), (2.0, 1.0), (3.0, 1.0)])
def test_a_contact_that_has_not_been_closed_for_long_opens_sooner(share, of_the_turn_off_time):
    """After this share of the turn-on time the charge has not reached its end yet, or just has."""
    until = 1e-3 + share * TYPICAL["turn_on_time"]
    times, _, closed = _samples(_relay(_steps((0, 0.0), (1e-3, 5.0), (until, 0.0)), step_s=1e-5))
    _, (_, off) = _changes(times, closed)
    assert (off - until) / TYPICAL["turn_off_time"] == pytest.approx(of_the_turn_off_time, abs=0.01)


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_contact_that_takes_the_current_of_its_own_led_chatters_beside_a_capacitor(method):
    """The capacitor holds the voltage at the LED up for a while. How fast the contact chatters depends on the settings."""
    design = _relay(_steps((0, 0.0), (1e-3, 9.0)), {"C1": _to_ground("capacitor", "10u", "LED")},
                    duration_s=5e-3, step_s=1e-5, solver={"method": method})
    times, _, closed = _samples(_wire_contact(design, a="LED"))
    assert len(_changes(times, closed)) > 10


@requires_ngspice
@pytest.mark.parametrize("step", [1e-6, 1e-4])
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_a_contact_that_takes_the_current_of_its_own_led_rests_partly_closed(method, step):
    """It leaves the LED what keeps the charge where it is, a current between the two limits, and takes the rest."""
    design = _relay(_steps((0, 0.0), (1e-3, 9.0)), duration_s=5e-3, step_s=step, solver={"method": method})
    wave = solve(_wire_contact(design, a="LED"), {}).wave
    led, contact = (trace["values"][-1] for trace in wave["traces"])
    assert TYPICAL["release_current"] <= led <= TYPICAL["operate_current"] * 1.0005
    assert led + contact == pytest.approx(7.93e-3, rel=0.01)


@requires_ngspice
@pytest.mark.parametrize(("method", "reltol", "farads"), [
    ("gear", 1e-5, "1n"), ("gear", 1e-5, "10n"), ("trap", 1e-6, "1n"), ("trap", 1e-7, "100n"), ("gear", 1e-7, "1u")])
def test_a_contact_closes_into_an_empty_capacitor(method, reltol, farads):
    """With a contact that conducts at once, all five runs stopped at the moment of closing."""
    parts = {"C1": _to_ground("capacitor", farads, "OUT"), "R3": _to_ground("resistor", "100", "OUT")}
    design = _relay(_steps((0, 0.0), (1e-3, 9.0), (3e-3, 0.0)), parts, solver={"method": method, "reltol": reltol})
    times, _, closed = _samples(_wire_contact(design, a="PANEL", b="OUT"))
    (_, closes), (_, opens) = _changes(times, closed)
    assert closes - 1e-3 == pytest.approx(TYPICAL["turn_on_time"], rel=0.01)
    assert opens - 3e-3 == pytest.approx(TYPICAL["turn_off_time"], rel=0.01)


@requires_ngspice
@pytest.mark.parametrize(("a", "b", "sign"), [("LOOP", "GND", 1), ("GND", "LOOP", -1)])
def test_the_contact_conducts_both_ways_with_its_resistance(a, b, sign):
    wave = solve(_wire_contact(_relay(_steps((0, 0.0), (1e-3, 9.0))), a=a, b=b), {}).wave
    assert wave["traces"][1]["values"][-1] == pytest.approx(sign * 24 / (1000 + TYPICAL["on_resistance"]), rel=1e-6)


def test_no_source_lies_in_the_path_of_the_contact():
    """Beside a large capacitor its current would be little more than rounding, and on amd64 some runs stood still."""
    part = Element("K1", "aqy212sx", ("anode", "cathode", "a", "b"), TYPICAL, {"version": "2"})
    sources = [line.split()[1:3] for line in photomos.emit(part, 0, None) if line.startswith("v")]
    assert sources and not any({"a", "b"} & set(nodes) for nodes in sources)



@requires_ngspice
@pytest.mark.parametrize("step", [5e-6, 5e-4])
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("until", "closes"), [(1.1e-3, False), (1.2e-3, True)])
def test_a_ramp_into_the_band_closes_only_after_the_turn_on_time(method, step, until, closes):
    """Above the operate current from 0.49 ms on, for 0.61 or 0.71 ms, then between the two currents."""
    points = [[0.0, 0.0], [1e-3, 4.0], [until, 4.0], [until + 1e-8, 1.945], [1.0, 1.945]]
    source = {"id": "drive", "net": "DRIVE", "kind": "pwl", "value": 0.0, "points": points}
    _, led, closed = _samples(_relay(source, step_s=step, solver={"method": method}))
    assert TYPICAL["release_current"] < led[-1] < TYPICAL["operate_current"]
    assert closed[-1] is closes and any(closed) is closes


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize(("pulses", "width"), [(1000, 2.5e-8), (400, 2e-7), (40, 2e-6)])
@pytest.mark.parametrize(("share", "closes"), [(0.95, False), (1.05, True)])
def test_many_short_pulses_add_up(method, pulses, width, share, closes):
    """95 or 105 % of the turn-on time above the operate current, at the end in pulses with a current between the limits after each."""
    time = 1e-3 + share * TYPICAL["turn_on_time"] - pulses * width
    points = [[0.0, 0.0], [1e-3, 0.0], [1e-3 + 1e-9, 5.0], [time, 5.0], [time + 1e-9, 1.945]]
    for _ in range(pulses):
        time += 3 * width
        points += [[time, 1.945], [time + 1e-10, 5.0], [time + width, 5.0], [time + width + 1e-10, 1.945]]
    source = {"id": "drive", "net": "DRIVE", "kind": "pwl", "value": 0.0, "points": [*points, [1.0, 1.945]]}
    _, _, closed = _samples(_relay(source, duration_s=time + 1e-4, step_s=5e-4, solver={"method": method}))
    assert closed[-1] is closes


@requires_ngspice
def test_a_run_that_does_not_decide_is_refused():
    """The trapezoidal rule makes the current of this small network jump to and fro around the operate current at every step."""
    def run(method: str) -> list[bool]:
        capacitor = ({"value": "10p", "pins": {"1": "LED", "2": "GND"}}, {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}})
        source = _steps((0, 0.0), (1e-3, 1.969))  # 0.9003 mA
        return _samples(_relay(source, {"C1": capacitor}, step_s=5e-4, solver={"method": method}))[2]

    assert run("gear")[-1] is True
    with pytest.raises(ValueError, match="UNDECIDED: K1: the LED current .* the method gear or a smaller max_step_s helps"):
        run("trap")


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_pulses_that_are_too_fast_to_follow_are_refused(method):
    """200 pulses of 10 ns around the operate current, where the part follows within 160 ns."""
    corners = [[1e-3 + 1e-8 * number, 5.0 * (number // 2 % 2)] for number in range(800)]
    source = {"id": "drive", "net": "DRIVE", "kind": "pwl", "value": 0.0, "points": [[0.0, 0.0], *corners, [1.0, 0.0]]}
    with pytest.raises(ValueError, match="UNDECIDED: K1: the LED current keeps crossing its threshold"):
        solve(_relay(source, duration_s=2e-3, solver={"method": method}), {})


@requires_ngspice
@pytest.mark.parametrize("method", ["trap", "gear"])
def test_short_steps_make_many_short_pulses_count(method):
    """185 pulses with uneven edges below the release current, together 3 % more than the turn-off time. Every crossing loses
    up to 15 ns at the default steps, so there the contact stays closed. With steps of an eighth of the shortest stay it opens."""
    points, time = [[0.0, 5.0], [1e-6, 5.0], [1.01e-6, 1.945]], 1.01e-6
    for _ in range(185):
        for length, volts in ((9e-8, 1.945), (3.3e-7, 0.0), (1.5e-8, 0.0), (1.08e-7, 1.945)):
            time += length
            points.append([time, volts])
    source = {"id": "drive", "net": "DRIVE", "kind": "pwl", "value": 5.0, "points": [*points, [1.0, 1.945]]}
    _, _, closed = _samples(_relay(source, duration_s=time + 1e-5, step_s=1e-6, solver={"method": method, "max_step_s": 1.2e-8}))
    assert closed[0] and not closed[-1]


@pytest.mark.parametrize(("name", "seconds"), [("turn_on_time", 1e12), ("turn_off_time", 1e-7)])
def test_times_that_no_such_relay_has_are_refused_by_name(name, seconds):
    with pytest.raises(ValueError, match=re.escape(f"K1: {name} of {seconds:g} s is outside 1 us to 1 s")):
        solve(_relay(_steps((0, 0.0)), thresholds={name: seconds}), {})


@requires_ngspice
def test_short_pulses_change_nothing():
    """0.6 ms of LED current do not close the contact, also when a holding current follows; 0.07 ms without do not open it."""
    late, _, closed = _samples(_relay(_steps((0, 0.0), (1e-3, 9.0), (1.6e-3, 2.9)), thresholds=SPREAD))
    assert late[-1] == pytest.approx(5e-3) and not any(closed)
    _, _, closed = _samples(_relay(_steps((0, 9.0), (2e-3, 0.0), (2.07e-3, 9.0)), thresholds=SPREAD))
    assert all(closed)


@requires_ngspice
def test_contact_starts_as_the_led_leaves_it():
    """Settled for the current at time zero. A current between the limits does not show that the relay ever operated."""
    for volts, expected in ((9.0, True), (2.9, False), (0.0, False)):
        for thresholds in (SPREAD, {**SPREAD, "turn_on_time": 1.0}):
            _, _, closed = _samples(_relay(_steps((0, volts), (4e-3, volts)), thresholds=thresholds))
            assert set(closed) == {expected}, (volts, thresholds)


def test_a_pinned_first_version_is_reported():
    saved, current = (inspect_design(_relay(_steps((0, 0.0), (1e-3, 3.3)), version=version))["diagnostics"] for version in ("1", None))
    [warning] = [item for item in saved if item["code"] == "KNOWN_FAULT"]
    assert warning["message"].startswith("K1: aqy212sx version 1: ") and warning["message"].endswith(" Version 2 cures it.")
    assert not any(item["code"] == "KNOWN_FAULT" for item in current)
