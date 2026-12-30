import hashlib
import json
import shutil
import subprocess
import sys
import zlib
from pathlib import Path

import pytest
from converter_designs import part
from fastapi.testclient import TestClient
from lab_run_fakes import NAME, saved_project, until
from lab_submit import run_report, submit

from tracecad import cli, lab, lab_results
from tracecad.api import create_app
from tracecad.cli import example
from tracecad.sim import service
from tracecad.sim.devices import versions
from tracecad.store import Store


def converter():
    design = json.loads((Path(__file__).resolve().parents[1] / "examples/converters/lmr36510a-5v.json").read_text())
    # Only the voltage probe is common to the old and new default.
    design["simulation_spec"]["testbenches"] = [{
        "id": "dc", "analysis": "op", "sources": [{"id": "supply", "kind": "dc", "net": "VIN24", "value": 24}],
        "probes": [{"id": "output", "kind": "voltage", "net": "OUT5"}],
    }]
    return design


def archived(store, name, revision, report):
    body = json.dumps(report)
    lab_results.remember(store, name, revision, "page", body)
    digest = hashlib.sha256(f"{revision}\n{body}".encode()).hexdigest()
    result = lab_results.get_result(store, name, digest)
    assert result["id"] == digest
    assert result["report"] == {**report, "revision": revision}
    return result.get("additional_diagnostics", [])


def test_bulk_run_lookup_tracks_eviction_and_leaves_ordinary_results(tmp_path, monkeypatch):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    monkeypatch.setattr(lab_results, "MAX_BULK_RESULTS", 1)
    ordinary = {"status": "simulated", "checks": []}
    ordinary_id = lab_results.remember(store, "amplifier", revision, "agent", json.dumps(ordinary))
    first = {"status": "simulated", "checks": [],
             "campaign_case": {"run_id": "a" * 32, "revision": revision, "batch_id": "batch-" + "c" * 32}}
    first_id = lab_results.remember(store, "amplifier", revision, "agent", json.dumps(first), bulk=True)
    assert lab_results.for_batch_run(store, "amplifier", "a" * 32)["id"] == first_id
    second = {**first, "campaign_case": {**first["campaign_case"], "run_id": "b" * 32}}
    second_id = lab_results.remember(store, "amplifier", revision, "agent", json.dumps(second), bulk=True)
    assert lab_results.for_batch_run(store, "amplifier", "a" * 32) is None
    assert lab_results.for_batch_run(store, "amplifier", "b" * 32)["id"] == second_id
    assert ordinary_id in lab_results.ids(store, "amplifier")


