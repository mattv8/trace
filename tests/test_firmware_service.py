import base64
import hashlib
import struct
from contextlib import contextmanager

import pytest

from tracecad.firmware.service import Lab, ledger_for, read_image


class Store:
    def __init__(self, root):
        self.root = root
        self.revision = "a" * 32
        self.design = {"name": "test", "components": [
            {"ref": "U1", "mpn": "ESP32-MINI-1-N4", "pins": {"11": "signal"},
             "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"}}
        ]}

    def inspect(self, name, revision=None):
        return {"revision": revision or self.revision, "design": self.design}

    def evidence_dir(self, name):
        return self.root / "firmware-evidence"

    @contextmanager
    def firmware_write(self, name, expected, capability):
        if expected != self.revision:
            raise RuntimeError("revision conflict")
        yield self.design


def test_registration_rejects_stale_revision_before_decoding(tmp_path):
    lab = Lab(Store(tmp_path), "local")
    with pytest.raises(RuntimeError, match="revision"):
        lab.register("test", "b" * 32, "U1", "invalid")


def test_registration_and_scenario_enqueue(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    flash = b"x" * (4 * 1024 * 1024)
    result = lab.register("test", store.revision, "U1", base64.b64encode(flash).decode())
    assert result["image"] == hashlib.sha256(flash).hexdigest()
    assert read_image(tmp_path / "firmware-lab", result["image"]) == flash
    assert (tmp_path / "firmware-lab" / "images" / result["image"]).stat().st_mode & 0o777 == 0o444
    scenario = {"id": "functional", "end_ns": 100, "checks": [{"kind": "level", "gpio": 32}]}
    lab.scenario("test", store.revision, "U1", scenario)
    run = lab.run("test", store.revision, "U1", "functional")
    assert run["image"] == result["image"]
    assert lab.status("test", run["id"])["id"] == run["id"]


@pytest.mark.parametrize("image_kind", ["raw", "elf"])
def test_stm32_register_and_scripted_runs(tmp_path, image_kind):
    from test_firmware_arm_image import FLASH, elf, raw
    from test_firmware_uploads import design

    from tracecad.firmware.refusals import Refusal

    store = Store(tmp_path)
    store.design = design("test", "STM32F411CEU6",
                          footprint="Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm", pins={"15": "SIGNAL"})
    image = raw() if image_kind == "raw" else elf([(1, FLASH, FLASH, raw(), 10)], extra=bytes(524_288))
    lab = Lab(store, "local")
    assigned = lab.register("test", store.revision, "U1", base64.b64encode(image).decode())
    assert assigned["image"] == hashlib.sha256(image).hexdigest()
    assert lab.start("test", store.revision, "U1")["image"] == assigned["image"]
    lab.scenario("test", store.revision, "U1", {"id": "script", "end_ns": 100})
    for kind in ("qualification", "experiment"):
        assert lab.run("test", store.revision, "U1", "script", kind)["image"] == assigned["image"]
    with pytest.raises(Refusal, match="STM32F4 does not support live mode"):
        lab.live("test", store.revision, "U1")
    with pytest.raises(Refusal, match="single .elf or raw .bin"):
        lab.build("test", store.revision, "U1", "", "", "")


@pytest.mark.parametrize("image", [b":00000001FF\n", b"\x00" * 524_289])
def test_stm32_register_rejects_invalid_images(tmp_path, image):
    from test_firmware_uploads import design

    from tracecad.firmware.refusals import Refusal

    store = Store(tmp_path)
    store.design = design("test", "STM32F411CEU6",
                          footprint="Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm", pins={"15": "SIGNAL"})
    with pytest.raises(Refusal) as error:
        Lab(store, "local").register("test", store.revision, "U1", base64.b64encode(image).decode())
    assert error.value.code == "image-invalid"


def test_experiment_pins_source_after_assignment_changes(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    def encode(data):
        return base64.b64encode(data).decode()
    original = lab.register("test", store.revision, "U1", encode(b"a" * (4 * 1024 * 1024)))
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    source = lab.run("test", store.revision, "U1", "functional")
    lab.register("test", store.revision, "U1", encode(b"b" * (4 * 1024 * 1024)))
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 200})
    experiment = lab.run("test", store.revision, "U1", "functional",
                         kind="experiment", source_run=source["id"])
    assert experiment["image"] == original["image"]
    assert experiment["scenario"] == source["scenario"]
    assert experiment["digest"] == source["digest"]


