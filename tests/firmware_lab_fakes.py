"""A project with firmware on its chip, and a worker whose runs go as far as the test says."""

import base64

from fastapi.testclient import TestClient

from tracecad.api import create_app
from tracecad.cli import example
from tracecad.firmware.live import session_check
from tracecad.firmware.runs import PREFIX
from tracecad.firmware.service import ledger_for
from tracecad.store import Store

NAME = "garage-controller"
SECOND = 1_000_000_000
PULSES = {"id": "functional", "end_ns": 6 * SECOND, "checks": [{"kind": "level", "gpio": 32, "level": 1}]}
LONG = {**PULSES, "id": "long-soak", "end_ns": 1200 * SECOND}


def design_with_firmware() -> dict:
    design = example(NAME)
    chip = next(component for component in design["components"] if component["ref"] == "U1")
    chip["mcu"] = {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/datasheet.pdf"}
    return design


class Project:
    """What the page asks for, as `client`, and what the worker does with it."""

    def __init__(self, store: Store, client: TestClient, revision: str, origin: str = "local"):
        self.store, self.client, self.revision, self.origin = store, client, revision, origin
        self.lab, self.firmware = f"/api/projects/{NAME}/lab", f"/api/projects/{NAME}/firmware"

    def prepare(self) -> None:
        self.post("register", flash_b64=base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
        for scenario in (PULSES, LONG):
            self.post("scenario", scenario=scenario)

    @property
    def ledger(self):
        return ledger_for(self.store, NAME)

    def ask(self, operation: str, client: TestClient | None = None, **body):
        return (client or self.client).post(f"{self.firmware}/{operation}", json={"expected": self.revision, "ref": "U1", **body})

    def post(self, operation: str, client: TestClient | None = None, **body) -> dict:
        response = self.ask(operation, client, **body)
        assert response.status_code == 200, response.text
        return response.json()

    def seen(self, run_id: str, client: TestClient | None = None) -> dict:
        response = (client or self.client).get(f"{self.lab}/runs/{PREFIX}{run_id}")
        assert response.status_code == 200, response.text
        return response.json()["run"]

    def listed(self, client: TestClient | None = None) -> list[dict]:
        return (client or self.client).get(f"{self.lab}/runs").json()["firmware"]

    def work(self, run_id: str, *, seconds: float = 132.4, reached_s: float = 412, events=(), serial: bytes = b"") -> None:
        self.ledger.claim(self.origin, run_id)
        self.ledger.record(run_id, list(events), serial)
        self.ledger.exchange(run_id, state="running", waits_for=None, seconds=seconds, reached_ns=int(reached_s * SECOND))

    def end(self, run_id: str, code: str = "DONE", status: str = "unknown") -> None:
        seconds = self.ledger.exchange(run_id)["seconds"]
        assert self.ledger.settle(run_id, code, seconds) == code
        checks = [] if code == "DONE" else [session_check(code.lower(), int(seconds * 1000))]
        self.ledger.finish(run_id, status, checks, "emulator:test")


def local_project(root) -> Project:
    store = Store(root)
    revision = store.save(design_with_firmware(), None)["revision"]
    project = Project(store, TestClient(create_app(store, None), base_url="http://localhost"), revision)
    project.prepare()
    return project


def use_worker(monkeypatch) -> None:
    """A hosted worker is there for whoever asks."""
    from tracecad.firmware import presence

    monkeypatch.setattr(presence, "places", lambda _root, origin: 7 if origin == "hosted" else 0)


def pin_events(count: int, step_ns: int = 40_000_000) -> list[dict]:
    return [{"at_ns": (index + 1) * step_ns, "kind": "gpio", "gpio": 32 if index % 3 else 33, "level": index % 2} for index in range(count)]
