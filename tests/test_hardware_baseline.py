import hashlib
import json
import shutil
from pathlib import Path

import pytest
from lab_submit import submit

from tracecad.cli import example
from tracecad.sim import tools
from tracecad.store import Store

BASELINE = Path(__file__).parent / "hardware_baseline" / "opener-spec.json"


def test_baseline_inventory_and_provenance():
    assert hashlib.sha256(BASELINE.read_bytes()).hexdigest() == (
        "f3683c99304c659f803675fd3c6487b7627e0a54553994aafc1c4421ef39905a"
    )
    spec = json.loads(BASELINE.read_text())
    assert sum(len(bench.get("corners", [])) or 1 for bench in spec["testbenches"]) == 16
    assert len(spec["requirements"]) == 8
    assert all("http" in text for text in spec["requirements"].values())
    assert "simulation_spec" not in example("garage-controller")


@pytest.mark.skipif(not shutil.which("ngspice"), reason="ngspice required")
def test_baseline_runs_and_preserves_results_when_json_is_reordered(tmp_path, original_garage):
    original = json.loads(BASELINE.read_text())
    reordered = json.loads(json.dumps(original, sort_keys=True))
    original_results = run_baseline(Store(tmp_path / "original"), original_garage, original)
    reordered_results = run_baseline(Store(tmp_path / "reordered"), original_garage, reordered)
    assert len(original_results) == 16
    expected = {(bench["id"], corner["id"])
                for bench in original["testbenches"]
                for corner in (bench.get("corners") or [{"id": "nominal"}])}
    assert set(original_results) == expected
    declared = {bench["id"]: sorted(assertion["id"] for assertion in bench["assertions"])
                for bench in original["testbenches"]}
    for (bench, _), (_, checks) in original_results.items():
        assert sorted(check["name"] for check in checks) == declared[bench]
    assert original_results == reordered_results
    assert not [
        (case, check["name"])
        for case, (_, checks) in original_results.items()
        for check in checks
        if check["status"] != "pass"
    ]


def run_baseline(store, design, spec):
    saved = store.save(design, None)
    revision = tools.testbench_apply(store, "garage-controller", saved["revision"], spec)["revision"]
    info = tools.inspect_design(store, "garage-controller", revision)
    results = {}
    for bench in info["benches"]:
        for corner in bench["corners"]:
            result = submit(store, "garage-controller", revision, {"bench": bench["id"], "corner": corner})
            assert result["status"] == "simulated", (bench["id"], corner, result.get("diagnostics"))
            results[(bench["id"], corner)] = result["compiled_sha256"], result["checks"]
    return results
