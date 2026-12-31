"""The build's own record (build.json, written by tools/esp32/firmware) read for the subject of a record."""

import hashlib
import importlib.util
import json
import runpy
import sys
from pathlib import Path

import pytest

from tracecad.esp32 import record as records

COMMIT = "25a914677e80ea7dbf87eb57dd820128aa368d0e"
OUTPUTS = {"firmware.bin": b"firmware", "firmware.elf": b"elf", "bootloader.bin": b"boot",
           "partitions.bin": b"partitions"}


def project_record(tmp_path, monkeypatch, image, profile=None, *, env="board", subject="firmware-image",
                   profile_name="project-production"):
    path = Path(__file__).resolve().parents[1] / "tools/esp32/firmware/container/record_build.py"
    spec = importlib.util.spec_from_file_location("project_recorder", path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    build = build_dir(tmp_path)
    (build / "firmware.bin").write_bytes(image)
    work = tmp_path / "work"
    work.mkdir()
    if profile is not None:
        (work / "trace-production-profile.json").write_text(json.dumps(profile))
    pin_dir = tmp_path / "pins"
    pin_dir.mkdir()
    lock = pin_dir / "platformio-ci.lock"
    for name in ("esptool-ci.txt", "install_toolchain.py", "linux-arm64.json", "platformio-ci.lock",
                 "requirements-ci.txt", "requirements-pio.txt"):
        (pin_dir / name).write_text("" if name == lock.name else name + "\n")
    provenance = tmp_path / "provenance.json"
    provenance.write_text("[]")
    out = build / "build.json"
    argv = ["record_build", "--build-dir", str(build), "--lock", str(lock), "--source-file", str(tmp_path / "src"),
            "--out", str(out), "--profile", profile_name, "--env", env, "--commit", COMMIT,
            "--verified", "true", "--arch", "amd64", "--tool-sha256", "1" * 64,
            "--base-image", "base", "--subject", subject, "--provenance", str(provenance),
            "--profile-json", str(tmp_path / "none"), "--profile-ini", str(tmp_path / "none"),
            "--work", str(work)]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(module.importlib.metadata, "version", lambda _: "1")
    return module.main(), out


PROJECT_PROFILE = {"pio_env": "board", "version_marker": "version:", "target_marker": "target:"}
PROJECT_IMAGE = b"version:1.2.3\0target:board-one\0"


@pytest.mark.parametrize("changes", [
    {"production_pins_sha256": None},
    {"production_profile_sha256": None},
    {"firmware_version": "2.0.0"},
    {"manifest_target": "other"},
    {"firmware_version_from": "unknown"},
    {"manifest_target_from": "source-literal"},
    {"source_commit_verified": False},
    {"subject": "test-key-image"},
    {"pio_env": "other"},
    {"production_profile": None},
    {"production_profile": {**PROJECT_PROFILE, "pio_env": "other"}},
    {"production_pins_sha256": "not-a-digest"},
])
def test_project_production_reader_refuses_inconsistent_receipt(tmp_path, monkeypatch, changes):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, PROJECT_PROFILE)
    assert code == 0
    data = json.loads(out.read_text())
    data.update(changes)
    out.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        records.read_build_record(out.parent, COMMIT)


@pytest.mark.parametrize("image", [
    b"version:1.2.3\0version:1.2.3\0target:board-one\0",
    b"version:1.2.3\0target:board-one\0target:board-one\0",
    b"version:1.2.3\0target:BAD\0",
    b"version:1.2.3\0target:board-one",
])
def test_project_production_reader_checks_markers_in_hashed_image(tmp_path, monkeypatch, image):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, PROJECT_PROFILE)
    assert code == 0
    data = json.loads(out.read_text())
    (out.parent / "firmware.bin").write_bytes(image)
    data["outputs"]["firmware.bin"]["sha256"] = hashlib.sha256(image).hexdigest()
    out.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        records.read_build_record(out.parent, COMMIT)