@pytest.mark.parametrize("action", ["discovery", "inject"])
def test_c6_experiment_keeps_script_and_stop_but_no_interactive_gpio(tmp_path, action):
    from test_firmware_uploads import C6_MPN, assembled, esp_build, esp_design

    from tracecad.firmware.refusals import Refusal

    store = Store(tmp_path)
    store.design = esp_design("test", C6_MPN)
    module = next(part for part in store.design["components"] if part["ref"] == "U1")
    module["pins"]["6"] = "SPARE"
    lab = Lab(store, "local")
    image = assembled(esp_build(13), bootloader_offset=0)
    lab.register("test", store.revision, "U1", base64.b64encode(image).decode())
    inputs = [{"at_ns": 50, "gpio": 2, "level": 1}]
    lab.scenario("test", store.revision, "U1", {"id": "script", "end_ns": 100, "inputs": inputs})
    run = lab.run("test", store.revision, "U1", "script", "experiment")
    assert run["scenario"]["inputs"] == inputs
    ledger_for(store, "test").claim("local")
    if action == "discovery":
        assert run["injectable"] == []
        assert lab.status("test", run["id"])["injectable"] == []
    else:
        with pytest.raises(Refusal) as error:
            lab.inject("test", store.revision, run["id"], 3, 1)
        assert error.value.code == "not-injectable"
    assert lab.stop("test", run["id"]) == {"stopping": True}


def test_serial_only_scenario_allows_experiment_injection(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100, "checks": [{"kind": "serial", "contains": "ready"}],
    })
    source = lab.run("test", store.revision, "U1", "functional")
    experiment = lab.run("test", store.revision, "U1", "functional", "experiment", source["id"])
    assert experiment["injectable"] == [32]
    assert lab.status("test", experiment["id"])["injectable"] == [32]


def test_serial_checks_run_permission_even_with_unscoped_store(tmp_path, monkeypatch):
    from tracecad.identity import policy
    from tracecad.identity.context import Principal, bind

    store = Store(tmp_path)
    lab = Lab(store, "hosted")
    calls = []

    def authorize(name, capability):
        calls.append((name, capability))
        raise PermissionError("insufficient project permissions")

    monkeypatch.setattr(policy, "authorize", authorize)
    with bind(Principal("unused", "viewer", "member", "web")), pytest.raises(PermissionError):
        lab.serial("test", "a" * 32)
    assert calls == [("test", "run")]


