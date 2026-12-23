"""Firmware Lab service helpers."""

import base64
import binascii
import hashlib
import json
import re
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from tracecad.esp32.flash import (
    BOOTLOADER_OFFSET,
    PARTITION_TABLE_LIMIT,
    PARTITIONS_OFFSET,
    assemble,
)
from tracecad.firmware import presence
from tracecad.firmware.chips import chip_overview, with_statements
from tracecad.firmware.inventory import (
    EMULATOR_PARTS,
    SUPPORTED_TARGETS,
    chips_to_qualify,
    inventory,
    non_programmable,
    target_module,
)
from tracecad.firmware.ledger import MAX_JSON_BYTES, Ledger
from tracecad.firmware.models import Scenario, validate_scenario
from tracecad.firmware.qualification import (
    circuit_digest,
    digest,
    evaluate,
    record_exception,
)

TARGETS = SUPPORTED_TARGETS
MAX_FLASH_BYTES = max(part["flash_bytes"] for part in EMULATOR_PARTS.values())
MAX_UNSUPPORTED_FLASH_BYTES = 4 * 1024 * 1024
UPLOAD_SLOTS = threading.BoundedSemaphore(2)
MAX_IMAGES = 64
UNAVAILABLE_MESSAGE = "Firmware runs are not available on this server."


class FirmwareUnavailable(Exception):
    """No firmware worker is alive for this origin, so a new run would wait for ever."""

    def __init__(self):
        super().__init__(UNAVAILABLE_MESSAGE)


def ledger_for(store, name: str) -> Ledger:
    return Ledger(store.evidence_dir(name).parent / "firmware-lab")


def read_image(root: Path, image: str) -> bytes:
    if not isinstance(image, str) or not re.fullmatch(r"[0-9a-f]{64}", image):
        raise ValueError("invalid image digest")
    path = root / "images" / image
    try:
        with path.open("rb") as source:
            data = source.read(MAX_FLASH_BYTES + 1)
    except OSError as error:
        raise ValueError("image unavailable") from error
    if len(data) > MAX_FLASH_BYTES or hashlib.sha256(data).hexdigest() != image:
        raise ValueError("invalid image content")
    return data


