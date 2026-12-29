"""SC-70 supervisor identity and transient behavior."""

import hashlib
import shutil
import subprocess
from dataclasses import replace

import pytest

from tracecad.sim import models
from tracecad.sim.connectivity import Element
from tracecad.sim.devices import supervisor, tlv803ea29dckr, versions

NAME = "tlv803ea29dckr"


def test_catalog_finds_and_describes_sc70_supervisor():
    for query in ("DCKR", "TLV803"):
        assert NAME in {model["id"] for model in models.search(query)}
    model = models.inspect(NAME)
    assert model["mpn"] == "TLV803EA29DCKR"
    assert model["footprint"] == "Package_TO_SOT_SMD:SOT-323_SC-70"
    assert model["pin_map"] == {"gnd": "1", "reset": "2", "vdd": "3"}
    assert model["verified"] is False
    assert model["qualification_eligible"] is False
    assert model["digest"] == "ed1a411cb8c8e240b816917636613cdf29d8aa0d8783e6a236079c1205ddeccb"
    assert versions(NAME)["1"]["named_in_results"] is True
    assert model["characterization"]["facts"]["threshold"]["typ"] == pytest.approx(2.93, abs=0)


def test_strict_package_binding():
    model = models.inspect(NAME)
    component = {"mpn": model["mpn"], "footprint": model["footprint"],
                 "pins": {"1": "GND", "2": "RESET", "3": "VDD"}}
    binding = {"model": NAME, "pin_map": model["pin_map"], "digest": model["digest"]}
    assert models.resolve(component, binding)["digest"] == model["digest"]
    for mpn in ("TLV803EA29DBZR", "TLV803ER29DCKR", "TLV809EA29DCKR"):
        with pytest.raises(ValueError):
            models.resolve({**component, "mpn": mpn}, binding)
    with pytest.raises(ValueError):
        models.resolve({**component, "footprint": "Package_TO_SOT_SMD:SOT-23"}, binding)
    with pytest.raises(ValueError):
        models.resolve(component, {**binding, "pin_map": {"gnd": "1", "reset": "3", "vdd": "2"}})
    with pytest.raises(ValueError):
        models.resolve(component, {**binding, "model": "tlv803ea29"})
    with pytest.raises(ValueError):
        models.resolve(component, {**binding, "digest": versions("tlv803ea29")["2"]["digest"]})


def test_emitter_and_guards_use_current_supervisor_not_legacy():
    part = Element("U1", NAME, ("0", "reset", "supply"), {}, models.inspect(NAME))
    current = replace(part, manifest={**part.manifest, "version": "2"})
    assert tlv803ea29dckr.emit(part, 7, None) == supervisor.emit(current, 7, None)
    assert tlv803ea29dckr.guards(part, 7) == supervisor.guards(current, 7)
    assert tlv803ea29dckr.guards(part, 7)
    with pytest.raises(ValueError):
        tlv803ea29dckr.emit(replace(part, parameters={"glitch_immunity": 1e-7}), 0, None)


def test_released_dbzr_manifests_and_legacy_deck_unchanged():
    assert versions("tlv803ea29")["1"]["digest"] == "600c8dd46791c81b7ba93b696a5b2e2885f4e668b9f1bd0469e2ac5c93960265"
    assert models.inspect("tlv803ea29")["digest"] == "78b50d42cefd8799484e8836a5321c1e8fab50861823b07313e37e9968164b7e"
    old = models._released("tlv803ea29", versions("tlv803ea29")["1"]["digest"])
    part = Element("U1", "tlv803ea29", ("5", "2", "3"), old["parameters"], old)
    assert hashlib.sha256("\n".join(supervisor.emit(part, 7, None)).encode()).hexdigest() == (
        "ebdc1ad1bf5bb5397b218895279d7859eecf89955a3eeb16da98362a8f5a09c3"
    )


def _check_waveform(samples):
    def at(time):
        return min(samples, key=lambda sample: abs(sample[0] - time))[1]

    assert all(voltage < 0.1 for time, voltage in samples if 0.001 <= time <= 0.198)
    for time in (0.01, 0.05, 0.1, 0.19):
        assert at(time) < 0.1
    assert at(0.21) == pytest.approx(3.3 * (1 - 2.718281828459045 ** -1), rel=0.08, abs=0)
    assert at(0.25) > 3.2
    assert at(0.300002) > 3.1
    assert at(0.31) > 3.2
    assert at(0.321) < 0.1
    for time in (0.33, 0.4, 0.51, 0.519):
        assert at(time) < 0.1
    assert all(voltage < 0.1 for time, voltage in samples if 0.325 <= time <= 0.519)
    assert at(0.53) > 1.5
    assert at(0.57) > 3.2
    first = next(time for time, voltage in samples if time > 0.1 and voltage > 1.65)
    second = next(time for time, voltage in samples if time > 0.325 and voltage > 1.65)
    assert first == pytest.approx(0.2 + 0.01 * 0.693, rel=0.01, abs=0)
    assert second == pytest.approx(0.321001 + 0.2 + 0.01 * 0.693, rel=0.005, abs=0)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
@pytest.mark.parametrize("method", ["trap", "gear"])
@pytest.mark.parametrize("reltol", [None, 1e-5])
def test_sc70_rc_transient(tmp_path, method, reltol):
    part = Element("U1", NAME, ("0", "reset", "supply"), {}, models.inspect(NAME))
    options = f".options method={method}" + (f" reltol={reltol}" if reltol else "")
    deck = [
        "SC70 supervisor RC transient", options, *tlv803ea29dckr.emit(part, 0, None),
        ("Vdd supply 0 PWL(0 0 1u 3.3 0.3 3.3 0.300001 2.5 0.300003 2.5 "
         "0.300004 3.3 0.32 3.3 0.320001 2.5 0.321 2.5 0.321001 3.3 0.58 3.3)"),
        "Rpull supply reset 10k", "Creset reset 0 1u",
        ".control", "tran 10u 0.58", "wrdata result.txt v(reset)", "quit", ".endc", ".end",
    ]
    (tmp_path / "test.cir").write_text("\n".join(deck))
    result = subprocess.run(["ngspice", "-b", "test.cir"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "error" not in (result.stdout + result.stderr).lower()
    samples = [tuple(map(float, line.split())) for line in (tmp_path / "result.txt").read_text().splitlines()]
    _check_waveform(samples)
    with pytest.raises(AssertionError):
        _check_waveform([(time, 0.0) for time, _ in samples])
    with pytest.raises(AssertionError):
        _check_waveform([(time, 3.3) for time, _ in samples])
    with pytest.raises(AssertionError):
        _check_waveform([(time, voltage if time < 0.32 else 3.3) for time, voltage in samples])
