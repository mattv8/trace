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
    design["components"].append({
        "ref": "H1", "value": "Mounting hole",
        "footprint": "MountingHole:MountingHole_3.2mm_M3",
        "pins": {}, "x": 32, "y": 23, "assembly": "board-only",
    })
    design["silkscreen"] = [{"id": "fixture", "text": "FIXTURE", "x": 25, "y": 4}]
    design["evidence"].extend([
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
    assert production["gate"]["status"] == "blocked", production
    assert any("built-board" in str(item) for item in production["gate"]["blockers"])

    name, revision = project["name"], project["revision"]
    jobs = Jobs(store)
    client = TestClient(create_app(store, "fixture"), base_url="http://localhost",
                        headers={"Authorization": "Bearer fixture", "X-Trace-Request": "1"})
    base = f"/api/projects/{name}"
    proposal = client.get(f"{base}/first-article").json()
    assert proposal.pop("can_approve") is False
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
    assert prototype["gate"]["excluded"] == ["H1"]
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
            assert "H1" not in {cell for row in rows for cell in row}
    approval_path.unlink()
    assert client.get(url).status_code == 404
    assert not jobs.get(name, job_id)["gate"]["submission_files"]
