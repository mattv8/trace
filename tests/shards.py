"""Split the test files of one run into parts that take about as long, so that CI can run them side by side."""

import re
from argparse import ArgumentTypeError
from collections.abc import Iterable

# Wall-clock seconds of the files that need 20 s or more on a 4-vCPU CI runner with ngspice.
# A wrong value makes one part longer than the others; it never loses a test.
MEASURED_S = {
    "test_opener_simulation.py": 225, "test_field_jobs.py": 215, "test_opener_stress.py": 210,
    "test_garage_coupling.py": 150,
    "test_converter_switching.py": 135, "test_converter_averaged.py": 120, "test_coupling_campaign.py": 120,
    "test_fields_engine.py": 110, "test_parasitics_plane.py": 110, "test_study_examples.py": 105,
    "test_esp32_accept_network.py": 95, "test_sim_record.py": 95,
    "test_converter_start.py": 85, "test_converter_robustness.py": 80, "test_firmware_kisi.py": 80,
    "test_qualification.py": 80,
    "test_lab_garage.py": 75, "test_study_circuits.py": 75, "test_converter_protection.py": 70,
    "test_esp32_netrun.py": 65, "test_converter_edges.py": 60, "test_mux_decisions.py": 60,
    "test_parasitics_neighbours.py": 60, "test_power_transients_fuse.py": 60, "test_converter_loop.py": 55,
    "test_garage_transfer.py": 55, "test_parasitics_extraction.py": 55, "test_opener_joint.py": 50,
    "test_coupling_locate.py": 45, "test_coupling_verdicts.py": 45, "test_converter_examples.py": 40,
    "test_garage_sensitivity.py": 40, "test_power_transients_examples.py": 40, "test_converter_campaign.py": 35,
    "test_esp32_accept_faults.py": 35, "test_mux_lab_parity.py": 35, "test_parasitics_raster.py": 35,
    "test_pcbway.py": 35, "test_converter_connections.py": 30, "test_converter_timing.py": 30,
    "test_coupling_report.py": 30, "test_fields_exceptions.py": 30, "test_firmware_emulator_service.py": 30,
    "test_power_transients_first_instant.py": 30, "test_sim_matrix.py": 30, "test_converter_lmr36510.py": 25,
    "test_converter_operating.py": 25, "test_interconnect.py": 25, "test_mux_campaign.py": 25,
    "test_converter_energy.py": 20, "test_device_buck.py": 20, "test_esp32_accept.py": 20,
    "test_mux_voltage_timing.py": 20,
}
_OTHER_S = 2.2  # the mean of all other files


def parse(text: str) -> tuple[int, int]:
    """Read `K/N`: part K of N."""
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    part, count = map(int, match.groups()) if match else (0, 0)
    if not 1 <= part <= count:
        raise ArgumentTypeError(f"a part of a test run is K/N with K from 1 to N, not {text}")
    return part, count


def seconds(file: str) -> float:
    return MEASURED_S.get(file, _OTHER_S)


def assign(files: Iterable[str], count: int) -> dict[str, int]:
    """Give every file one part from 1 to `count`: longest file first, each to the part with the least work."""
    parts, work = {}, [0.0] * count
    for file in sorted(files, key=lambda name: (-seconds(name), name)):
        lightest = work.index(min(work))
        parts[file] = lightest + 1
        work[lightest] += seconds(file)
    return parts
