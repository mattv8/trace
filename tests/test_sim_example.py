import json
import shutil
from pathlib import Path

import pytest

from tracecad import lab
from tracecad.store import Store

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/amplifier/design.json"


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_amplifier_example_is_revision_bound_and_simulates(tmp_path):
    design = json.loads(EXAMPLE.read_text())
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    info = lab.inspect_lab(store, "amplifier")
    assert info["profile"] == "general"
    assert not info["coverage"]["missing"]
    assert info["coverage"]["unverified"]

    def run(bench, corner="nominal", current=revision):
        return lab.run_lab(store, "amplifier", lab.Run(
            revision=current, settings={"bench": bench, "corner": corner},
        ))

    nominal = run("operating-point")
    assert nominal["status"] == "simulated", nominal
    assert nominal["checks"][0]["status"] == "pass"
    assert nominal["traces"][0]["values"][-1] == pytest.approx(3, abs=0.02)
    saturation = run("operating-point", "saturation")
    assert saturation["status"] == "simulated", saturation
    assert saturation["checks"][0]["status"] == "fail"
    assert saturation["traces"][0]["values"][-1] == pytest.approx(5, abs=0.02)
    ac = run("frequency-response")
    assert ac["status"] == "simulated", ac
    assert ac["traces"][0]["values"] == pytest.approx([3] * len(ac["x"]), rel=0.02)

    next(part for part in design["components"] if part["ref"] == "R2")["value"] = "1k"
    newer = store.save(design, revision)["revision"]
    changed = run("operating-point", current=newer)
    assert changed["status"] == "simulated", changed
    assert changed["checks"][0]["status"] == "fail"
    assert changed["traces"][0]["values"][-1] == pytest.approx(2, abs=0.02)
    with pytest.raises(RuntimeError, match="revision conflict"):
        store.save(design, revision)