@pytest.mark.parametrize("field", ["production_profile", "production_profile_sha256", "production_pins_sha256"])
@pytest.mark.parametrize("null_value", [False, True])
def test_production_fields_are_refused_on_other_profiles(tmp_path, monkeypatch, field, null_value):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, PROJECT_PROFILE)
    assert code == 0
    data = json.loads(out.read_text())
    for name in ("production_profile", "production_profile_sha256", "production_pins_sha256"):
        if name != field:
            del data[name]
    if null_value:
        data[field] = None
    data["profile"] = "tinypico"
    data["firmware_version"] = "2.0.0"
    out.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="production"):
        records.read_build_record(out.parent, COMMIT)


def test_project_production_record_uses_image_values_and_profile_identity(tmp_path, monkeypatch):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, PROJECT_PROFILE)
    assert code == 0
    data = json.loads(out.read_text())
    assert (data["firmware_version"], data["manifest_target"]) == ("1.2.3", "board-one")
    assert data["pins_from_tool_lock"] == {"toolchain": "tool-lock", "wheels": []}
    pin_bytes = b"".join(path.name.encode() + b"\0" + path.stat().st_size.to_bytes(8, "big") + path.read_bytes()
                         for path in sorted((tmp_path / "pins").iterdir()))
    assert data["production_pins_sha256"] == hashlib.sha256(pin_bytes).hexdigest()
    assert data["production_profile_sha256"] == hashlib.sha256(
        (json.dumps(PROJECT_PROFILE, sort_keys=True) + "\n").encode()).hexdigest()
    assert data["production_profile"] == PROJECT_PROFILE
    found = records.read_build_record(out.parent, COMMIT)
    assert (found.firmware_version, found.manifest_target) == ("1.2.3", "board-one")


@pytest.mark.parametrize("image", [
    b"target:board\0", b"version:1.2.3\0", b"version:01.2.3\0target:board\0",
    b"version:1.2.3\0version:1.2.3\0target:board\0",
    b"version:1.2.3\0target:board\0target:board\0",
    b"version:1.2.3\0target:board", b"version:1.2.3\0target:BAD\0",
])
def test_project_production_rejects_missing_malformed_or_repeated_markers(tmp_path, monkeypatch, image):
    code, out = project_record(tmp_path, monkeypatch, image, PROJECT_PROFILE)
    assert code == 1 and not out.exists()


@pytest.mark.parametrize("profile,env", [(None, "board"), (PROJECT_PROFILE, "different"),
                                        ({**PROJECT_PROFILE, "version_marker": ""}, "board")])
def test_project_production_requires_matching_valid_profile(tmp_path, monkeypatch, profile, env):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, profile, env=env)
    assert code == 1 and not out.exists()


def test_legacy_production_ignores_project_profile_file(tmp_path, monkeypatch):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, {}, profile_name="tinypico")
    assert code == 0
    data = json.loads(out.read_text())
    assert "production_profile_sha256" not in data
    assert "production_pins_sha256" not in data
    assert data["pins_from_tool_lock"] == {"toolchain": "firmware-lock", "wheels": []}


def test_project_production_rejects_overlapping_repeated_prefix(tmp_path, monkeypatch):
    profile = {**PROJECT_PROFILE, "version_marker": "11"}
    code, out = project_record(tmp_path, monkeypatch, b"111.2.3\0target:board\0", profile)
    assert code == 1 and not out.exists()


def test_project_production_rejects_wrong_subject(tmp_path, monkeypatch):
    code, out = project_record(tmp_path, monkeypatch, PROJECT_IMAGE, PROJECT_PROFILE, subject="test-key-image")
    assert code == 1 and not out.exists()


@pytest.mark.parametrize(("word", "profile", "kind"), [
    ("profile-image", "mini", "profile-image"),
    ("firmware-image", "tinypico", "production-image"),
    ("fixture", "garage-fixture", "fixture"),
    ("test-key-image", "another-board", "test-key-image"),
])
def test_build_subject_kind_and_profile(tmp_path, word, profile, kind):
    data = fixture_record(profile=profile) if word == "fixture" else record_for(subject=word, profile=profile)
    found = records.read_build_record(build_dir(tmp_path, record=data), COMMIT)
    assert (found.kind, found.profile) == (kind, profile)


