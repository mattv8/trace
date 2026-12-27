import pytest

from tracecad.circuits.garage.parts import ASSUMPTIONS, PARTS
from tracecad.sim.characterization import lookup


@pytest.mark.parametrize(
    ("model", "part"),
    [
        ("aqy212sx", "AQY212S"),
        ("lmr36510a", "LMR36510A"),
        ("tps2116", "TPS2116"),
        ("ap2112", "AP2112K-3.3"),
        ("ss110", "SS110"),
        ("smaj33a", "SMAJ33A"),
        ("fuse0466", "0466.750NR"),
        ("tlv803ea29", "TLV803EA29"),
    ],
)
def test_lookup_preserves_sourced_facts_and_assumptions(model, part):
    result = lookup(model)
    assert result["part"] == part
    assert result["facts"] == {name: limit._asdict() for name, limit in PARTS[part].items()}
    assert all(fact["source"] for fact in result["facts"].values())
    assert all(value == ASSUMPTIONS[name]._asdict() for name, value in result["assumptions"].items())
    assert all(value["rationale"] for value in result["assumptions"].values())
    result["facts"].clear()
    assert lookup(model)["facts"]


def test_unknown_model_fails_closed():
    with pytest.raises(ValueError, match="unknown"):
        lookup("unknown")
