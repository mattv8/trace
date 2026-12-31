import copy
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

REPO = Path(__file__).resolve().parents[1]


def example():
    return json.loads((REPO / "firmware/esp32_profile_example/acceptance.json").read_bytes())


def parse(value):
    from tracecad.esp32.acceptance_profile import parse_profile

    return parse_profile(json.dumps(value).encode())


def test_example_and_canonical_digest():
    profile = parse(example())
    canonical = json.dumps(profile.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()
    assert profile.sha256 == hashlib.sha256(canonical).hexdigest()
    assert profile.pulses[0].signal == 89
    with pytest.raises(ValidationError):
        profile.version = 2


@pytest.mark.parametrize(("field", "value"), [
    ("version", True), ("divider", 249), ("sources", ["../main.cpp"]),
    ("sources", ["src/main.cpp", "src/../bad.h"]), ("markers", []),
    ("unused_pins", [18]), ("trigger_offset_ns", 0), ("trigger_offset_ns", 100_000_000),
    ("min_gap_ns", 1), ("faults", [{"id": "bad", "action": "poke=gpio.enable.40=0"}]),
])
def test_rejects_invalid_values(field, value):
    data = example()
    data[field] = value
    with pytest.raises(ValueError):
        parse(data)


def test_rejects_duplicates_and_malformed_json():
    from tracecad.esp32.acceptance_profile import parse_profile

    valid = json.dumps(example()).encode()
    parse_profile(valid)
    duplicate = b'{"version":1,' + valid[1:]
    with pytest.raises(ValueError) as error:
        parse_profile(duplicate)
    assert str(error.value.__cause__) == "duplicate JSON key"
    nonfinite = valid.replace(b'"version": 1', b'"version": NaN')
    assert nonfinite != valid
    with pytest.raises(ValueError) as error:
        parse_profile(nonfinite)
    assert str(error.value.__cause__) == "invalid JSON constant: NaN"
    with pytest.raises(ValueError):
        parse_profile(b" " * 100_000)


def test_rejects_ambiguous_pulses():
    data = copy.deepcopy(example())
    data["pulses"][1]["channel"] = data["pulses"][0]["channel"]
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize(("field", "value"), [
    ("gpio", 6), ("gpio", 34), ("gpio", 20), ("gpio", 1),
    ("channel", 8), ("width_ns", 1), ("name", ""),
])
def test_rejects_invalid_pulse(field, value):
    data = example()
    data["pulses"][0][field] = value
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize(("field", "value"), [
    ("faults", []), ("faults", [{"id": "x (pad state unknown)", "action": "brownout"}]),
    ("faults", [{"id": "x", "action": "reset=unknown"}]),
    ("unused_pins", [21, 21]),
    ("sources", ["src/main.cpp", "/tmp/x.h"]), ("extra", 1),
])
def test_rejects_invalid_contract(field, value):
    data = example()
    data[field] = value
    with pytest.raises(ValueError):
        parse(data)


def test_legacy_garage_profile_accepts_ordered_repeated_markers_and_all_faults():
    from tracecad.circuits.garage.firmware import CHANNELS, FAULT_CASES, MARKERS, PULSES

    data = example()
    data.update(
        pulses=[{"name": name, "gpio": gpio, "channel": signal - 87, "width_ns": width}
                for name, (gpio, signal, width) in zip(CHANNELS, PULSES)],
        unused_pins=[26],
        markers=list(MARKERS),
        min_gap_ns=2_050_000_000,
        trigger_gpio=25,
        trigger_offset_ns=125_000_000,
        faults=[{"id": identifier, "action": action} for identifier, action in FAULT_CASES],
    )
    profile = parse(data)
    assert profile.markers == MARKERS
    assert tuple(pulse.name for pulse in profile.pulses) == CHANNELS
    assert tuple((fault.id, fault.action) for fault in profile.faults) == FAULT_CASES


@pytest.mark.parametrize("field", ["name", "gpio", "channel"])
def test_rejects_each_duplicate_pulse_field(field):
    data = example()
    data["pulses"][1][field] = data["pulses"][0][field]
    with pytest.raises(ValueError):
        parse(data)


def test_rejects_duplicate_fault_ids():
    data = example()
    data["faults"][1]["id"] = data["faults"][0]["id"]
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize(("count", "valid"), [(16, True), (17, False)])
def test_source_count_fits_evidence_storage(count, valid):
    data = example()
    data["sources"] = ["src/main.cpp", *(f"src/source{i}.h" for i in range(count - 1))]
    if valid:
        assert len(parse(data).sources) == count
    else:
        with pytest.raises(ValueError):
            parse(data)


@pytest.mark.parametrize(("source", "valid"), [
    ("src/nested/config.h", True), ("include/config.h", True), ("lib/config.h", False),
    ("config.h", False), ("platformio.ini", False), ("trace-profile.json", False),
    ("src/.pio/config.h", False), ("include/nested/.git/config.h", False),
    ("src/helper.cpp", True), ("include/helper.c", False), ("include/helper.cc", False),
    ("include/helper.cpp", False), ("include/nested/helper.cxx", False),
    ("include/helper.hh", True), ("include/helper.hpp", True), ("include/helper.hxx", True),
])
def test_source_paths_stay_in_fixture_source_trees(source, valid):
    data = example()
    data["sources"].append(source)
    if valid:
        assert source in parse(data).sources
    else:
        with pytest.raises(ValueError):
            parse(data)


@pytest.mark.parametrize(("count", "valid"), [(18, True), (19, False)])
def test_fault_count_is_bounded(count, valid):
    data = example()
    data["faults"] = [{"id": f"case-{i}", "action": "brownout"} for i in range(count)]
    if valid:
        assert len(parse(data).faults) == count
    else:
        with pytest.raises(ValueError):
            parse(data)


@pytest.mark.parametrize(("width", "valid"), [(4_950_000_000, True), (4_950_003_125, False)])
def test_minimum_pulse_span_leaves_two_seconds_headroom(width, valid):
    data = example()
    data["pulses"][0]["width_ns"] = 5_000_000_000
    data["pulses"][1]["width_ns"] = width
    if valid:
        parse(data)
    else:
        with pytest.raises(ValueError):
            parse(data)


def test_maximum_profile_fault_evidence_fits_storage():
    from tracecad import evidence, lab_evidence
    from tracecad.esp32 import accept, faults, record
    from tracecad.esp32 import emulator as emulation

    data = example()
    data["sources"] = ["src/main.cpp", *(f"include/{i:02d}{'x' * 240}.h" for i in range(15))]
    data["pulses"] = [{"name": f"{i}{'x' * 49}", "gpio": gpio, "channel": i, "width_ns": 100_000_000}
                      for i, gpio in enumerate([18, 19, 21, 22, 23, 25, 26, 27])]
    data["unused_pins"] = [32, 33]
    data["markers"] = [f"{i:02d}{'m' * 62}" for i in range(64)]
    data["faults"] = [{"id": f"{i:02d}{'f' * 62}", "action": "poke=gpio.out_sel.18=511"}
                      for i in range(18)]
    profile = parse(data)
    scenarios, interventions = [], []
    for case in profile.faults:
        fault = faults.parse(f"{profile.trigger}:{case.action}")[0]
        scenario = faults.scenario(case.id, case.id, fault, [], profile=profile)
        rows = [evidence.Closure(fault=case.id + evidence.FAULT_UNKNOWN_SUFFIX, gpio=27,
                                 closure_ns=11_999_999_999, window_ns=12_000_000_000)
                for _ in range(evidence.CLOSURE_ROWS_LIMIT)]
        scenarios.append(scenario.model_copy(update={"closures": rows}))
        intervention = faults.intervention(fault, 0, image_sha256="a" * 64, mark=None, profile=profile)
        interventions.append(intervention.model_copy(update={
            "id": f"{case.id}-{intervention.id}",
            "description": f"{intervention.description} schedule={profile.trigger}:{case.action}"
                           " observed_fault_ns=11999999999 fault_events_before=999999 fault_events_inside=999999",
        }))
    subject = evidence.Subject(kind="fixture", target="native-rmt", silicon_variant="emulated-esp32-dual-core",
                               firmware_sha256="a" * 64, elf_sha256="b" * 64, bootloader_sha256="c" * 64,
                               partitions_sha256="d" * 64, source_commit="e" * 40, source_commit_verified=True,
                               controller_sources_sha256={source: "f" * 64 for source in profile.sources},
                               toolchain={"platform": "espressif32@6.12.0", "framework": "arduino 2.0.17"})
    options = emulation.arguments(emulation.Launch(workdir=Path("/work"), end_ns=12_000_000_000), "/work")
    emulator = evidence.Emulator(base_commit="a" * 40, patch_series_sha256="b" * 64, binary_sha256="c" * 64,
                                 options=options, seed=1)
    interventions.extend(accept.launch_interventions(options, 1, "sha256:" + "a" * 64))
    interventions.extend(accept.profile_interventions(profile))
    interventions.append(evidence.Intervention(id="build-record", kind="environment",
                                                description="fixture build " + "a" * 512))
    item = evidence.FirmwareEvidence(schema="trace.firmware-evidence/1", method="emulated-peripheral",
                                     subject=subject, emulator=emulator, models=accept.models_for(REPO / "tools/esp32/qemu"),
                                     scenarios=scenarios,
                                     interventions=interventions, not_evidence_for=[], created_at="2026-01-01T00:00:00Z",
                                     acceptance_profile=profile, acceptance_profile_sha256=profile.sha256,
                                     acceptance_kind="faults")
    lab_evidence.check_record_bounds(item)
    _, content, _ = record._serialize(item, evidence.parse, evidence.digest, lab_evidence.RECORD_LIMIT)
    assert len(content) <= lab_evidence.RECORD_LIMIT


@pytest.mark.parametrize("gpio", [3, 16, 17])
@pytest.mark.parametrize("field", ["pulse", "unused"])
def test_rejects_uart_and_flash_pins(gpio, field):
    data = example()
    if field == "pulse":
        data["pulses"][1]["gpio"] = gpio
    else:
        data["unused_pins"] = [gpio]
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize("action", [
    "poke=gpio.out.21=0", "poke=gpio.enable.22=0", "poke=gpio.out_sel.3=0",
    "poke=rmt.idle_level.0=1", "poke=rmt.end_marker.7=0",
    "brownout;gpio18=H+50000000:brownout",
])
def test_rejects_unbound_or_multiple_fault_actions(action):
    data = example()
    data["faults"][0]["action"] = action
    with pytest.raises(ValueError):
        parse(data)


@pytest.mark.parametrize("action", ["poke=gpio.out.19=0", "poke=rmt.idle_enable.3=1"])
def test_accepts_pokes_on_declared_outputs(action):
    data = example()
    data["faults"][0]["action"] = action
    assert parse(data).faults[0].action == action


@pytest.mark.parametrize(("channel", "valid"), [(2, True), (3, False)])
def test_end_marker_poke_targets_only_trigger_channel(channel, valid):
    data = example()
    data["faults"][0]["action"] = f"poke=rmt.end_marker.{channel}=0"
    if valid:
        assert parse(data).faults[0].action == data["faults"][0]["action"]
    else:
        with pytest.raises(ValueError):
            parse(data)


@pytest.mark.parametrize(("length", "valid"), [(50, True), (51, False)])
def test_pulse_name_fits_derived_scenario_id(length, valid):
    data = example()
    data["pulses"][0]["name"] = "a" * length
    if valid:
        profile = parse(data)
        assert len(f"profile-pulse-{profile.pulses[0].name}") == 64
    else:
        with pytest.raises(ValueError):
            parse(data)


@pytest.mark.parametrize("identifier", ["profile-idle", "profile-sequence", "profile-pulse-fan"])
def test_fault_ids_do_not_collide_with_pulse_scenarios(identifier):
    data = example()
    data["faults"][0]["id"] = identifier
    with pytest.raises(ValueError):
        parse(data)


def test_long_fault_id_and_valid_actions_fit_derived_lab_bounds():
    from tracecad import evidence
    from tracecad.esp32 import faults

    data = example()
    for action in ("reset=mwdt0-sys", "poke=gpio.out_sel.18=511", "poke=rmt.end_marker.2=0", "brownout"):
        data["faults"] = [{"id": "x" * 64, "action": action}]
        profile = parse(data)
        case = profile.faults[0]
        parsed = faults.parse(f"{profile.trigger}:{case.action}")[0]
        intervention = faults.intervention(parsed, 0, image_sha256="a" * 64, mark=None, profile=profile)
        assert len(case.id) <= evidence.SCENARIO_ID_LIMIT
        assert len(f"{case.id}-{intervention.id}") <= evidence.INTERVENTION_ID_LIMIT
        assert len(f"Fault: {case.action}") <= evidence.SCENARIO_TITLE_LIMIT


def test_fault_id_above_scenario_limit_is_rejected():
    data = example()
    data["faults"][0]["id"] = "x" * 65
    with pytest.raises(ValueError):
        parse(data)


def test_rejects_intervention_delimiter_in_fault_id():
    data = example()
    data["faults"][0]["id"] = "bad-fault-case"
    with pytest.raises(ValueError):
        parse(data)


def test_does_not_load_faults_or_evidence_on_module_import():
    import subprocess
    import sys

    code = ("import sys; import tracecad.esp32.acceptance_profile; "
            "assert 'tracecad.esp32.faults' not in sys.modules; "
            "assert 'tracecad.evidence' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True)