@pytest.mark.parametrize("profile", [None, "", "Bad", "a/b", "a" * 65])
def test_build_record_requires_a_valid_profile(tmp_path, profile):
    build = build_dir(tmp_path, record=record_for(subject="firmware-image", profile=profile))
    with pytest.raises(ValueError, match="profile"):
        records.read_build_record(build, COMMIT)


def test_build_record_requires_a_profile_field(tmp_path):
    data = record_for()
    data.pop("profile", None)
    with pytest.raises(ValueError, match="profile"):
        records.read_build_record(build_dir(tmp_path, record=data), COMMIT)


def test_subject_mapping_covers_the_build_tools_words():
    path = Path(__file__).resolve().parents[1] / "tools/esp32/firmware/container/pins.py"
    assert set(runpy.run_path(str(path))["SUBJECTS"]) <= set(records.RECORD_SUBJECTS)



def build_dir(tmp_path, *, record=None):
    build = tmp_path / "build"
    build.mkdir()
    for name, data in OUTPUTS.items():
        (build / name).write_bytes(data)
    if record is not None:
        (build / "build.json").write_text(json.dumps(record), encoding="utf-8")
    return build


def record_for(**changes):
    fields = {
        "source_commit": COMMIT, "source_commit_verified": True, "source_dirty": False, "profile": "tinypico",
        "tool_content_sha256": "f" * 64,
        "outputs": {name: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                    for name, data in OUTPUTS.items()},
    }
    fields.update(changes)
    return fields


def test_oversized_build_record_is_not_parsed(tmp_path, monkeypatch):
    build = build_dir(tmp_path)
    (build / "build.json").write_bytes(b"[" + b" " * (records.BUILD_RECORD_LIMIT - 1) + b"]")
    monkeypatch.setattr(records, "_json_loads", lambda _: pytest.fail("parser was called"))
    with pytest.raises(ValueError, match="build record is unreadable"):
        records.read_build_record(build, COMMIT)


def test_oversized_build_output_refused(tmp_path, monkeypatch):
    build = build_dir(tmp_path, record=record_for())
    with (build / "firmware.bin").open("wb") as output:
        output.truncate(33)
    monkeypatch.setattr(records, "FLASH_PART_LIMIT", 32, raising=False)
    with pytest.raises(ValueError, match="input is too large"):
        records.read_build_record(build, COMMIT)


@pytest.mark.parametrize(("field", "value", "message"), [
    ("subject", [], "unknown subject kind"),
    ("profile", None, "profile"),
    ("outputs", {**record_for()["outputs"],
                 "firmware.bin": {**record_for()["outputs"]["firmware.bin"], "sha256": "not a digest"}}, "output"),
])
def test_invalid_build_fields_are_refused_before_hashing(tmp_path, monkeypatch, field, value, message):
    build = build_dir(tmp_path, record=record_for(**{field: value}))
    monkeypatch.setattr(records, "_hash_file", lambda *args, **kwargs: pytest.fail("hashed output"))
    with pytest.raises(ValueError, match=message):
        records.read_build_record(build, COMMIT)


@pytest.mark.parametrize("version", ["01.2.3", "1.02.3", "1.2.03", "00.0.0"])
def test_build_record_rejects_leading_zero_versions(tmp_path, version):
    build = build_dir(tmp_path, record=record_for(firmware_version=version, firmware_version_from="image-marker"))
    with pytest.raises(ValueError, match="build record names a malformed firmware version"):
        records.read_build_record(build, COMMIT)


@pytest.mark.parametrize("version", ["0.0.0", "1.1.0", "9999.9999.9999"])
def test_build_record_accepts_canonical_versions(tmp_path, version):
    build = build_dir(tmp_path, record=record_for(firmware_version=version, firmware_version_from="image-marker"))
    assert records.read_build_record(build, COMMIT).firmware_version == version


def test_extra_manifest_controller_is_refused_before_hashing(tmp_path, monkeypatch):
    data = fixture_record()
    data["controller_sources"]["extra.cpp"] = "a" * 64
    build = build_dir(tmp_path, record=data)
    monkeypatch.setattr(records, "_hash_file", lambda *args, **kwargs: pytest.fail("hashed output"))
    with pytest.raises(ValueError, match="incorrect controller sources"):
        records.read_build_record(build, COMMIT)


