import csv
import io
import json
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient
from test_submission import passive_design

from tracecad import first_article, worker
from tracecad.api import create_app
from tracecad.jobs import Jobs
from tracecad.store import Store


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_native_first_article_separates_installation_and_built_board_work(tmp_path):
    design = passive_design()
    design["project_footprints"] = {"divider": {
        "source": "Synthetic axial fixture, drawing 1",
        "courtyard": {"x": -1.2, "y": -2, "width": 10, "height": 4},
        "outline": {"x": 0.7, "y": -1.25, "width": 6.2, "height": 2.5},
        "pads": [{"number": number, "x": x, "y": 0, "width": 1.6, "height": 1.6, "shape": "circle", "drill": 0.8}
                 for number, x in (("1", 0), ("2", 7.62))],
    }}
    design["components"][1]["footprint"] = "Project:divider"
    design["components"].extend([
        {"ref": "H1", "value": "Mounting hole", "footprint": "MountingHole:MountingHole_3.2mm_M3",
         "pins": {}, "x": 32, "y": 23, "assembly": "board-only"},
        {"ref": "TP1", "value": "Probe", "footprint": "TestPoint:TestPoint_Pad_D1.5mm",
         "pins": {"1": "OUT"}, "x": 24, "y": 13, "assembly": "board-only"},
        {"ref": "FID1", "value": "Mark", "footprint": "Fiducial:Fiducial_1mm_Mask2mm",
         "pins": {}, "x": 34, "y": 5, "assembly": "board-only"},
    ])
    design["silkscreen"] = [{"id": "fixture", "text": "FIXTURE", "x": 25, "y": 4}]
    design["evidence"].extend([
        {"id": "footprint-divider", "category": "decision", "text": "Matched pad centres and drill",
         "status": "resolved", "source": "Synthetic drawing 1"},
        {"id": "built-board", "category": "measurement", "text": "Measure assembled output",
         "status": "open", "disposition": {"needs": "built-board", "responsible": "Test operator",
                                             "action": "Measure output", "limit": "2.4 to 2.6 V"}},
        {"id": "installation", "category": "measurement", "text": "Verify installation",
         "status": "open"},
    ])
    store = Store(tmp_path / "store")
    project = store.save(design, None)

    def run(project, directory, *, prototype):
        approval = {
            **first_article.proposal(project["design"], project["revision"], {}),
            "approved_by": "synthetic test owner", "approved_at": "2026-01-01T00:00:00Z",
        }
        return worker.run_job(
            store.source(project["name"], project["revision"]), tmp_path / directory, "manufacturing",
            project["findings"], revision=project["revision"], first_article=approval if prototype else None,
        )

    blocked = run(project, "blocked", prototype=True)
    assert blocked["gate"]["status"] == "blocked", blocked
    assert any("installation" in str(item) for item in blocked["gate"]["blockers"])

    updated = project["design"]
    installation = next(item for item in updated["evidence"] if item["id"] == "installation")
    installation.update(status="resolved", source="Synthetic installation measurement", result="pass")
    project = store.save(updated, project["revision"])
    production = run(project, "production", prototype=False)
    assert production["gate"]["status"] == "eligible", production
    assert any("built-board" in str(item) for item in production["gate"]["advisories"])

    name, revision = project["name"], project["revision"]
    jobs = Jobs(store)
    client = TestClient(create_app(store, "fixture"), base_url="http://localhost",
                        headers={"Authorization": "Bearer fixture", "X-Trace-Request": "1"})
    base = f"/api/projects/{name}"
    proposal = client.get(f"{base}/first-article").json()
    assert proposal.pop("can_approve") is False
    assert proposal.pop("requires_first_article") is True
    # The identity tests cover the web-only approval operation. Here we exercise the worker's
    # persisted side of that boundary against a real native export and its download.
    proposal.update(approved_by="Synthetic test owner", approved_at="2026-01-01T00:00:00Z")
    approval_path = store.job_dir(name, "0" * 32).parent / ".first-article.json"
    approval_path.parent.mkdir(exist_ok=True)
    approval_path.write_text(json.dumps(proposal))
    response = client.post(f"{base}/jobs", json={"revision": revision, "kind": "manufacturing", "release": "first_article"})
    assert response.status_code == 200, response.text
    job_id = response.json()["id"]
    assert jobs.run_once()
    prototype = jobs.get(name, job_id)
    assert prototype["gate"]["status"] == "eligible", prototype["gate"]["blockers"]
    assert prototype["gate"]["excluded"] == ["FID1", "H1", "TP1"]
    url = f"{base}/jobs/{job_id}/files/pcbway-first-article.zip"
    assert client.get(url.replace("first-article", "submission")).status_code == 404
    download = client.get(url)
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        names = archive.namelist()
        assert any("silkscreen" in name.lower() for name in names)
        assert "first article" in archive.read("pcbway-checklist.md").decode().lower()
        assert json.loads(archive.read("first-article.json"))["approval"] == proposal
        for filename in ("pcbway-bom.csv", "pcbway-cpl.csv"):
            rows = list(csv.reader(io.StringIO(archive.read(filename).decode())))
            refs = {ref.strip() for row in rows[1:] for ref in row[0].split(",")}
            assert refs == {"R1", "R2", "R3"}
            if filename == "pcbway-bom.csv":
                assert any("Project:divider" in row for row in rows)
    approval_path.unlink()
    assert client.get(url).status_code == 404
    assert not jobs.get(name, job_id)["gate"]["submission_files"]
