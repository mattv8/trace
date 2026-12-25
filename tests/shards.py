"""Split the test files of one run into parts that take about as long, so that CI can run them side by side."""

import re
from argparse import ArgumentTypeError
from collections.abc import Iterable

# Seconds of processor time of the files that need 25 s or more, on an Apple M5 with ngspice 47.
# A wrong value makes one part longer than the others; it never loses a test.
MEASURED_S = {
    "test_firmware_history.py": 150, "test_study_examples.py": 140, "test_study_circuits.py": 110,
    "test_converter_averaged.py": 100, "test_opener_simulation.py": 100, "test_parasitics_plane.py": 100,
    "test_esp32_accept_network.py": 90, "test_coupling_report.py": 80, "test_field_jobs.py": 80,
    "test_lab_garage.py": 80, "test_mux_decisions.py": 70, "test_converter_loop.py": 60, "test_converter_switching.py": 60,
    "test_coupling_campaign.py": 60, "test_esp32_accept_faults.py": 60, "test_esp32_netrun.py": 60,
    "test_garage_coupling.py": 60, "test_opener_stress.py": 60, "test_power_transients_fuse.py": 60,
    "test_qualification.py": 60, "test_sim_record.py": 60, "test_worker.py": 60, "test_converter_edges.py": 50,
    "test_converter_robustness.py": 50, "test_esp32_accept.py": 50, "test_garage_routing.py": 50,
    "test_mux_lab_parity.py": 50, "test_pcbway.py": 50, "test_power_transients_examples.py": 50,
    "test_converter_start.py": 40, "test_fields_engine.py": 40, "test_garage_transfer.py": 40, "test_lab_evidence.py": 40,
    "test_parasitics_neighbours.py": 40, "test_power_transients_first_instant.py": 40, "test_cli.py": 30,
    "test_converter_campaign.py": 30, "test_converter_examples.py": 30, "test_converter_lmr36510.py": 30,
    "test_converter_protection.py": 30, "test_coupling_locate.py": 30, "test_esp32_firmware_inputs.py": 30,
    "test_parasitics_boards.py": 30, "test_parasitics_extraction.py": 30, "test_parasitics_raster.py": 30,
    "test_power_transients_feeds.py": 30,
}
_OTHER_S = 2.6  # the mean of all other files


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