def test_invalid_images_are_rejected(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    for encoded in ("!", base64.b64encode(b"x").decode(), "x" * (6 * 1024 * 1024)):
        with pytest.raises(ValueError):
            lab.register("test", store.revision, "U1", encoded)


def test_declared_valid_unsupported_target_can_be_registered_but_not_run(tmp_path, monkeypatch):
    store = Store(tmp_path)
    store.design["components"][0]["mcu"] = {"target": "other-mcu"}
    monkeypatch.setattr("tracecad.firmware.service.inventory", lambda design: [
        {"ref": "U1", "target": "other-mcu", "pins": {}, "issues": [], "required": ["functional"]}
    ])
    lab = Lab(store, "local")
    assignment = lab.register("test", store.revision, "U1", base64.b64encode(b"binary").decode())
    assert assignment["target"] == "other-mcu"
    with pytest.raises(ValueError, match="unsupported"):
        lab.run("test", store.revision, "U1", "functional")


def test_build_assembles_esp32_flash(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    partition = struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, 0x10000, 0x10000, b"factory", 0)
    encoded = [base64.b64encode(part).decode() for part in (b"boot", partition, b"\xe9app")]
    result = lab.build("test", store.revision, "U1", *encoded)
    image = read_image(tmp_path / "firmware-lab", result["image"])
    assert image[0x1000:0x1004] == b"boot"
    assert image[0x10000:0x10004] == b"\xe9app"


@pytest.mark.parametrize("size", [4, 8, 16])
def test_target_flash_size_and_capabilities(tmp_path, size):
    store = Store(tmp_path)
    store.design["components"][0] = {
        "ref": "U1", "mpn": f"ESP32-WROOM-32E-N{size}", "pins": {"8": "signal"},
    }
    lab = Lab(store, "local")
    target = f"esp32-wroom-32e-n{size}"
    assert lab.capabilities("test")["flash"][target] == size * 1024 * 1024
    for image_size in (4, 8, 16):
        encoded = base64.b64encode(b"x" * (image_size * 1024 * 1024)).decode()
        if size == image_size:
            lab.register("test", store.revision, "U1", encoded)
        else:
            with pytest.raises(ValueError, match=f"exactly {size} MiB for {target}"):
                lab.register("test", store.revision, "U1", encoded)


@pytest.mark.parametrize("size", [8, 16])
def test_build_uses_entire_target_flash(tmp_path, size):
    store = Store(tmp_path)
    store.design["components"][0] = {
        "ref": "U1", "mpn": f"ESP32-WROOM-32E-N{size}", "pins": {"8": "signal"},
    }
    lab = Lab(store, "local")
    offset = size * 1024 * 1024 // 2
    partition = struct.pack("<2sBBII16sI", b"\xaa\x50", 0, 0, offset, 0x10000, b"factory", 0)
    encoded = [base64.b64encode(part).decode() for part in (b"boot", partition, b"\xe9app")]
    result = lab.build("test", store.revision, "U1", *encoded)
    image = read_image(tmp_path / "firmware-lab", result["image"])
    assert len(image) == size * 1024 * 1024
    assert image[offset:offset + 4] == b"\xe9app"


def test_run_rejects_wrong_sized_stored_image(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    lab.register("test", store.revision, "U1", base64.b64encode(b"x" * (4 * 1024 * 1024)).decode())
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    ledger = ledger_for(store, "test")
    data = b"x" * (8 * 1024 * 1024)
    image = hashlib.sha256(data).hexdigest()
    (ledger.root / "images" / image).write_bytes(data)
    ledger.assign(store.revision, "U1", "esp32-mini-1-n4", image)
    with pytest.raises(ValueError, match="invalid ESP32 flash"):
        lab.run("test", store.revision, "U1", "functional")


def test_admission_uses_image_size_before_write(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    ledger = ledger_for(store, "test")
    class Account:
        def admit_bytes(self, ledger, size):
            assert size == 8 * 1024 * 1024
            assert not list((ledger.root / "images").iterdir())
    project = {"design": {"components": [{
        "ref": "U1", "mpn": "ESP32-WROOM-32E-N8", "pins": {"8": "signal"},
    }]}, "revision": store.revision, "account": Account()}
    lab._assign(ledger, project, "U1", b"x" * (8 * 1024 * 1024))


def test_trace_and_injection_are_experiment_only(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    encoded = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    lab.register("test", store.revision, "U1", encoded)
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    source = lab.run("test", store.revision, "U1", "functional")
    ledger = ledger_for(store, "test")
    ledger.claim("local")
    with pytest.raises(ValueError):
        lab.inject("test", store.revision, source["id"], 32, 1)
    ledger.finish(source["id"], "unknown", [], "test")
    run = lab.run("test", store.revision, "U1", "functional", "experiment", source["id"])
    ledger.claim("local")
    assert lab.inject("test", store.revision, run["id"], 32, 1) == {"queued": True}
    assert ledger.commands(run["id"]) == [{"gpio": 32, "level": 1}]
    ledger.append(run["id"], [{"at_ns": 1, "kind": "gpio", "gpio": 32, "level": 1}])
    assert len(lab.trace("test", run["id"])["events"]) == 1
    assert lab.results("test", run["id"])["id"] == run["id"]


def test_experiment_injectable_excludes_owned_nets_and_active_outputs(tmp_path):
    store = Store(tmp_path)
    store.design["components"][0]["pins"] = {
        "11": "script", "13": "contact-source", "15": "contact-target",
        "21": "asserted", "35": "free", "36": "free",
    }
    store.design["components"][0]["mcu"]["pads"] = {
        "32": "11", "25": "13", "27": "15", "0": "21", "3": "35", "1": "36",
    }
    lab = Lab(store, "local")
    encoded = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    lab.register("test", store.revision, "U1", encoded)
    lab.scenario("test", store.revision, "U1", {
        "id": "functional", "end_ns": 100,
        "inputs": [{"at_ns": 1, "gpio": 32, "level": 1}],
        "feedback": [{"output": 25, "input": 27, "delay_ns": 1, "inverted": False}],
        "checks": [{"kind": "level", "gpio": 0}],
    })
    source = lab.run("test", store.revision, "U1", "functional")
    run = lab.run("test", store.revision, "U1", "functional", "experiment", source["id"])
    assert run["injectable"] == [1, 3]
    ledger = ledger_for(store, "test")
    ledger.claim("local")
    ledger.claim("local")
    ledger.append(run["id"], [{"at_ns": 1, "kind": "gpio", "gpio": 3, "level": 1}])
    assert lab.status("test", run["id"])["injectable"] == []
    with pytest.raises(ValueError):
        lab.inject("test", store.revision, run["id"], 1, 1)
    ledger.append(run["id"], [{"at_ns": 2, "kind": "gpio", "gpio": 3, "level": "Z"}])
    assert lab.status("test", run["id"])["injectable"] == [1, 3]
    assert lab.inject("test", store.revision, run["id"], 1, 1) == {"queued": True}


def test_image_archive_capacity_preserves_existing_images(tmp_path, monkeypatch):
    monkeypatch.setattr("tracecad.firmware.service.MAX_IMAGES", 1)
    store = Store(tmp_path)
    lab = Lab(store, "local")
    first = base64.b64encode(b"a" * (4 * 1024 * 1024)).decode()
    second = base64.b64encode(b"b" * (4 * 1024 * 1024)).decode()
    assignment = lab.register("test", store.revision, "U1", first)
    assert lab.register("test", store.revision, "U1", first) == assignment
    with pytest.raises(ValueError, match="capacity"):
        lab.register("test", store.revision, "U1", second)
    assert read_image(tmp_path / "firmware-lab", assignment["image"]) == b"a" * (4 * 1024 * 1024)


def test_read_image_verifies_hash_and_rejects_paths(tmp_path):
    image = b"firmware"
    digest = hashlib.sha256(image).hexdigest()
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / digest).write_bytes(image)
    assert read_image(tmp_path, digest) == image
    with pytest.raises(ValueError):
        read_image(tmp_path, "../firmware")
    (tmp_path / "images" / digest).write_bytes(b"tampered")
    with pytest.raises(ValueError):
        read_image(tmp_path, digest)


def test_registration_requests_admission_only_for_new_image(tmp_path, monkeypatch):
    from tracecad.identity import accounting

    class Denied:
        def admit_bytes(self, ledger, incoming):
            raise RuntimeError("firmware storage budget reached")

    @contextmanager
    def admission(store, name, expected, capability):
        with store.firmware_write(name, expected, capability) as design:
            yield design, Denied()

    monkeypatch.setattr(accounting, "firmware_admission", admission, raising=False)
    store = Store(tmp_path)
    lab = Lab(store, "hosted")
    encoded = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    with pytest.raises(RuntimeError, match="storage budget"):
        lab.register("test", store.revision, "U1", encoded)


def test_reclaimed_old_revision_image_can_be_registered_again(tmp_path):
    store = Store(tmp_path)
    lab = Lab(store, "local")
    original_revision = store.revision
    encoded = base64.b64encode(b"x" * (4 * 1024 * 1024)).decode()
    image = lab.register("test", original_revision, "U1", encoded)["image"]
    lab.scenario("test", original_revision, "U1", {"id": "functional", "end_ns": 100})
    run = lab.run("test", original_revision, "U1", "functional")
    ledger = ledger_for(store, "test")
    ledger.claim("local")
    ledger.append(run["id"], [{"kind": "observation"}])
    ledger.finish(run["id"], "unknown", [], "test")
    before = ledger.get(run["id"])
    store.revision = "b" * 32
    assert ledger.reclaim(store.revision, 4 * 1024 * 1024) >= 4 * 1024 * 1024
    assert ledger.get(run["id"]) == before
    assert ledger.trace(run["id"])["events"] == [{"kind": "observation"}]
    with pytest.raises(ValueError, match="image unavailable"):
        read_image(ledger.root, image)
    with pytest.raises(ValueError, match="source run configuration mismatch"):
        lab.run("test", store.revision, "U1", "functional", "experiment", run["id"])
    lab.register("test", store.revision, "U1", encoded)
    lab.scenario("test", store.revision, "U1", {"id": "functional", "end_ns": 100})
    assert lab.run("test", store.revision, "U1", "functional")["image"] == image
