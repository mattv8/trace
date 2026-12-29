import json
import sys
from pathlib import Path

import anyio
from parasitics_boards import FOUR_LAYERS, BoardText

from tracecad import field_jobs, field_store, lab_results
from tracecad.fields.board import Board
from tracecad.fields.conduction import Copper, Drive
from tracecad.jobs import Jobs
from tracecad.mcp_server import create_server
from tracecad.store import Store


def test_native_mixed_widths_affect_copper_resistance(tmp_path):
    def drop(width):
        text = (BoardText().part("J1", p1=("VCC", 5, 5)).part("J2", p1=("VCC", 25, 5))
                .track("VCC", (5, 5), (6, 5), width=0.2)
                .track("VCC", (6, 5), (24, 5), width=width)
                .track("VCC", (24, 5), (25, 5), width=0.2))
        board = Board.read(text.design, text.write(tmp_path), FOUR_LAYERS)
        assert [track.width for track in board.nets["VCC"].tracks] == [0.2, width, 0.2]
        flow = Copper(board, 0.2).conduct("VCC", Drive.between({("J1", "1"): 1.0, ("J2", "1"): -1.0}))
        return flow.pad_volts["J1", "1"][0] - flow.pad_volts["J2", "1"][0]

    assert drop(0.8) < drop(0.3)


def test_width_only_revision_does_not_reuse_old_fields(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    library = tmp_path / "X.pretty"
    library.mkdir()
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")) '
        '(pad "2" thru_hole circle (at 0 2) (size 1 1) (drill 0.5) (layers "*.Cu" "*.Mask")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.setattr(field_store, "_field_methods", lambda: "record-1 fields-1 ngspice-47")
    monkeypatch.setattr(field_store, "_impedance_method", lambda: "kisi-1")
    monkeypatch.setattr(field_jobs.FieldLane, "command", (sys.executable, str(root / "tests/field_calculation.py")))
    monkeypatch.setattr("tracecad.jobs.run_job", lambda *args, **kwargs: {"status": "ready", "findings": []})
    design = json.loads((root / "examples/interconnect/plane-feed/design.json").read_text())
    design.pop("routing")
    for part, x in zip(design["components"], (5, 25, 45), strict=True):
        part.update(footprint="X:Y", x=x, y=8, rotation=0)
    store = Store(tmp_path / "home")
    server = create_server(store)

    def call(tool, **args):
        result = anyio.run(server.call_tool, tool, args)
        return result[1] if isinstance(result, tuple) else json.loads(result[0].text)

    head = store.save(design, None)
    routing = {"segments": [["V5", 5, 8, 25, 8, "F.Cu", 0.5],
                            ["V5", 25, 8, 45, 8, "F.Cu", 0.2]], "vias": []}

    def publish(revision):
        candidate = call("pcb_route_check", name="plane-feed", expected=revision, upsert=[], remove=[], routing=routing)
        assert candidate["status"] != "rejected", candidate
        assert Jobs(store).run_once()
        return call("pcb_route_apply", name="plane-feed", expected=revision, id=candidate["id"])

    old = publish(head["revision"])
    report = {"status": "simulated", "engine": "test", "axis": "ms", "x": [0], "traces": [], "checks": [],
              "settings": {"bench": "load-step", "corner": "nominal"}, "waveform_sha256": "a" * 64}
    body = json.dumps(report)
    old_result = lab_results.remember(store, "plane-feed", old["revision"], "test", body)
    assert field_store.start(store, "plane-feed", old_result, {})["state"] == "waiting"
    assert field_jobs.FieldLane(store).run_once()
    assert field_store.state(store, "plane-feed", old_result)["state"] == "ready"
    old_data = field_store.data(store, "plane-feed", old_result)
    old_row = field_store.query(store, "plane-feed", "SELECT * FROM fields WHERE result = ?", (old_result,))[0]

    routing["segments"][0][-1] = 0.8
    changed = publish(old["revision"])
    previous, current = old["design"], changed["design"]
    previous["routing"]["segments"][0][-1] = 0.8
    assert previous == current
    old_sha = field_store._facts_of(store, "plane-feed", old["revision"]).board_sha256
    new_sha = field_store._facts_of(store, "plane-feed", changed["revision"]).board_sha256
    assert old_sha != new_sha
    new_result = lab_results.remember(store, "plane-feed", changed["revision"], "test", body)
    assert field_store.start(store, "plane-feed", new_result, {})["state"] == "waiting"
    assert field_store.fields_key(store, "plane-feed", {**old_row, "revision": changed["revision"]}) != old_row["key"]
    assert field_jobs.FieldLane(store).run_once()
    assert field_store.state(store, "plane-feed", new_result)["state"] == "ready"
    assert field_store.data(store, "plane-feed", new_result) != old_data
    assert field_store.state(store, "plane-feed", old_result)["state"] == "ready"
    assert field_store.data(store, "plane-feed", old_result) == old_data