def _decode(value: str, maximum: int = MAX_FLASH_BYTES) -> bytes:
    if not isinstance(value, str) or len(value) > 4 * ((maximum + 2) // 3):
        raise ValueError("invalid or oversized image")
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("invalid base64 image") from error
    if not data or len(data) > maximum:
        raise ValueError("invalid or oversized image")
    return data


def _mcu(design: dict, ref: str) -> dict:
    rows = [row for row in inventory(design) if row["ref"] == ref]
    if len(rows) != 1:
        raise ValueError("MCU not found or ambiguous")
    return rows[0]


def _injectable(ledger: Ledger, run: dict, mcu: dict) -> list[int]:
    pins = mcu["pins"]
    scenario = run["scenario"]
    owned = {pins[str(item["gpio"])] for item in scenario["inputs"]}
    owned.update(pins[str(item["gpio"])] for item in scenario.get("analog") or [])
    owned.update(pins[str(item["gpio"])] for item in scenario["checks"] if "gpio" in item)
    for link in scenario["feedback"]:
        owned.update((pins[str(link["input"])], pins[str(link["output"])]))
    latest = {}
    cursor = 0
    while True:
        page = ledger.trace(run["id"], cursor)
        for event in page["events"]:
            if event.get("kind") == "gpio" and str(event.get("gpio")) in pins:
                latest[event["gpio"]] = event.get("level")
        if not page["more"]:
            break
        cursor = page["next"]
    owned.update(pins[str(gpio)] for gpio, level in latest.items() if level != "Z")
    return sorted(int(gpio) for gpio, net in pins.items() if net not in owned)


class Lab:
    def __init__(self, store, origin: str):
        if origin not in ("hosted", "local"):
            raise ValueError("invalid origin")
        self.store = store
        self.origin = origin

    def available(self) -> bool:
        return self.origin == "local" or presence.available(self.store.root, self.origin)

    @contextmanager
    def _write(self, name: str, expected: str, capability: str):
        from tracecad.identity.accounting import _FirmwareAccount, firmware_admission
        from tracecad.identity.context import current

        try:
            ledger = ledger_for(self.store, name)
        except (sqlite3.Error, OSError) as error:
            if self.origin == "hosted" and current() is not None:
                raise RuntimeError("firmware storage unavailable") from error
            raise
        if self.origin == "local":
            with self.store.firmware_write(name, expected, capability) as design:
                yield {"revision": expected, "design": design, "account": _FirmwareAccount()}, ledger
            return
        with firmware_admission(self.store, name, expected, capability) as (design, account):
            yield {"revision": expected, "design": design, "account": account}, ledger

    def capabilities(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        ledger = ledger_for(self.store, name)
        snapshot = ledger.snapshot(project["revision"])
        return {"revision": project["revision"], "origin": self.origin, "available": self.available(),
                "mcus": chips_to_qualify(project["design"]), "targets": list(TARGETS),
                "flash": {target: target_module(target)["flash_bytes"] for target in TARGETS},
                "non_programmable": non_programmable(project["design"]),
                "runs": ledger.recent(project["revision"]),
                "assignments": snapshot["assignments"], "scenarios": snapshot["scenarios"]}

    def chips(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        return {"revision": project["revision"], **chip_overview(project["design"])}

    def declare(self, name: str, expected: str, statements: dict) -> dict:
        project = self.store.inspect(name)
        if project["revision"] != expected:
            raise RuntimeError("revision conflict")
        saved = self.store.save(with_statements(project["design"], statements), expected)
        return {"revision": saved["revision"], "findings": saved["findings"]}

    def _assign(self, ledger: Ledger, project: dict, ref: str, data: bytes) -> dict:
        mcu = _mcu(project["design"], ref)
        if mcu["issues"]:
            raise ValueError("MCU inventory has unresolved issues")
        if mcu["target"] not in TARGETS:
            component = next(item for item in project["design"]["components"] if item["ref"] == ref)
            if not isinstance(component.get("mcu"), dict) or component["mcu"].get("target") != mcu["target"]:
                raise ValueError("unsupported MCU must be explicitly declared")
        part = target_module(mcu["target"])
        if part and len(data) != part["flash_bytes"]:
            raise ValueError(f"Flash image must be exactly {part['flash_bytes'] // (1024 * 1024)} MiB "
                             f"for {mcu['target']}")
        if not part and len(data) > MAX_UNSUPPORTED_FLASH_BYTES:
            raise ValueError("invalid or oversized image")
        image = hashlib.sha256(data).hexdigest()
        directory = ledger.root / "images"
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / image
        if destination.exists():
            read_image(ledger.root, image)
        else:
            project["account"].admit_bytes(ledger, len(data))
            if sum(1 for _ in directory.iterdir()) >= MAX_IMAGES:
                raise ValueError("image archive capacity reached")
            with tempfile.NamedTemporaryFile(dir=directory) as temp:
                temp.write(data)
                temp.flush()
                Path(temp.name).replace(destination)
        ledger.assign(project["revision"], ref, mcu["target"], image)
        return {"image": image, "target": mcu["target"], "ref": ref, "revision": project["revision"]}

    def register(self, name: str, expected: str, ref: str, flash_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            return self._assign(ledger, project, ref, _decode(flash_b64))

    def build(self, name: str, expected: str, ref: str, bootloader_b64: str,
              partitions_b64: str, firmware_b64: str) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["target"] not in TARGETS or mcu["issues"]:
                raise ValueError("unsupported or invalid MCU")
            with tempfile.TemporaryDirectory(dir=ledger.root) as directory:
                root = Path(directory)
                paths = [root / str(index) for index in range(3)]
                hashes = []
                for path, value, limit in zip(
                    paths, (bootloader_b64, partitions_b64, firmware_b64),
                    (PARTITIONS_OFFSET - BOOTLOADER_OFFSET, PARTITION_TABLE_LIMIT, MAX_FLASH_BYTES), strict=True,
                ):
                    data = _decode(value, limit)
                    path.write_bytes(data)
                    hashes.append(hashlib.sha256(data).hexdigest())
                    del data
                image = root / "flash"
                bootloader, partitions, firmware = hashes
                assemble(image, *paths, bootloader_sha256=bootloader, partitions_sha256=partitions,
                         firmware_sha256=firmware, size=target_module(mcu["target"])["flash_bytes"])
                return self._assign(ledger, project, ref, image.read_bytes())

    def scenario(self, name: str, expected: str, ref: str, scenario: dict) -> dict:
        with self._write(name, expected, "write") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                raise ValueError("unsupported or invalid MCU")
            if not isinstance(scenario, dict) or len(json.dumps(scenario, allow_nan=False).encode()) > MAX_JSON_BYTES:
                raise ValueError("invalid or oversized scenario")
            model = Scenario.model_validate(scenario)
            validate_scenario(model, mcu)
            data = model.model_dump(mode="json", exclude_none=True)
            project["account"].admit_bytes(ledger, len(json.dumps(data, allow_nan=False).encode()) + 16 * 1024)
            value = ledger.save_scenario(expected, ref, data)
            return {"digest": value, "scenario": data}

    def run(self, name: str, expected: str, ref: str, scenario_id: str,
            kind: str = "qualification", source_run: str | None = None) -> dict:
        if not self.available():
            raise FirmwareUnavailable()
        with self._write(name, expected, "run") as (project, ledger):
            mcu = _mcu(project["design"], ref)
            if mcu["issues"] or mcu["target"] not in TARGETS:
                raise ValueError("unsupported or invalid MCU")
            if kind not in ("qualification", "experiment") or (kind == "experiment") != (source_run is not None):
                raise ValueError("experiment requires a source run")
            design_hash = digest(project["design"])
            if source_run is not None:
                source = ledger.get(source_run)
                if (source["revision"], source["design_sha256"], source["ref"], source["target"],
                    source["scenario"]["id"]) != (expected, design_hash, ref, mcu["target"], scenario_id):
                    raise ValueError("source run configuration mismatch")
                scenario = source["scenario"]
                image = source["image"]
            else:
                snapshot = ledger.snapshot(expected)
                assignment = snapshot["assignments"].get(ref)
                entry = snapshot["scenarios"].get(ref, {}).get(scenario_id)
                if not assignment or assignment["target"] != mcu["target"] or not entry:
                    raise ValueError("assignment or scenario missing")
                image, scenario = assignment["image"], entry["scenario"]
            validate_scenario(Scenario.model_validate(scenario), mcu)
            if len(read_image(ledger.root, image)) != target_module(mcu["target"])["flash_bytes"]:
                raise ValueError("invalid ESP32 flash")
            project["account"].admit_run(ledger, source_run)
            with project["account"].publishing(ledger):
                run_id = project["account"].prepare_run(kind)
                run = ledger.enqueue(expected, design_hash, ref, scenario_id, kind, self.origin,
                                     source_run=source_run, circuit_sha256=circuit_digest(project["design"]),
                                     run_id=run_id)
                project["account"].enqueued()
            if source_run is not None:
                run["injectable"] = _injectable(ledger, run, mcu)
            return run

    def status(self, name: str, run_id: str) -> dict:
        ledger = ledger_for(self.store, name)
        run = ledger.get(run_id)
        if run["kind"] == "experiment":
            project = self.store.inspect(name, run["revision"])
            mcu = _mcu(project["design"], run["ref"])
            if (digest(project["design"]) != run["design_sha256"]
                    or mcu["issues"] or mcu["target"] != run["target"]):
                raise ValueError("run configuration mismatch")
            run["injectable"] = _injectable(ledger, run, mcu)
        return run

    def trace(self, name: str, run_id: str, after: int = 0, limit: int = 512) -> dict:
        return ledger_for(self.store, name).trace(run_id, after, limit)

    def serial(self, name: str, run_id: str) -> dict:
        from tracecad.identity.context import current
        from tracecad.identity.policy import authorize

        if current() is not None:
            authorize(name, "run")
        return ledger_for(self.store, name).serial(run_id)

    def results(self, name: str, run_id: str) -> dict:
        return self.status(name, run_id)

    def inject(self, name: str, expected: str, run_id: str, gpio: int, level: int) -> dict:
        with self._write(name, expected, "run") as (project, ledger):
            run = ledger.get(run_id)
            mcu = _mcu(project["design"], run["ref"])
            if (run["revision"] != expected or run["design_sha256"] != digest(project["design"])
                    or mcu["issues"] or mcu["target"] != run["target"]
                    or run["kind"] != "experiment" or type(gpio) is not int
                    or gpio not in _injectable(ledger, run, mcu)):
                raise ValueError("run or GPIO configuration mismatch")
            ledger.inject(run_id, gpio, level)
            return {"queued": True}

    def qualification(self, name: str, revision: str | None = None) -> dict:
        project = self.store.inspect(name, revision)
        return evaluate(project["design"], project["revision"],
                        ledger_for(self.store, name).snapshot(project["revision"]))

    def exception(self, name: str, expected: str, ref: str, scenario: str, kind: str,
                  reason: str, fingerprint: str, actor: str) -> dict:
        with self._write(name, expected, "share") as (project, ledger):
            if (not isinstance(reason, str) or len(reason) > 4096
                    or not isinstance(actor, str) or len(actor) > 256):
                raise ValueError("invalid exception identity or reason")
            return record_exception(ledger, project["design"], expected,
                                    ref, scenario, kind, reason, actor, fingerprint)