def test_output_hash_reads_in_bounded_chunks(tmp_path, monkeypatch):
    path = tmp_path / "firmware.elf"
    with path.open("wb") as output:
        output.truncate(2 * 1024 * 1024 + 1)
    original = records.os.fdopen
    sizes = []

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def fileno(self):
            return self.stream.fileno()

        def read(self, size=-1):
            sizes.append(size)
            return self.stream.read(size)

    monkeypatch.setattr(records.os, "fdopen", lambda *args: Reader(original(*args)))
    records._hash_file(path, limit=3 * 1024 * 1024)
    assert sizes and all(0 < size <= 1024 * 1024 for size in sizes)


def test_a_matching_record_gives_the_verified_claim_and_names_its_bytes(tmp_path):
    build = build_dir(tmp_path, record=record_for())
    found = records.read_build_record(build, COMMIT)
    assert found is not None
    assert found.source_commit_verified is True and found.kind is None
    assert found.tool_content_sha256 == "f" * 64
    assert found.sha256 == hashlib.sha256((build / "build.json").read_bytes()).hexdigest()


def test_legacy_record_has_no_acceptance_profile(tmp_path):
    found = records.read_build_record(build_dir(tmp_path, record=record_for()), COMMIT)
    assert found.acceptance_profile is None


def test_profile_fixture_without_acceptance_profile_is_refused(tmp_path):
    data = fixture_record(profile="fixture-profile-rmt")
    with pytest.raises(ValueError, match="acceptance profile"):
        records.read_build_record(build_dir(tmp_path, record=data), COMMIT)


def test_legacy_record_with_acceptance_profile_is_refused(tmp_path):
    data = fixture_record(acceptance_profile={"sha256": "a" * 64})
    with pytest.raises(ValueError, match="acceptance profile"):
        records.read_build_record(build_dir(tmp_path, record=data), COMMIT)


@pytest.mark.parametrize("sidecar", ["file", "symlink", "dangling"])
@pytest.mark.parametrize("kind", ["fixture", "firmware-image"])
def test_legacy_record_refuses_acceptance_sidecar(tmp_path, sidecar, kind):
    data = fixture_record() if kind == "fixture" else record_for(subject=kind)
    build = build_dir(tmp_path, record=data)
    path = build / "acceptance.json"
    if sidecar == "file":
        path.write_text("{}")
    else:
        path.symlink_to(build / ("firmware.bin" if sidecar == "symlink" else "missing"))
    with pytest.raises(ValueError, match="acceptance profile"):
        records.read_build_record(build, COMMIT)


@pytest.mark.parametrize("tamper", [None, "profile", "profile-whitespace", "source", "extra", "symlink", "commit",
                                     "missing-profile", "profile-symlink", "declaration", "pio-missing", "pio-other"])
