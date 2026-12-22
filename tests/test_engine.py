import json

import pytest

from tracecad.store import Store


def circuit():
    return {
        "name": "resistor", "layers": 2, "width": 20, "height": 15,
        "components": [{"ref": "R1", "value": "100", "x": 10, "y": 5,
                        "rotation": 0, "footprint": "Resistor_SMD:R_0805_2012Metric",
                        "pins": {"1": "IN", "2": "OUT"}}],
    }


def test_revision_roundtrip_and_rollback(tmp_path):
    store = Store(tmp_path)
    original = store.save(circuit(), None)
    design = original["design"]
    design["components"][0]["value"] = "220"
    edit = store.save(design, original["revision"])
    old = store.source("resistor", original["revision"])
    restored = store.restore("resistor", original["revision"], edit["revision"])
    assert restored["design"]["components"][0]["value"] == "100"
    assert json.loads((old / "board.kicad_pro").read_text())["meta"]["filename"] == "board.kicad_pro"
    assert (old / "board.kicad_sch").read_text().startswith("(kicad_sch")
    assert (old / "board.kicad_pcb").read_text().startswith("(kicad_pcb")


def test_non_programmable_survives_save_edit_and_restore(tmp_path):
    store = Store(tmp_path)
    design = circuit()
    statement = {"mpn": "LM358", "reason": "Analog amplifier", "source": "https://example.com/a.pdf"}
    design["components"][0].update(mpn="LM358", non_programmable=statement)
    saved = store.save(design, None)
    assert saved["design"]["components"][0]["non_programmable"] == statement
    edited = saved["design"]
    edited["components"][0]["value"] = "220"
    changed = store.save(edited, saved["revision"])
    assert changed["design"]["components"][0]["non_programmable"] == statement
    restored = store.restore("resistor", saved["revision"], changed["revision"])
    assert restored["design"]["components"][0]["non_programmable"] == statement


@pytest.mark.parametrize("bad", [
    {"footprint": "../etc:file"}, {"x": float("nan")}, {"ref": "R1\n"},
    {"pins": {"1": '${HOME}'}}, {"rotation": 45}, {"value": '=SUM(1)'},
])
def test_invalid_component_cannot_publish(tmp_path, bad):
    store = Store(tmp_path)
    design = circuit()
    design["components"][0].update(bad)
    with pytest.raises(ValueError):
        store.save(design, None)
    assert store.list() == []


def test_duplicate_ref_cannot_replace_head(tmp_path):
    store = Store(tmp_path)
    head = store.save(circuit(), None)
    changed = circuit()
    changed["components"] *= 2
    with pytest.raises(ValueError):
        store.save(changed, head["revision"])
    assert store.inspect("resistor")["history"] == [head["revision"]]


def test_only_one_routing_setting_survives_publication(tmp_path):
    store = Store(tmp_path)
    original = store.save(dict(circuit(), constraints={"autoroute": True}), None)
    data = original["design"]
    assert data["autoroute"] is True
    assert "autoroute" not in data["constraints"]
    data["autoroute"] = False
    assert store.save(data, original["revision"])["design"]["autoroute"] is False
