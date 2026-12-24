"""What the extractor says about every net of a dense board at its default limits. docs/lab-fidelity.md and docs/parasitics.md quote it."""

import os
import re
from collections import Counter

import pytest

from tracecad.cli import example
from tracecad.jobs import Jobs
from tracecad.sim.parasitics.extraction import extract_from, usable
from tracecad.sim.parasitics.layout import Layout
from tracecad.sim.parasitics.stack import Stackup
from tracecad.store import Store

pytestmark = pytest.mark.skipif(not os.getenv("KICAD_CLI") or not os.getenv("KICAD10_FOOTPRINT_DIR"),
                                reason="requires native KiCad and footprint libraries")

# As the design orders it: 1 oz finished copper, prepreg pressed to 0.19 mm and a core of 1.03 mm.
ORDERED = Stackup({"F.Cu": (0.0, 0.035), "In1.Cu": (0.225, 0.035), "In2.Cu": (1.29, 0.035), "B.Cu": (1.515, 0.035)},
                  1.758e-8, 25.0, 0.025, 0.25, permittivity=(4.4, 4.4, 4.4))
EXTRACTED = "extracted"
NETS_PER_ANSWER = {
    EXTRACTED: 14,
    r"loop to \S+: holes and edges of the In1\.Cu plane could add \d+% to its inductance": 12,
    r"loop to \S+: copper beside the route could take \d+% of its inductance, most of all .+": 6,
    r"the GND plane on In1\.Cu ends under the route on F\.Cu near \(.+\)": 7,
    r"\S+ shares its copper with \S+; list one of them": 1,
}


@pytest.fixture(scope="module")
def garage(tmp_path_factory):
    """The board as the native checks return it, with its zones filled."""
    design, store = example("garage-controller"), Store(tmp_path_factory.mktemp("garage") / "store")
    project, jobs = store.save(design, None), Jobs(store)
    queued = jobs.submit(project["name"], project["revision"], "checks")
    assert jobs.run_once()
    return Layout(design, jobs.file(project["name"], queued["id"], "board.kicad_pcb"), usable(ORDERED))


def _answer(layout, net, pads):
    try:
        extract_from(layout, net, pads, return_net="GND")
    except ValueError as refusal:
        return str(refusal)
    return EXTRACTED


def test_every_net_is_extracted_or_refused_with_a_reason(garage):
    """With all pads of each net listed. A new layout or KiCad may move nets near a limit: then the counts in the overview change too."""
    pads = {}
    for part in garage.design["components"]:
        for pad, net in part["pins"].items():
            pads.setdefault(net, []).append((part["ref"], pad))
    answers = [_answer(garage, net, pads[net]) for net in pads if net and net != "GND"]
    assert Counter(next((known for known in NETS_PER_ANSWER if re.fullmatch(known, answer)), answer) for answer in answers) == NETS_PER_ANSWER


def test_the_guide_quotes_a_refusal_word_for_word(garage):
    assert _answer(garage, "3V3", [("U3", "7"), ("U1", "3"), ("C28", "1")]) == (
        "loop to C28.1: copper beside the route could take 49% of its inductance, "
        "most of all GND on B.Cu within one height of it for 11.6 mm")
