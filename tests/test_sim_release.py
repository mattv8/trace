"""Package runs with the real solver: an example with a case that fails on purpose, and a packaged part at its limits."""

import shutil

import pytest

from tracecad import engineering
from tracecad.cli import example
from tracecad.engine import Design
from tracecad.sim import models, qualification

pytestmark = pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")


def stored(design):
    return Design.model_validate(design).model_dump(mode="json", exclude_none=True)


def test_the_amplifier_reports_its_saturated_case_and_nothing_else():
    design = stored(example("amplifier"))
    report = qualification.qualify(design, "revision")
    assert {f"{run['settings']['bench']}/{run['settings']['corner']}": run["passed"] for run in report["runs"]} == {
        "operating-point/nominal": True, "operating-point/saturation": False, "frequency-response/nominal": True}
    assert all(run["engine"] == "ngspice" and run["status"] == "simulated" for run in report["runs"])
    assert report["open"] and all(entry["failed"] and entry["names"] == ["saturation"] for entry in report["open"])
    assert not any(finding["code"] == "no_validation_profile" for finding in engineering.validate(design))


def supervised_board(limits):
    """A TPS389001DSER that holds EN low while a 3.3 V rail dips."""
    supervisor = models.inspect("tps389001dser")
    nets = {"sense": "SENSE", "gnd": "GND", "mr": "RAIL", "vdd": "RAIL", "ct": "CT", "reset": "EN"}
    passives = {"R1": ("resistor", "170k", "RAIL", "SENSE"), "R2": ("resistor", "100k", "SENSE", "GND"),
                "R3": ("resistor", "47k", "RAIL", "EN"), "C1": ("capacitor", "4.7nF", "CT", "GND")}
    components = [{"ref": "U7", "value": "supervisor", "mpn": supervisor["mpn"], "footprint": supervisor["footprint"],
                   "pins": {pad: nets[terminal] for terminal, pad in supervisor["pin_map"].items()}}]
    components += [{"ref": ref, "value": value, "footprint": "Resistor_SMD:R_0603_1608Metric", "pins": {"1": first, "2": second}}
                   for ref, (_, value, first, second) in passives.items()]
    bindings = {"U7": {"model": supervisor["id"], "pin_map": supervisor["pin_map"], "operating_limits": limits}}
    bindings |= {ref: {"model": kind, "pin_map": {"p": "1", "n": "2"}} for ref, (kind, *_) in passives.items()}
    dip = [[0, 3.3], [0.002, 3.3], [0.004, 2.6], [0.006, 2.6], [0.007, 3.3], [0.02, 3.3]]
    bench = {"id": "dip", "analysis": "tran", "duration_s": 0.02, "step_s": 2e-5,
             "sources": [{"id": "rail", "net": "RAIL", "kind": "pwl", "value": 3.3, "points": dip}],
             "probes": [{"id": "rail", "kind": "voltage", "net": "RAIL"}, {"id": "en", "kind": "voltage", "net": "EN"}],
             "assertions": [{"id": "overlap", "requirement": "reset", "probe": "rail", "metric": "below_while_enabled", "threshold": 3.0,
                             "reference": "en", "reference_threshold": 0.6, "maximum": 0.001}]}
    return {"name": "supervised", "layers": 2, "width": 40, "height": 20,
            "components": [{**item, "x": 5 + 5 * index, "y": 5} for index, item in enumerate(components)],
            "simulation_spec": {"version": 1, "ground": "GND", "bindings": bindings, "testbenches": [bench],
                                "requirements": {"reset": "EN may be high for 1 ms at most while the rail is below 3 V"}}}


def test_a_packaged_part_gives_results_only_while_every_run_keeps_its_operating_limits():
    def report(limits):
        return qualification.qualify(stored(supervised_board(limits)), "revision")

    packaged = {"message": "1 part model comes from a datasheet. Nobody compared it with the real part.",
                "names": ["U7 tps389001dser"], "failed": False}
    held = {"vdd-gnd": [-0.3, 3.6], "sense-gnd": [-0.3, 1.6], "reset-gnd": [-0.3, 3.6], "sink": [-1e-6, 1e-3], "temperature_c": [20, 30]}
    kept = report(held)
    assert [run["passed"] for run in kept["runs"]] == [True] and kept["open"] == [packaged]

    left = report(held | {"vdd-gnd": [2.8, 3.6]})  # The rail dips to 2.6 V.
    assert left["open"] == [
        {"message": "1 case gave no result: OPERATING_LIMITS: U7: the voltage vdd-gnd leaves its operating limits, 2.8 to 3.6 V. "
                    "The model is not characterized beyond them.", "names": ["dip/nominal"], "failed": True}, packaged]