def test_profile_fixture_reads_bound_profile_and_sources(tmp_path, tamper):
    from tracecad.esp32.acceptance_profile import parse_profile

    example = Path(__file__).resolve().parents[1] / "firmware/esp32_profile_example"
    raw = (example / "acceptance.json").read_bytes()
    profile = parse_profile(raw)
    files = {name: (example / name).read_bytes() for name in profile.sources}
    data = record_for(subject="fixture", profile="fixture-profile-rmt", pio_env="native-rmt",
                      fixture_commit=COMMIT, fixture_commit_verified=True,
                      controller_sources={name: hashlib.sha256(content).hexdigest() for name, content in files.items()},
                      acceptance_profile={"sha256": profile.sha256, "file_sha256": hashlib.sha256(raw).hexdigest()})
    build = build_dir(tmp_path, record=data)
    (build / "acceptance.json").write_bytes(raw)
    for name, content in files.items():
        path = build / "sources" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    if tamper == "profile":
        (build / "acceptance.json").write_bytes(raw.replace(b"50000000", b"40000000"))
    elif tamper == "profile-whitespace":
        (build / "acceptance.json").write_bytes(raw + b" ")
    elif tamper == "source":
        (build / "sources" / profile.sources[0]).write_bytes(b"changed")
    elif tamper == "extra":
        (build / "sources" / "extra.cpp").write_bytes(b"extra")
    elif tamper == "symlink":
        source = build / "sources" / profile.sources[0]
        source.unlink()
        source.symlink_to(example / profile.sources[0])
    elif tamper == "commit":
        data["fixture_commit"] = "a" * 40
        (build / "build.json").write_text(json.dumps(data), encoding="utf-8")
    elif tamper == "missing-profile":
        (build / "acceptance.json").unlink()
    elif tamper == "profile-symlink":
        (build / "acceptance.json").unlink()
        (build / "acceptance.json").symlink_to(example / "acceptance.json")
    elif tamper == "declaration":
        data["controller_sources"] = {}
        (build / "build.json").write_text(json.dumps(data), encoding="utf-8")
    elif tamper in ("pio-missing", "pio-other"):
        if tamper == "pio-missing":
            del data["pio_env"]
        else:
            data["pio_env"] = "another-env"
        (build / "build.json").write_text(json.dumps(data), encoding="utf-8")
    if tamper:
        with pytest.raises(ValueError):
            records.read_build_record(build, COMMIT)
        return
    found = records.read_build_record(build, COMMIT)
    assert found.acceptance_profile == profile
    assert found.validated_sources == data["controller_sources"]


def test_no_record_is_none_so_the_claim_stays_unverified(tmp_path):
    assert records.read_build_record(build_dir(tmp_path), COMMIT) is None


def test_a_record_for_another_source_commit_is_refused(tmp_path):
    build = build_dir(tmp_path, record=record_for(source_commit="a" * 40))
    with pytest.raises(ValueError, match="another source commit"):
        records.read_build_record(build, COMMIT)


def test_an_output_that_differs_from_its_record_is_refused(tmp_path):
    build = build_dir(tmp_path, record=record_for())
    (build / "firmware.bin").write_bytes(b"changed")
    with pytest.raises(ValueError, match="does not match its build record"):
        records.read_build_record(build, COMMIT)


def test_a_missing_output_entry_is_refused(tmp_path):
    record = record_for()
    del record["outputs"]["partitions.bin"]
    with pytest.raises(ValueError):
        records.read_build_record(build_dir(tmp_path, record=record), COMMIT)


def test_the_test_key_subject_is_read_as_a_test_key_image(tmp_path):
    build = build_dir(tmp_path, record=record_for(subject="test-key-image", source_commit_verified=False))
    found = records.read_build_record(build, COMMIT)
    assert found.kind == "test-key-image" and found.source_commit_verified is False


def test_an_unknown_subject_kind_is_refused(tmp_path):
    build = build_dir(tmp_path, record=record_for(subject="made-up"))
    with pytest.raises(ValueError):
        records.read_build_record(build, COMMIT)


def test_a_non_boolean_verification_is_refused(tmp_path):
    build = build_dir(tmp_path, record=record_for(source_commit_verified="yes"))
    with pytest.raises(ValueError):
        records.read_build_record(build, COMMIT)