def test_batch_run_mapping_is_removed_if_result_moves_to_ordinary_and_is_evicted(tmp_path, monkeypatch):
    store = Store(tmp_path)
    revision = store.save(cli.example("amplifier"), None)["revision"]
    report = {"status": "simulated", "checks": [],
              "campaign_case": {"run_id": "a" * 32, "revision": revision}}
    body = json.dumps(report)
    result = lab_results.remember(store, "amplifier", revision, "agent", body, bulk=True)
    lab_results.remember(store, "amplifier", revision, "agent", body)
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    lab_results.remember(store, "amplifier", revision, "agent", json.dumps({"checks": []}))
    assert result not in lab_results.ids(store, "amplifier")
    assert lab_results.for_batch_run(store, "amplifier", "a" * 32) is None


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_stored_run_keeps_the_solved_models_when_the_default_changes(tmp_path, monkeypatch):
    store, design = Store(tmp_path), converter()
    name = design["name"]
    revision = store.save(design, None)["revision"]
    releases = versions("lmr36510a")
    with monkeypatch.context() as old:
        for later in ("5", "4", "3"):  # The last one is restored first, which keeps the order of the releases.
            old.delitem(releases, later)
        old.delitem(releases["2"], "known_fault")
        report = run_report(store, name, revision, {})
        assert report["status"] == "simulated"
        assert report["models"] == service.compile_report(design, {})["models"]
        assert report["models"]["U1"] == releases["2"]["digest"]
    assert service.compile_report(design, {})["models"]["U1"] == releases["5"]["digest"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    client.headers["Authorization"] = "Bearer secret"
    url = f"/api/projects/{name}/lab/results"
    summary, = client.get(url).json()["results"]
    result = client.get(f"{url}/{summary['id']}").json()
    assert result["report"] == report
    notice, = result["additional_diagnostics"]
    assert notice["code"] == "KNOWN_FAULT" and "U1: lmr36510a version 2:" in notice["message"]


def test_archived_faults_use_the_pins_of_the_saved_revision_only_once(tmp_path):
    store, design = Store(tmp_path), converter()
    name = design["name"]
    binding = design["simulation_spec"]["bindings"]["U1"]
    binding["digest"] = versions("lmr36510a")["2"]["digest"]
    old = store.save(design, None)["revision"]
    binding["digest"] = versions("lmr36510a")["4"]["digest"]
    current = store.save(design, old)["revision"]
    report = {"status": "simulated", "settings": {"bench": "dc"}, "diagnostics": []}
    notice, = archived(store, name, old, report)
    assert notice["code"] == "KNOWN_FAULT" and "U1: lmr36510a version 2:" in notice["message"]
    assert not archived(store, name, old, {**report, "diagnostics": [notice]})
    assert not archived(store, name, current, report)
    binding["digest"] = versions("lmr36510a")["1"]["digest"]
    store.save(design, current)
    assert not archived(store, name, current, {"status": "simulated", "settings": {"bench": "dc"}})


def test_legacy_result_keeps_companion_at_its_last_unnamed_release(monkeypatch):
    design = converter()
    component, binding = part("U9", {"gnd": "GND", "out": "MUXOUT", "in1": "VIN24", "pr1": "GND", "mode": "GND",
                                     "in2": "GND"},
                              {"gnd": "1", "out": "2", "in1": "3", "pr1": "4", "mode": "5", "in2": "6"}, "power_mux", {})
    design["components"].append(component)
    design["simulation_spec"]["bindings"]["U9"] = binding
    bindings = design["simulation_spec"]["bindings"]
    bindings["U1"]["digest"] = versions("lmr36510a")["2"]["digest"]
    bindings["U9"]["digest"] = versions("power_mux")["1"]["digest"]
    compiled = service.compile_report(design, {})
    report = {"status": "simulated", "settings": compiled["settings"], "compiled_sha256": compiled["compiled_sha256"]}
    del bindings["U1"]["digest"], bindings["U9"]["digest"]
    monkeypatch.setitem(versions("power_mux"), "2", {"named_in_results": True, "effects": ["op", "tran"], "digest": "c" * 64})
    monkeypatch.setattr(service, "solve", lambda *_: pytest.fail("readback ran a solver"))
    notices = service.archived_diagnostics(report, design)
    assert len(notices) == 1
    assert notices[0]["code"] == "KNOWN_FAULT" and "U1: lmr36510a version 2:" in notices[0]["message"]


def test_legacy_result_finds_version_one_before_later_named_releases(tmp_path, monkeypatch):
    store, design = Store(tmp_path), converter()
    name = design["name"]
    revision = store.save(design, None)["revision"]
    design["simulation_spec"]["bindings"]["U1"]["digest"] = versions("lmr36510a")["1"]["digest"]
    compiled = service.compile_report(design, {})
    report = {"status": "simulated", "settings": compiled["settings"], "compiled_sha256": compiled["compiled_sha256"]}
    releases = versions("lmr36510a")
    for version, digest in (("5", "a" * 64), ("6", "b" * 64)):
        monkeypatch.setitem(releases, version, {"named_in_results": True, "effects": ["op", "tran", "ac"], "digest": digest})
    monkeypatch.setattr(service, "solve", lambda *_: pytest.fail("readback ran a solver"))
    notices = archived(store, name, revision, report)
    assert len(notices) == 1
    assert notices[0]["code"] == "KNOWN_FAULT" and "U1: lmr36510a version 1:" in notices[0]["message"]


def test_legacy_unlocked_result_needs_an_exact_compiled_match_without_running_a_solver(tmp_path, monkeypatch):
    store, design = Store(tmp_path), converter()
    name = design["name"]
    revision = store.save(design, None)["revision"]
    design["simulation_spec"]["bindings"]["U1"]["digest"] = versions("lmr36510a")["2"]["digest"]
    compiled = service.compile_report(design, {})
    report = {"status": "simulated", "settings": compiled["settings"], "compiled_sha256": compiled["compiled_sha256"]}
    monkeypatch.setattr(service, "solve", lambda *_: pytest.fail("readback ran a solver"))
    notice, = archived(store, name, revision, report)
    assert notice["code"] == "KNOWN_FAULT" and "U1: lmr36510a version 2:" in notice["message"]
    for missing in (revision, "b" * 32):
        limitation, = archived(store, name, missing, {**report, "compiled_sha256": "0" * 64})
        assert limitation["code"] == "UNKNOWN_MODEL_VERSION"
        assert "version 2" not in limitation["message"]


@pytest.mark.parametrize("manifest_state", ["missing", "directory"])
def test_unreadable_historical_manifest_keeps_the_report_readable(tmp_path, manifest_state):
    store, design = Store(tmp_path), converter()
    name = design["name"]
    revision = store.save(design, None)["revision"]
    store.save(design, revision)
    report = {"status": "simulated", "settings": {"bench": "dc"},
              "diagnostics": [{"code": "UNVERIFIED", "message": "Original note"}]}
    lab_results.remember(store, name, revision, "page", json.dumps(report))
    summary, = lab_results.list_results(store, name)
    manifest = tmp_path / "projects" / name / "revisions" / revision / "manifest.json"
    manifest.unlink()
    if manifest_state == "directory":
        manifest.mkdir()

    client = TestClient(create_app(store, "secret"), base_url="http://localhost", raise_server_exceptions=False)
    response = client.get(f"/api/projects/{name}/lab/results/{summary['id']}", headers={"Authorization": "Bearer secret"})
    assert response.status_code == 200
    result = response.json()
    assert result["id"] == summary["id"]
    assert result["report"] == {**report, "revision": revision}
    notice, = result["additional_diagnostics"]
    assert notice["code"] == "UNKNOWN_MODEL_VERSION"


def test_identical_reports_of_different_revisions_are_independently_readable(tmp_path, monkeypatch):
    store = Store(tmp_path)
    first = store.save(example("led-circuit"), None)["revision"]
    second = "b" * 32
    body = json.dumps({"x": [1]})
    monkeypatch.setattr(lab_results.time, "time", lambda: 1000.0)
    lab_results.remember(store, "led-circuit", first, "agent", body)
    monkeypatch.setattr(lab_results.time, "time", lambda: 2000.0)
    lab_results.remember(store, "led-circuit", second, "agent", body)
    rows = lab_results.list_results(store, "led-circuit")
    assert len(rows) == 2
    assert rows[0]["id"] != rows[1]["id"]
    for row in rows:
        result = lab_results.get_result(store, "led-circuit", row["id"])
        assert result["revision"] == row["revision"]
        assert result["created"] == row["created"]
        assert result["report"]["revision"] == row["revision"]


def test_result_routes_and_simulation(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    client.headers["Authorization"] = "Bearer secret"
    url = "/api/projects/led-circuit/lab/results"
    assert client.get(url).json() == {"results": []}
    assert not (store.evidence_dir("led-circuit").parent / "lab-results").exists()
    result = run_report(store, "led-circuit", revision, {})
    summary = client.get(url).json()["results"][0]
    assert summary["source"] == "agent"
    assert client.get(f"{url}/{summary['id']}").json()["report"] == result
    assert client.get(f"{url}/bad").status_code == 404


def test_retention_deduplication_and_limit(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    name = "led-circuit"
    for i in range(129):
        lab_results.remember(store, name, revision, "cli", json.dumps({"x": [i]}))
    rows = lab_results.list_results(store, name)
    assert len(rows) == 128
    assert rows[0]["id"] == hashlib.sha256(f"{revision}\n".encode() + b'{"x": [128]}').hexdigest()
    lab_results.remember(store, name, revision, "page", json.dumps({"x": [1]}))
    rows = lab_results.list_results(store, name)
    assert len(rows) == 128
    assert rows[0]["source"] == "page"
    lab_results.remember(store, name, revision, "cli", "x" * (lab_results.MAX_REPORT + 1))
    assert len(lab_results.list_results(store, name)) == 128


def test_bulk_count_and_duplicate_cannot_evict_ordinary(tmp_path):
    store = Store(tmp_path)
    name = "led-circuit"
    revision = store.save(example(name), None)["revision"]
    ordinary = [json.dumps({"ordinary": i}) for i in range(128)]
    ordinary_ids = [lab_results.remember(store, name, revision, "agent", body) for body in ordinary]
    assert lab_results.remember(store, name, revision, "agent", ordinary[0], bulk=True) == ordinary_ids[0]
    bulk_ids = [lab_results.remember(store, name, revision, "agent", json.dumps({"bulk": i}), bulk=True)
                for i in range(513)]
    assert bulk_ids[0] not in lab_results.ids(store, name)
    assert len(lab_results.ids(store, name)) == 128 + 512
    for digest, body in zip(ordinary_ids, ordinary, strict=True):
        assert lab_results.get_result(store, name, digest)["report"] == {**json.loads(body), "revision": revision}


def test_bulk_byte_budget_does_not_evict_legacy_results(tmp_path, monkeypatch):
    import sqlite3
    import zlib

    store = Store(tmp_path)
    name = "led-circuit"
    revision = store.save(example(name), None)["revision"]
    path = lab_results._path(store, name)
    path.parent.mkdir()
    body = json.dumps({"legacy": True})
    digest = lab_results.result_id(revision, body)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE results (id TEXT PRIMARY KEY, revision TEXT, created REAL, source TEXT, summary TEXT, report BLOB)")
        db.execute("INSERT INTO results VALUES (?, ?, ?, ?, ?, ?)",
                   (digest, revision, 1, "agent", "{}", zlib.compress(body.encode())))
    bodies = [json.dumps({"bulk": str(i) * 100}) for i in range(3)]
    sizes = [len(zlib.compress(item.encode())) for item in bodies]
    monkeypatch.setattr(lab_results, "MAX_BULK_TOTAL", sum(sizes[1:]))
    assert sum(sizes) > lab_results.MAX_BULK_TOTAL
    bulk_ids = [lab_results.remember(store, name, revision, "agent", item, bulk=True) for item in bodies]
    assert lab_results.ids(store, name) == {digest, *bulk_ids[1:]}
    assert lab_results.get_result(store, name, digest)["report"] == {**json.loads(body), "revision": revision}
    for result_id, item in zip(bulk_ids[1:], bodies[1:], strict=True):
        assert lab_results.get_result(store, name, result_id)["report"] == {**json.loads(item), "revision": revision}


def test_bulk_eviction_history_cannot_displace_ordinary_history(tmp_path, monkeypatch):
    store = Store(tmp_path)
    name = "led-circuit"
    revision = store.save(example(name), None)["revision"]
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    monkeypatch.setattr(lab_results, "MAX_BULK_RESULTS", 1)
    ordinary = lab_results.remember(store, name, revision, "agent", json.dumps({"ordinary": 0}))
    lab_results.remember(store, name, revision, "agent", json.dumps({"ordinary": 1}))
    bulk = [lab_results.remember(store, name, revision, "agent", json.dumps({"bulk": i}), bulk=True)
            for i in range(502)]
    assert lab_results.was_evicted(store, name, ordinary)
    assert not lab_results.was_evicted(store, name, bulk[0])
    assert all(lab_results.was_evicted(store, name, result_id) for result_id in bulk[1:-1])
    lab_results.remember(store, name, revision, "agent", json.dumps({"bulk": 1}))
    assert not lab_results.was_evicted(store, name, bulk[1])


def test_ordinary_reuses_and_protects_a_bulk_result(tmp_path, monkeypatch):
    store = Store(tmp_path)
    name = "led-circuit"
    revision = store.save(example(name), None)["revision"]
    body = json.dumps({"x": [0]})
    digest = lab_results.remember(store, name, revision, "agent", body, bulk=True)
    lab_results.remember(store, name, revision, "page", body)
    monkeypatch.setattr(lab_results, "MAX_BULK_RESULTS", 1)
    for i in range(1, 3):
        lab_results.remember(store, name, revision, "agent", json.dumps({"x": [i]}), bulk=True)
    assert lab_results.get_result(store, name, digest)["source"] == "page"


def test_eviction_history_is_bounded_and_cleared_when_restored(tmp_path, monkeypatch):
    store, name = Store(tmp_path), "led-circuit"
    revision = store.save(example(name), None)["revision"]
    monkeypatch.setattr(lab_results, "MAX_RESULTS", 1)
    monkeypatch.setattr(lab_results, "MAX_EVICTED_RESULTS", 2)
    bodies = [json.dumps({"x": [i]}) for i in range(4)]
    digests = [lab_results.remember(store, name, revision, "cli", body) for body in bodies]
    assert not lab_results.was_evicted(store, name, digests[0])
    assert lab_results.was_evicted(store, name, digests[1])
    assert lab_results.was_evicted(store, name, digests[2])
    lab_results.remember(store, name, revision, "cli", bodies[2])
    assert not lab_results.was_evicted(store, name, digests[2])


def test_a_result_is_kept_while_another_process_holds_the_database(tmp_path):
    store, name = Store(tmp_path), "led-circuit"
    revision = store.save(example(name), None)["revision"]
    lab_results.remember(store, name, revision, "agent", json.dumps({"x": [0]}))
    hold = ("import sqlite3, sys, time\n"
            "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "db.execute('BEGIN IMMEDIATE')\n"
            "print('held', flush=True)\n"
            "time.sleep(1.5)\n")
    with subprocess.Popen([sys.executable, "-c", hold, str(lab_results._path(store, name))],
                          stdout=subprocess.PIPE, text=True) as holder:
        assert holder.stdout.readline() == "held\n"
        digest = lab_results.remember(store, name, revision, "agent", json.dumps({"x": [1]}))
    assert holder.returncode == 0
    assert digest in lab_results.ids(store, name)


def test_storage_failure_does_not_change_report(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    expected = run_report(store, "led-circuit", revision, {})

    def fail(*args, **kwargs):
        raise OSError("sensitive path")

    monkeypatch.setattr(lab_results, "remember", fail)
    assert run_report(store, "led-circuit", revision, {}) == expected
    assert [record.getMessage() for record in caplog.records] == ["Lab result storage: OSError"]


def test_private_design_is_not_stored(tmp_path, monkeypatch, caplog):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    inspect = store.inspect

    def private(*args):
        project = inspect(*args)
        project["design"]["simulation_spec"] = {"bindings": {"D1": {"model": "private-secret"}}}
        return project

    monkeypatch.setattr(store, "inspect", private)
    monkeypatch.setattr(lab, "_analyze", lambda *args: {"status": "partial"})
    assert run_report(store, "led-circuit", revision, {}) == {
        "status": "partial", "revision": revision
    }
    assert not (store.evidence_dir("led-circuit").parent / "lab-results").exists()
    assert not caplog.records


def test_list_does_not_decompress_and_read_selects_one(tmp_path, monkeypatch):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    bodies = [json.dumps({"x": [i]}) for i in range(6)]
    for body in bodies:
        lab_results.remember(store, "led-circuit", revision, "agent", body)
    digest = hashlib.sha256(f"{revision}\n".encode() + bodies[0].encode()).hexdigest()
    with monkeypatch.context() as patch:
        def fail(*args):
            raise AssertionError("listing decompressed a report")

        patch.setattr(lab_results.zlib, "decompress", fail)
        assert len(lab_results.list_results(store, "led-circuit")) == 6
    assert lab_results.get_result(store, "led-circuit", digest)["report"] == {
        **json.loads(bodies[0]), "revision": revision
    }
    with pytest.raises(FileNotFoundError):
        lab_results.get_result(store, "led-circuit", "0" * 64)


def test_summary_matches_led_report(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    report = run_report(store, "led-circuit", revision, {})
    summary = lab_results.list_results(store, "led-circuit")[0]
    assert set(summary) == {"id", "revision", "created", "source", "status", "engine", "axis", "settings",
                            "waveform_sha256", "checks", "check_status", "traces", "points", "run_seconds"}
    assert {key: summary[key] for key in ("status", "engine", "axis", "settings")} == {
        key: report[key] for key in ("status", "engine", "axis", "settings")
    }
    assert summary["waveform_sha256"] == report.get("waveform_sha256")
    assert summary["checks"] == {status: sum(c["status"] == status for c in report["checks"])
                                  for status in ("pass", "fail", "unknown")}
    assert summary["check_status"] == {c["name"]: c["status"] for c in report["checks"]}
    assert summary["traces"] == [trace["name"] for trace in report["traces"]]
    assert summary["points"] == len(report["x"])
    assert summary["revision"] == revision
    assert summary["source"] == "agent"


def test_agent_result_identity_with_and_without_storage(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.save(example("led-circuit"), None)
    monkeypatch.setattr(lab, "_analyze", lambda *args: {
        "status": "simulated", "engine": "test", "axis": "s", "settings": {"bench": "dc"},
        "x": [0], "traces": [], "checks": [],
    })
    first = submit(store, "led-circuit", None, {"bench": "dc"})
    record = {key: value for key, value in first.items() if key != "id"}
    body = (json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    assert first["id"] == hashlib.sha256(body).hexdigest()
    assert first["lab_result"] in lab_results.ids(store, "led-circuit")

    def fail(*args, **kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setattr(lab_results, "remember", fail)
    second = submit(store, "led-circuit", None, {"bench": "dc"})
    assert second["lab_result"] is None
    assert second["id"] != first["id"]
    record = {key: value for key, value in second.items() if key != "id"}
    body = (json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    assert second["id"] == hashlib.sha256(body).hexdigest()
    assert {key: value for key, value in first.items() if key not in ("id", "lab_result")} == {
        key: value for key, value in second.items() if key not in ("id", "lab_result")
    }


@pytest.mark.parametrize("name,settings", [
    ("led-circuit", {}),
    ("amplifier", {"bench": "operating-point", "corner": "nominal"}),
])
def test_run_returns_analyzed_report_with_or_without_storage(tmp_path, monkeypatch, name, settings):
    if name == "amplifier" and not shutil.which("ngspice"):
        pytest.skip("requires ngspice")
    design = (example(name) if name == "led-circuit" else
              json.loads((Path(__file__).resolve().parents[1] / "examples/amplifier/design.json").read_text()))
    store = Store(tmp_path)
    revision = store.save(design, None)["revision"]
    expected = {**lab._analyze(design, settings), "revision": revision}
    assert run_report(store, name, revision, settings) == expected

    def fail(*args, **kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setattr(lab_results, "remember", fail)
    assert run_report(store, name, revision, settings) == expected


def test_sources_through_public_entry_points(tmp_path, monkeypatch, capsys):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    name = "led-circuit"
    run_report(store, name, revision, {})
    assert lab_results.list_results(store, name)[0]["source"] == "agent"

    client = TestClient(create_app(store, "secret"), base_url="http://localhost")
    response = client.post(f"/api/projects/{name}/lab", headers={"Authorization": "Bearer secret"},
                           json={"revision": revision, "settings": {}})
    assert response.status_code == 200
    assert lab_results.list_results(store, name)[0]["source"] == "page"

    monkeypatch.setenv("TRACE_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["tracecad", "lab", name, "--settings", "{}"])
    cli.main()
    assert json.loads(capsys.readouterr().out)["revision"] == revision
    assert lab_results.list_results(store, name)[0]["source"] == "cli"


def test_total_storage_limit_evicts_oldest(tmp_path, monkeypatch):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    bodies = [json.dumps({"x": [i]}) for i in range(4)]
    sizes = [len(zlib.compress(body.encode())) for body in bodies]
    monkeypatch.setattr(lab_results, "MAX_REPORT", 100)
    monkeypatch.setattr(lab_results, "MAX_TOTAL", max(sizes) * 2)
    for body in bodies:
        lab_results.remember(store, "led-circuit", revision, "agent", body)
    rows = lab_results.list_results(store, "led-circuit")
    assert [row["id"] for row in rows] == [hashlib.sha256(f"{revision}\n".encode() + body.encode()).hexdigest()
                                           for body in reversed(bodies[-2:])]
    assert sum(sizes[-2:]) <= lab_results.MAX_TOTAL
    assert sum(sizes[-3:]) > lab_results.MAX_TOTAL


def test_results_access_and_get_does_not_create_store(identity_db, tmp_path, monkeypatch):
    from tracecad.identity.auth import bootstrap
    from tracecad.identity.db import connect

    monkeypatch.setenv("TRACE_PUBLIC_URL", "http://localhost")
    password = "synthetic test passphrase"
    bootstrap(identity_db, "owner@example.org", password, "Owner")
    store = Store(tmp_path)
    app = create_app(store, None, identity_db=identity_db)
    clients = {role: TestClient(app, base_url="http://localhost", headers={"X-Trace-Request": "1"})
               for role in ("owner", "viewer", "stranger")}
    assert clients["owner"].post("/api/auth/login", json={
        "email": "owner@example.org", "password": password,
    }).status_code == 200
    for role in ("viewer", "stranger"):
        email = f"{role}@example.org"
        invite = clients["owner"].post("/api/admin/invitations", json={"email": email}).json()
        assert clients[role].post("/api/auth/accept", json={
            "token": invite["token"], "password": password, "display_name": role,
        }).status_code == 200
        assert clients[role].post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    saved = clients["owner"].post("/api/snapshots", json={"design": example("led-circuit"), "expected": None})
    assert saved.status_code == 200
    revision = saved.json()["revision"]
    assert clients["owner"].post("/api/projects/led-circuit/members",
                                 json={"email": "viewer@example.org", "role": "viewer"}).status_code == 200
    url = "/api/projects/led-circuit/lab/results"
    folder = store.evidence_dir("led-circuit").parent / "lab-results"
    for role, status in (("owner", 200), ("viewer", 200), ("stranger", 404)):
        assert clients[role].get(url).status_code == status
        assert clients[role].get(f"{url}/{'0' * 64}").status_code == 404
        assert not folder.exists()
    response = clients["owner"].post("/api/projects/led-circuit/lab",
                                     json={"revision": revision, "settings": {}})
    assert response.status_code == 200, response.text
    summary = clients["viewer"].get(url)
    assert summary.status_code == 200
    result_id = summary.json()["results"][0]["id"]
    result = clients["viewer"].get(f"{url}/{result_id}")
    assert result.status_code == 200
    assert result.json()["report"] == response.json()
    assert clients["stranger"].get(url).status_code == 404
    assert clients["stranger"].get(f"{url}/{result_id}").status_code == 404
    with connect(identity_db) as conn:
        until(lambda: conn.execute("SELECT finished_at FROM job_usage WHERE job_kind = 'simulation:lab'").fetchone()["finished_at"])


def test_4096_points_pass_over_http_and_stay_out_of_lists_and_descriptions(tmp_path, monkeypatch):
    from tracecad import field_store

    store = Store(tmp_path)
    design = json.loads((Path(__file__).resolve().parents[1] / "examples/interconnect/plane-feed/design.json").read_text())
    name = design["name"] = "plane-feed"
    revision = store.save(design, None)["revision"]
    client = TestClient(create_app(store, None), base_url="http://localhost")
    monkeypatch.setattr(lab, "_analyze", lambda _design, settings, *_: {
        "status": "simulated", "engine": "test", "axis": "ms", "x": [0], "traces": [], "checks": [], "settings": settings,
        "waveform_sha256": "a" * 64})
    # The longest text that a number of double precision has.
    points = [";".join(f"{(index + 1) * 1.2345678901234567e-101!r},{-1.2345678901234567e-101 * (run + 1)!r}" for index in range(4096))
              for run in range(50)]
    assert len(points[0]) > 180_000
    for text in points:
        settings = {"bench": "load-step", "gen_wave": "points", "gen_net": "V5", "gen_points": text}
        answer = client.post(f"/api/projects/{name}/lab", json={"revision": revision, "settings": settings})
        assert answer.status_code == 200 and answer.json()["settings"]["gen_points"] == text
    listed = client.get(f"/api/projects/{name}/lab/results")
    assert len(listed.content) < 200_000
    entries = listed.json()["results"]
    assert len(entries) == 50
    assert all("gen_points" not in entry["settings"] and entry["settings"]["gen_points_count"] == 4096 for entry in entries)
    assert len({entry["settings"]["gen_points_sha256"] for entry in entries}) == 50, "another wave is another setting"
    newest = entries[0]["id"]
    assert client.get(f"/api/projects/{name}/lab/results/{newest}").json()["report"]["settings"]["gen_points"] == points[-1]
    assert field_store.describe(store, name, newest)["settings"] == entries[0]["settings"]
    assert lab_results.get_summary(store, name, newest)["settings"]["gen_points"] == points[-1], "the field calculation runs it again"


@pytest.mark.parametrize(("points", "count"), [("0,0;1e-3,5", 2), ("0,0;1e-3,5;", 2), (";0,0; ;1e-3,5;2e-3,0;\n", 3), ("", 0)])
def test_points_are_counted_as_the_generator_reads_them(points, count):
    assert lab_results.listed_settings({"gen_points": points})["gen_points_count"] == count


def test_summary_keeps_the_purpose_and_suite_of_a_diagnostic_run(tmp_path):
    store = saved_project(tmp_path)
    report = {"status": "simulated", "settings": {"bench": "wide"}, "checks": [], "traces": [], "x": [],
              "purpose": "diagnostic", "diagnostic_suite_digest": "d" * 64}
    digest = lab_results.remember(store, NAME, store.revision, "agent", json.dumps(report), report)
    summary = lab_results.get_summary(store, NAME, digest)
    assert (summary["purpose"], summary["diagnostic_suite_digest"]) == ("diagnostic", "d" * 64)


def test_legacy_summary_names_no_purpose():
    summary = lab_results.summary_of({"status": "simulated", "settings": {}, "checks": [], "traces": [], "x": []})
    assert "purpose" not in summary and "diagnostic_suite_digest" not in summary
