"""Split the test files of one run into parts that take about as long, so that CI can run them side by side."""

import re
from argparse import ArgumentTypeError
from collections.abc import Iterable

# Seconds of the files that take 30 s or more, with ngspice 45.2 and 4 CPUs as on a CI runner.
# A wrong value makes one part longer than the others; it never loses a test.
MEASURED_S = {
    "test_garage_coupling.py": 130, "test_esp32_accept_network.py": 110, "test_opener_simulation.py": 110,
    "test_opener_stress.py": 100, "test_converter_averaged.py": 90, "test_esp32_netrun.py": 90,
    "test_lab_garage.py": 90, "test_qualification.py": 80, "test_coupling_locate.py": 60,
    "test_esp32_accept_faults.py": 60, "test_study_examples.py": 60, "test_converter_loop.py": 50,
    "test_converter_switching.py": 50, "test_coupling_report.py": 50, "test_mux_lab_parity.py": 50,
    "test_study_circuits.py": 50, "test_firmware_emulator_service.py": 40, "test_firmware_ledger.py": 40,
    "test_garage_transfer.py": 40, "test_sim_matrix.py": 40, "test_parasitics_plane.py": 30, "test_pcbway.py": 30,
}
_OTHER_S = 3.0  # the mean of all other files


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