def test_an_unreadable_record_is_refused(tmp_path):
    build = build_dir(tmp_path)
    (build / "build.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        records.read_build_record(build, COMMIT)


CONTROLLERS = {"relay_controller.cpp": b"// main\n", "relay_controller.h": b"// header\n",
               "pulse_state.h": b"// config\n"}


def fixture_record(**changes):
    controllers = {name: hashlib.sha256(data).hexdigest() for name, data in CONTROLLERS.items()}
    return record_for(subject="fixture", fixture_commit="e" * 40, controller_sources=controllers, **changes)


def sources_dir(tmp_path, files=CONTROLLERS):
    directory = tmp_path / "sources"
    directory.mkdir()
    for name, data in files.items():
        (directory / name).write_bytes(data)
    return directory


@pytest.mark.parametrize(("source", "fixture", "verified"), [
    (True, True, True), (True, False, False), (False, True, False), (False, False, False),
])
def test_a_fixture_is_verified_only_when_both_flags_are_true(tmp_path, source, fixture, verified):
    build = build_dir(tmp_path, record=fixture_record(source_commit_verified=source, fixture_commit_verified=fixture))
    found = records.read_build_record(build, COMMIT)
    assert found.kind == "fixture"
    assert found.verified is verified
    assert found.source_commit_verified is source and found.fixture_commit_verified is fixture
    description = records.build_record_intervention(found).description
    assert f"source_commit_verified={'true' if source else 'false'}" in description
    assert f"fixture_commit_verified={'true' if fixture else 'false'}" in description


def test_a_fixture_without_its_fixture_flag_is_unverified(tmp_path):
    record = fixture_record(source_commit_verified=True)
    record.pop("fixture_commit_verified", None)
    found = records.read_build_record(build_dir(tmp_path, record=record), COMMIT)
    assert found.verified is False and found.fixture_commit_verified is False  # a missing flag is not verified


def test_the_firmware_image_subject_of_the_tool_is_the_production_kind(tmp_path):
    found = records.read_build_record(build_dir(tmp_path, record=record_for(subject="firmware-image")), COMMIT)
    assert found.kind == "production-image" and found.verified is True


def test_the_firmware_flag_alone_does_not_verify_a_production_build_with_a_fixture_flag(tmp_path):
    # Only fixtures have a second flag; a production record is verified by its own flag.
    found = records.read_build_record(build_dir(tmp_path, record=record_for(subject="firmware-image")), COMMIT)
    assert found.verified is found.source_commit_verified


# ---- N: a fixture's controller sources are the ones the record lists ----------------------------------------------

def fixture_build(tmp_path, **changes):
    build = build_dir(tmp_path, record=fixture_record(**changes))
    return records.read_build_record(build, COMMIT)


def test_the_fixture_sources_that_match_the_record_pass(tmp_path):
    validated = records.check_fixture_sources(fixture_build(tmp_path), sources_dir(tmp_path))
    assert validated.validated_sources == {name: hashlib.sha256(data).hexdigest() for name, data in CONTROLLERS.items()}


def test_a_changed_fixture_source_is_refused_and_the_message_names_it(tmp_path):
    with pytest.raises(ValueError, match="relay_controller.cpp differs from its build record"):
        records.check_fixture_sources(fixture_build(tmp_path),
                                      sources_dir(tmp_path, {**CONTROLLERS, "relay_controller.cpp": b"// other\n"}))


def test_an_extra_fixture_source_is_refused_and_the_message_names_it(tmp_path):
    with pytest.raises(ValueError, match="extra.cpp, which the build record does not list"):
        records.check_fixture_sources(fixture_build(tmp_path),
                                      sources_dir(tmp_path, {**CONTROLLERS, "extra.cpp": b"x"}))


def test_a_missing_fixture_source_is_refused_and_the_message_names_it(tmp_path):
    with pytest.raises(ValueError, match="pulse_state.h is missing from the sources directory"):
        records.check_fixture_sources(fixture_build(tmp_path),
                                      sources_dir(tmp_path, {"relay_controller.cpp": b"// main\n"}))


def test_a_fixture_record_without_its_controller_list_is_refused(tmp_path):
    record = fixture_record()
    del record["controller_sources"]
    build = build_dir(tmp_path, record=record)
    with pytest.raises(ValueError, match="lists no controller sources"):
        records.read_build_record(build, COMMIT)


def test_missing_controller_list_is_refused_before_any_hash(tmp_path, monkeypatch):
    data = fixture_record()
    del data["controller_sources"]
    build = build_dir(tmp_path, record=data)
    monkeypatch.setattr(records, "_hash_file", lambda *args, **kwargs: pytest.fail("hashed output"))
    with pytest.raises(ValueError, match="lists no controller sources"):
        records.read_build_record(build, COMMIT)


def test_output_list_wrong_keys_is_malformed(tmp_path):
    data = record_for()
    del data["outputs"]["firmware.bin"]
    with pytest.raises(ValueError, match="output list is malformed"):
        records.read_build_record(build_dir(tmp_path, record=data), COMMIT)


def test_fixture_source_scan_distinguishes_read_errors(tmp_path, monkeypatch):
    build = fixture_build(tmp_path)
    monkeypatch.setattr(records.os, "scandir", lambda _: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(ValueError, match="fixture sources directory cannot be read"):
        records.check_fixture_sources(build, tmp_path / "sources")


def test_the_record_intervention_says_what_was_checked_and_not_that_the_build_is_proven(tmp_path):
    (tmp_path / "production").mkdir()
    production = records.build_record_intervention(
        records.read_build_record(build_dir(tmp_path / "production", record=record_for()), COMMIT)).description
    assert "outputs' sha256 and the source commit" in production and "not signed" in production
    assert "proven" not in production and "fixture sources" not in production
    (tmp_path / "fixture").mkdir()
    fixture = records.build_record_intervention(fixture_build(tmp_path / "fixture")).description
    assert "fixture sources' sha256" in fixture and "not signed" in fixture and "proven" not in fixture


# ---- e: the running firmware version from the build's own record ----------------------------------------------------

def test_the_record_firmware_version_is_read_when_present(tmp_path):
    found = records.read_build_record(build_dir(tmp_path, record=record_for(
        firmware_version="1.2.10", firmware_version_from="image-marker")), COMMIT)
    assert found.firmware_version == "1.2.10"


def test_a_record_without_a_firmware_version_gives_none(tmp_path):
    found = records.read_build_record(build_dir(tmp_path, record=record_for()), COMMIT)
    assert found.firmware_version is None


@pytest.mark.parametrize("version", ["1.2", "v1.2.3", "1.2.3-rc1", "12345.1.1", 123, ""])
def test_a_malformed_firmware_version_is_refused(tmp_path, version):
    with pytest.raises(ValueError, match="firmware version"):
        records.read_build_record(build_dir(tmp_path, record=record_for(firmware_version=version)), COMMIT)


def test_4_a_record_without_a_source_commit_is_refused_as_having_none(tmp_path):
    with pytest.raises(ValueError, match="has no source commit"):
        records.read_build_record(build_dir(tmp_path, record=record_for(source_commit=None)), COMMIT)


def test_5_the_record_intervention_names_the_fixture_commit_and_its_verified_flag(tmp_path):
    record = records.read_build_record(build_dir(tmp_path, record=fixture_record(fixture_commit_verified=True)), COMMIT)
    description = records.build_record_intervention(record).description
    assert "e" * 40 in description and "fixture_commit_verified=true" in description


# ---- g: the fields the replacement check reads, and the version's origin ----------------------------------------------

def test_the_profile_target_test_key_and_firmware_hash_are_read(tmp_path):
    record = records.read_build_record(build_dir(tmp_path, record=record_for(
        profile="garage", manifest_target="garage-door-opener", test_key_public_sha256="8" * 64)), COMMIT)
    assert record.profile == "garage"
    assert record.manifest_target == "garage-door-opener"
    assert record.test_key_public_sha256 == "8" * 64
    assert record.firmware_image_sha256 == hashlib.sha256(OUTPUTS["firmware.bin"]).hexdigest()


def test_optional_target_and_key_are_none_when_absent(tmp_path):
    record = records.read_build_record(build_dir(tmp_path, record=record_for()), COMMIT)
    assert record.profile == "tinypico" and record.manifest_target is None and record.test_key_public_sha256 is None


@pytest.mark.parametrize(("changes", "expected"), [
    ({"firmware_version": "1.2.0", "firmware_version_from": "image-marker"}, "1.2.0"),
    ({"firmware_version": "1.2.0", "firmware_version_from": "unknown"}, None),
    ({"firmware_version": "1.2.0", "firmware_version_from": "not-applicable"}, None),
    ({"firmware_version": "1.2.0"}, None),
])
def test_the_version_is_used_only_when_its_origin_is_the_image(tmp_path, changes, expected):
    record = records.read_build_record(build_dir(tmp_path, record=record_for(**changes)), COMMIT)
    assert record.firmware_version == expected


def test_an_unknown_version_origin_is_refused(tmp_path):
    with pytest.raises(ValueError, match="firmware version origin"):
        records.read_build_record(build_dir(tmp_path, record=record_for(
            firmware_version="1.2.0", firmware_version_from="guessed")), COMMIT)
