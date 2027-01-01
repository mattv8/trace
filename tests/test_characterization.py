import subprocess
import sys
from pathlib import Path

import pytest

import tracecad
from tracecad.sim.characterization import lookup
from tracecad.sim.characterization.parts import PART_ASSUMPTIONS as ASSUMPTIONS
from tracecad.sim.characterization.parts import PARTS


def test_lookup_does_not_load_garage_package():
    package_file = Path(tracecad.__file__).resolve()
    snippet = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tracecad
if Path(tracecad.__file__).resolve() != Path(sys.argv[2]):
    sys.exit(f"Unexpected tracecad package: {tracecad.__file__}")
import tracecad.sim.characterization as c
c.lookup("lmr36510a")
loaded = [name for name in sys.modules if name.startswith("tracecad.circuits.garage")]
if loaded:
    sys.exit(f"Unexpected modules: {', '.join(loaded)}")
"""
    result = subprocess.run(
        [sys.executable, "-c", snippet, str(package_file.parents[1]), str(package_file)],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("model", "part"),
    [
        ("aqy212sx", "AQY212S"),
        ("lmr36510a", "LMR36510A"),
        ("tps2116", "TPS2116"),
        ("tps63802", "TPS63802DLAR"),
        ("ap2112", "AP2112K-3.3"),
        ("ss110", "SS110"),
        ("smaj33a", "SMAJ33A"),
        ("fuse0466", "0466.750NR"),
        ("tlv803ea29", "TLV803EA29"),
    ],
)
def test_lookup_preserves_sourced_facts_and_assumptions(model, part):
    result = lookup(model)
    expected_assumptions = {
        "lmr36510a": {"buck_efficiency", "buck_current_loop_gain", "buck_proportional_gain", "buck_integral_gain"},
        "tps2116": {"mux_priority_hysteresis"},
        "tps63802": {"tps63802_current_gain", "tps63802_feedback_gain", "tps63802_current_ramp"},
        "ap2112": {"ldo_current_limit"},
        "smaj33a": {"tvs_dynamic_resistance"},
    }
    assert result["part"] == part
    assert result["facts"]
    assert result["assumptions"].keys() == expected_assumptions.get(model, set())
    assert result["facts"] == {name: limit._asdict() for name, limit in PARTS[part].items()}
    assert all(fact["source"] for fact in result["facts"].values())
    assert all(value == ASSUMPTIONS[name]._asdict() for name, value in result["assumptions"].items())
    assert all(value["rationale"] for value in result["assumptions"].values())
    result["facts"].clear()
    assert lookup(model)["facts"]


def test_unknown_model_fails_closed():
    with pytest.raises(ValueError, match="unknown"):
        lookup("unknown")
