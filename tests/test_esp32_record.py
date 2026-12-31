import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tracecad import evidence, pintrace
from tracecad.esp32 import record

QEMU = Path(__file__).resolve().parents[1] / "tools/esp32/qemu"


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def inputs(tmp_path):
    result = {}
    for name in ("firmware", "elf", "bootloader", "partitions", "controller"):
        path = tmp_path / name
        path.write_bytes(name.encode())
        result[name] = path
    return result


def make_subject(inputs, **changes):
    outputs = {name: sha(inputs[key].read_bytes()) for name, key in (
        ("firmware.bin", "firmware"), ("firmware.elf", "elf"),
        ("bootloader.bin", "bootloader"), ("partitions.bin", "partitions"))}
    build_record = record.BuildRecord(sha256="a" * 64, tool_content_sha256=None, source_commit_verified=True,
                                      fixture_commit_verified=True, verified=True, kind="fixture",
                                      outputs=outputs, validated_sources={"controller.cpp": sha(b"controller")})
    fields = {
        "kind": "fixture", "target": "tinypico",
        "build_record": build_record, "source_commit": "a" * 40, "source_commit_verified": True,
        "toolchain": {"idf": "4.4"},
    }
    fields.update(changes)
    return record.subject(**fields)


@pytest.fixture
def trace():
    return pintrace.PinTrace.model_validate({
        "schema": "trace.pin-trace/1", "time_base": "virtual_ns",
        "producer": {"backend": "qemu-esp32", "method": "emulated-peripheral"},
        "duration_ns": 100, "pins": [25],
        "initial": {"25": {"drive": "low", "pull": "none"}},
        "events": [], "resets": [], "audits": {}, "interventions": [], "circuit": None,
        "limitations": [],
    })


@pytest.fixture
def assembled(inputs, trace):
    scenario = evidence.Scenario(id="A1", passed=True, checks=[], runs=3,
                                 reproducibility="shape", pin_trace_sha256=pintrace.digest(trace))
    emu = evidence.Emulator(base_commit="a" * 40, patch_series_sha256="b" * 64,
                            binary_sha256="c" * 64, options=[], seed=1)
    return record.assemble(method="emulated-peripheral", subject=make_subject(inputs), emulator=emu,
                           models=[], scenarios=[scenario], interventions=[],
                           limitations=["custom", "custom", evidence.FIXED_NOT_EVIDENCE_FOR[0]],
                           created_at="2026-12-21T00:00:00+00:00")


def test_assemble_copies_network_suite(assembled):
    suite = evidence.NetworkSuite.model_validate({
        "id": "demo-suite", "title": "Demo suite", "sha256": "a" * 64, "driver_sha256": "b" * 64,
        "scenarios": [{"id": "hello", "title": "Hello", "checks": ["observed"]}],
    })
    scenario = evidence.Scenario(id="hello", passed=True, checks=[], runs=1, reproducibility="outcome",
                                 observations_sha256=["c" * 64], launch_ids=["0" * 12 + "4000" + "8" + "0" * 15])
    result = record.assemble(method="emulated-system", subject=assembled.subject, emulator=assembled.emulator,
                             models=[], scenarios=[scenario], interventions=[], created_at=assembled.created_at,
                             network_suite=suite)
    assert result.network_suite == suite
    with pytest.raises(ValueError, match="Invalid evidence"):
        record.assemble(method="emulated-peripheral", subject=assembled.subject, emulator=assembled.emulator,
                        models=[], scenarios=assembled.scenarios, interventions=[], created_at=assembled.created_at,
                        network_suite=suite)


def test_validate_checks_without_writing_and_write_uses_it(assembled, trace, tmp_path, monkeypatch):
    record.validate(assembled, [trace])
    with pytest.raises(ValueError, match="trace references"):
        record.validate(assembled, [])
    calls = []
    original = record.validate

    def spy(item, traces):
        calls.append((item, traces))
        return original(item, traces)

    monkeypatch.setattr(record, "validate", spy)
    record.write(assembled, [trace], evidence_dir=tmp_path / "evidence", pin_trace_dir=tmp_path / "traces")
    assert len(calls) == 1


def test_write_serializes_once_per_object(assembled, trace, tmp_path, monkeypatch):
    calls = []
    original = record._serialize

    def spy(*args):
        calls.append(args[0])
        return original(*args)

    monkeypatch.setattr(record, "_serialize", spy)
    record.write(assembled, [trace], evidence_dir=tmp_path / "evidence", pin_trace_dir=tmp_path / "traces")
    assert calls == [assembled, trace]


def test_subject_hashes_and_validates(inputs, tmp_path):
    result = make_subject(inputs)
    for name in ("firmware", "elf", "bootloader", "partitions"):
        assert getattr(result, f"{name}_sha256") == sha(name.encode())
    assert result.controller_sources_sha256 == {"controller.cpp": sha(b"controller")}
    assert result.silicon_variant == "emulated-esp32-dual-core"
    with pytest.raises(ValueError):
        make_subject(inputs, build_record=record.BuildRecord("a" * 64, None, True, True, True, "fixture"))
    for bad in (tmp_path / "missing", tmp_path):
        with pytest.raises((ValueError, OSError)):
            record._hash_file(bad, limit=record.FLASH_PART_LIMIT)
    empty = tmp_path / "empty"
    empty.touch()
    link = tmp_path / "link"
    link.symlink_to(inputs["firmware"])
    for bad in (empty, link):
        with pytest.raises(ValueError):
            record._hash_file(bad, limit=record.FLASH_PART_LIMIT)


def test_patch_hash_covers_order_content_and_series(tmp_path):
    series = tmp_path / "series"
    first, second = tmp_path / "a.patch", tmp_path / "b.patch"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    series.write_bytes(b"a.patch\nb.patch\n")
    initial = record.patch_series_sha256(tmp_path)
    assert initial == sha(series.read_bytes() + b"one" + b"two")
    first.write_bytes(b"changed")
    assert record.patch_series_sha256(tmp_path) != initial
    first.write_bytes(b"one")
    series.write_bytes(b"b.patch\na.patch\n")
    assert record.patch_series_sha256(tmp_path) != initial
    series.write_bytes(b"a.patch\nb.patch")
    assert record.patch_series_sha256(tmp_path) != initial
    series.write_bytes(b"")
    assert record.patch_series_sha256(tmp_path) == sha(b"")


@pytest.mark.parametrize("bound", ["count", "patch", "total"])
def test_patch_series_limits(tmp_path, monkeypatch, bound):
    monkeypatch.setattr(record, "PATCH_LIMIT", 4, raising=False)
    monkeypatch.setattr(record, "SERIES_TOTAL_LIMIT", 6 if bound == "total" else 2048, raising=False)
    (tmp_path / "a.patch").write_bytes(b"1234" if bound != "patch" else b"12345")
    (tmp_path / "b.patch").write_bytes(b"123")
    lines = {"count": b"a.patch\n" * 257, "patch": b"a.patch\n",
             "total": b"a.patch\nb.patch\n"}
    (tmp_path / "series").write_bytes(lines[bound])
    with pytest.raises(ValueError, match="Invalid patch series"):
        record.patch_series_sha256(tmp_path)


@pytest.mark.parametrize("line", ["x/y", "x\\y", "..", ".hidden", "missing", "a.patch\r"])
def test_patch_hash_rejects_invalid_entries(tmp_path, line):
    (tmp_path / "series").write_text(line + "\n")
    (tmp_path / "a.patch").write_text("content")
    with pytest.raises((ValueError, OSError)):
        record.patch_series_sha256(tmp_path)


def test_real_emulator_metadata_and_invalid_inputs(tmp_path):
    assert re.fullmatch(r"[0-9a-f]{64}", record.patch_series_sha256(QEMU / "patches"))
    result = record.emulator(QEMU, binary_sha256="a" * 64, options=["-icount"], seed=1)
    assert result.base_commit == json.loads((QEMU / "source.lock").read_text())["qemu"]["commit"]
    with pytest.raises(ValueError):
        record.emulator(QEMU, binary_sha256="bad", options=[], seed=1)
    (tmp_path / "source.lock").write_text('{"qemu":{"commit":"bad"}}')
    with pytest.raises(ValueError):
        record.emulator(tmp_path, binary_sha256="a" * 64, options=[], seed=1)


def test_models_strict_shape(tmp_path):
    path = tmp_path / "models.json"
    raw = [{"name": "rmt", "version": "1", "validation": "self-authored",
            "rules": [{"id": "test", "basis": "documented", "reference": "manual", "text": "rule"}]}]
    path.write_text(json.dumps(raw))
    assert record.models(path)[0].rules[0].id == "test"
    for text in (
        '[{"name":"a","name":"b"}]',
        json.dumps([{**raw[0], "extra": 1}]),
        json.dumps([{**raw[0], "rules": [{"id": "x", "basis": "documented", "text": "x"}]}]),
        json.dumps([{**raw[0], "rules": [{"id": "x", "basis": "wrong", "reference": "x", "text": "x"}]}]),
    ):
        path.write_text(text)
        with pytest.raises(ValueError):
            record.models(path)


def test_assemble_exclusions_and_roundtrip(assembled):
    assert assembled.not_evidence_for == [*evidence.FIXED_NOT_EVIDENCE_FOR, "custom"]
    text = json.dumps(assembled.model_dump(mode="json", by_alias=True))
    assert evidence.digest(evidence.parse(text)) == evidence.digest(assembled)
    for value in ("bad", "2026-01-01T00:00:00"):
        with pytest.raises(ValueError):
            record.assemble(method=assembled.method, subject=assembled.subject, emulator=assembled.emulator,
                            models=[], scenarios=assembled.scenarios, interventions=[], created_at=value)


def test_blob_check_reads_at_most_the_expected_length_plus_one(tmp_path, monkeypatch):
    content = b"observations"
    directory = tmp_path / "firmware-observations"
    digest = record.write_blob(content, directory=directory)
    limits = []
    original = record._read_child
    monkeypatch.setattr(record, "_read_child", lambda fd, name, limit: (limits.append(limit), original(fd, name, limit))[1])
    assert record.write_blob(content, directory=directory) == digest
    assert limits == [len(content)]
    (directory / f"{digest}.jsonl").write_bytes(content + b"!" * 100_000)
    with pytest.raises(ValueError):
        record.write_blob(content, directory=directory)


def test_write_canonical_idempotent_and_collision(tmp_path, assembled, trace):
    evidence_dir, traces_dir = tmp_path / "firmware-evidence", tmp_path / "pin-traces"
    digest = record.write(assembled, [trace], evidence_dir=evidence_dir, pin_trace_dir=traces_dir)
    file = evidence_dir / f"{digest}.json"
    text = file.read_text()
    assert text == json.dumps(assembled.model_dump(mode="json", by_alias=True), sort_keys=True, separators=(",", ":"))
    assert evidence.digest(evidence.parse(text)) == digest
    trace_file = traces_dir / f"{pintrace.digest(trace)}.json"
    assert pintrace.digest(pintrace.parse(trace_file.read_text())) == pintrace.digest(trace)
    assert record.write(assembled, [trace], evidence_dir=evidence_dir, pin_trace_dir=traces_dir) == digest
    file.write_text("different")
    with pytest.raises(ValueError):
        record.write(assembled, [trace], evidence_dir=evidence_dir, pin_trace_dir=traces_dir)
    assert file.read_text() == "different"
    assert sorted(path.name for path in evidence_dir.iterdir()) == [file.name]


def test_write_preflights_consistency_and_directories(tmp_path, assembled, trace):
    e, p = tmp_path / "evidence", tmp_path / "traces"
    for rec, traces in ((assembled, []), (assembled.model_copy(update={"scenarios": []}), [trace])):
        with pytest.raises(ValueError):
            record.write(rec, traces, evidence_dir=e, pin_trace_dir=p)
        assert not e.exists() and not p.exists()
    with pytest.raises((ValueError, OSError)):
        record.write(assembled, [trace], evidence_dir=tmp_path / "missing" / "e", pin_trace_dir=p)
    e.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        record.write(assembled, [trace], evidence_dir=e, pin_trace_dir=p)


def test_write_cleans_temp_on_publish_failure(tmp_path, assembled, trace, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("simulated publication failure")

    monkeypatch.setattr(record.os, "link", fail)
    e, p = tmp_path / "evidence", tmp_path / "traces"
    with pytest.raises(OSError):
        record.write(assembled, [trace], evidence_dir=e, pin_trace_dir=p)
    assert not list(e.iterdir()) and not list(p.iterdir())


def test_write_rejects_mutated_records_before_creating_directories(tmp_path, assembled, trace):
    trace.initial["25"].drive = "invalid"
    with pytest.raises(ValueError):
        record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    assert not (tmp_path / "e").exists() and not (tmp_path / "p").exists()


def test_serialize_checks_size_before_parser(assembled):
    def parser(_):
        pytest.fail("parser was called for oversized content")

    with pytest.raises(ValueError, match="Invalid serialized content"):
        record._serialize(assembled, parser, evidence.digest, 1)


def test_store_does_not_interpret_other_value_errors_as_size(tmp_path, monkeypatch):
    directory = tmp_path / "firmware-observations"
    content = b"observations"
    record.write_blob(content, directory=directory)
    def fail(*args):
        raise ValueError("input is too large")
    monkeypatch.setattr(record, "_read_child", fail)
    with pytest.raises(ValueError, match="input is too large"):
        record.write_blob(content, directory=directory)


def test_record_collision_is_checked_before_trace_publication(tmp_path, assembled, trace):
    e, p = tmp_path / "e", tmp_path / "p"
    e.mkdir()
    path = e / f"{evidence.digest(assembled)}.json"
    path.write_bytes(b"different")
    with pytest.raises(ValueError):
        record.write(assembled, [trace], evidence_dir=e, pin_trace_dir=p)
    assert path.read_bytes() == b"different"
    assert not p.exists()


@pytest.mark.parametrize("defect", [
    "record_size", "trace_size", "record_surrogate", "trace_surrogate", "scenarios",
    "scenario_id", "checks", "closures", "interventions", "intervention_id", "models", "rules",
])
def test_reader_limits_refused_before_directories(tmp_path, assembled, trace, defect):
    item = assembled.model_copy(deep=True)
    trace = trace.model_copy(deep=True)
    scenario = item.scenarios[0]
    check = evidence.Check(name="check", status="pass", detail="ok")
    closure = evidence.Closure(fault="x", gpio=25, closure_ns=1, window_ns=2)
    intervention = evidence.Intervention(id="x", kind="environment", description="x")
    rule = evidence.ModelRule(id="x", basis="documented")
    model = evidence.Model(name="x", version="1", validation="self-authored", rules=[rule])
    if defect == "record_size":
        item.subject.toolchain["oversize"] = "x" * (1024 * 1024)
    elif defect == "trace_size":
        trace.limitations.append("x" * (8 * 1024 * 1024))
        scenario.pin_trace_sha256 = pintrace.digest(trace)
    elif defect == "record_surrogate":
        item.subject.toolchain["bad"] = "\ud800"
    elif defect == "trace_surrogate":
        trace.limitations.append("\ud800")
        scenario.pin_trace_sha256 = pintrace.digest(trace)
    elif defect == "scenarios":
        item.scenarios = [scenario] * 33
    elif defect == "scenario_id":
        scenario.id = "x" * 65
    elif defect == "checks":
        scenario.checks = [check] * 65
    elif defect == "closures":
        scenario.closures = [closure] * 257
    elif defect == "interventions":
        item.interventions = [intervention] * 161
    elif defect == "intervention_id":
        item.interventions = [intervention.model_copy(update={"id": "x" * 101})]
    elif defect == "models":
        item.models = [model] * 17
    else:
        item.models = [model.model_copy(update={"rules": [rule] * 65})]
    with pytest.raises(ValueError):
        record.validate(item, [trace])
    with pytest.raises(ValueError):
        record.write(item, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    assert not (tmp_path / "e").exists() and not (tmp_path / "p").exists()


def test_exclusions_required_before_creating_directories(tmp_path, assembled, trace):
    assembled.not_evidence_for = []
    with pytest.raises(ValueError):
        record.validate(assembled, [trace])
    with pytest.raises(ValueError):
        record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    assert not (tmp_path / "e").exists() and not (tmp_path / "p").exists()


def test_series_uses_build_script_grammar(tmp_path):
    series = b"# comment\n\nalpha..beta.patch\n"
    (tmp_path / "series").write_bytes(series)
    (tmp_path / "alpha..beta.patch").write_bytes(b"patch")
    assert record.patch_series_sha256(tmp_path) == sha(series + b"patch")
    for value in (b"a.patch\r\n", b"# comment \n", b"not-a-patch\n", b"bad name.patch\n"):
        (tmp_path / "series").write_bytes(value)
        with pytest.raises(ValueError):
            record.patch_series_sha256(tmp_path)


def test_missing_patch_error_does_not_name_the_series_entry(tmp_path):
    (tmp_path / "series").write_bytes(b"secret-name.patch\n")
    with pytest.raises(ValueError) as caught:
        record.patch_series_sha256(tmp_path)
    error = caught.value
    assert error.__cause__ is None and error.__context__ is None
    assert not getattr(error, "__notes__", [])
    assert "secret-name" not in str(error)


def test_patches_directory_symlink_is_refused(tmp_path):
    patches = tmp_path / "real"
    patches.mkdir()
    (patches / "series").write_bytes(b"")
    link = tmp_path / "link"
    link.symlink_to(patches, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        record.patch_series_sha256(link)


def test_validation_messages_hide_content(tmp_path, assembled, trace):
    secret = "sensitive_marker"
    models = tmp_path / "models.json"
    models.write_text('[{"' + secret + '":1,"' + secret + '":2}]')
    with pytest.raises(ValueError) as error:
        record.models(models)
    assert secret not in str(error.value) and error.value.__context__ is None
    models.write_text(json.dumps([{"name": secret, "version": "1", "validation": secret, "rules": []}]))
    with pytest.raises(ValueError) as error:
        record.models(models)
    assert secret not in str(error.value) and error.value.__context__ is None
    (tmp_path / "source.lock").write_text('{"qemu":{"commit":"'+secret+'"}}')
    with pytest.raises(ValueError) as error:
        record.emulator(tmp_path, binary_sha256="a" * 64, options=[], seed=1)
    assert secret not in str(error.value)
    (tmp_path / "source.lock").write_text('{"'+secret+'":1,"'+secret+'":2}')
    with pytest.raises(ValueError) as error:
        record.emulator(tmp_path, binary_sha256="a" * 64, options=[], seed=1)
    assert secret not in str(error.value) and error.value.__context__ is None
    assembled.scenarios[0].runs = secret
    with pytest.raises(ValueError) as error:
        record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    assert secret not in str(error.value) and error.value.__context__ is None
    with pytest.raises(ValueError) as error:
        record.assemble(method=assembled.method, subject=assembled.subject, emulator=assembled.emulator,
                        models=[], scenarios=assembled.scenarios, interventions=[], created_at=assembled.created_at)
    assert secret not in str(error.value) and error.value.__context__ is None


def test_concurrent_writes_preserve_inode(tmp_path, assembled, trace, monkeypatch):
    e, p = tmp_path / "e", tmp_path / "p"
    e.mkdir()
    p.mkdir()
    link = record.os.link
    barrier = threading.Barrier(2)
    local = threading.local()
    def synchronized_link(*args, **kwargs):
        if not getattr(local, "arrived", False):
            local.arrived = True
            barrier.wait(timeout=5)
        return link(*args, **kwargs)
    monkeypatch.setattr(record.os, "link", synchronized_link)
    def store():
        return record.write(assembled, [trace], evidence_dir=e, pin_trace_dir=p)
    with ThreadPoolExecutor(max_workers=2) as pool:
        digests = list(pool.map(lambda _: store(), range(2)))
    assert digests[0] == digests[1]
    destination = e / f"{digests[0]}.json"
    inode = destination.stat().st_ino
    store()
    assert destination.stat().st_ino == inode


def test_missing_dir_fd_support_fails_closed(tmp_path, assembled, trace, monkeypatch):
    monkeypatch.setattr(record, "_DIR_FD_SUPPORTED", False)
    with pytest.raises(OSError):
        record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    assert not (tmp_path / "e").exists() and not (tmp_path / "p").exists()


def test_swapped_directory_refused(tmp_path, assembled, trace, monkeypatch):
    e, p, external = tmp_path / "e", tmp_path / "p", tmp_path / "external"
    e.mkdir()
    p.mkdir()
    external.mkdir()
    publish = record._publish
    def swap(*args, **kwargs):
        p.rename(tmp_path / "old-p")
        p.symlink_to(external, target_is_directory=True)
        return publish(*args, **kwargs)
    monkeypatch.setattr(record, "_publish", swap)
    with pytest.raises((ValueError, OSError)):
        record.write(assembled, [trace], evidence_dir=e, pin_trace_dir=p)
    assert not list(external.iterdir())


@pytest.mark.parametrize("boundary", ["models", "lock", "series", "record", "trace", "subject", "assemble"])
def test_validation_error_has_no_context_or_content(tmp_path, inputs, assembled, trace, boundary):
    marker = "private_content_marker"
    if boundary == "models":
        path = tmp_path / "models.json"
        path.write_text(f'[{{"{marker}":1,"{marker}":2}}]')
        call = lambda: record.models(path)
    elif boundary == "lock":
        (tmp_path / "source.lock").write_text(f'{{"{marker}":1,"{marker}":2}}')
        call = lambda: record.emulator(tmp_path, binary_sha256="a" * 64, options=[], seed=1)
    elif boundary == "series":
        (tmp_path / "series").write_text(f"{marker} invalid\n")
        call = lambda: record.patch_series_sha256(tmp_path)
    elif boundary == "record":
        assembled.scenarios[0].runs = marker
        call = lambda: record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    elif boundary == "trace":
        trace.initial["25"].drive = marker
        call = lambda: record.write(assembled, [trace], evidence_dir=tmp_path / "e", pin_trace_dir=tmp_path / "p")
    elif boundary == "subject":
        call = lambda: make_subject(inputs, kind=marker)
    else:
        assembled.scenarios[0].runs = marker
        call = lambda: record.assemble(
            method=assembled.method, subject=assembled.subject, emulator=assembled.emulator, models=[],
            scenarios=assembled.scenarios, interventions=[], created_at=assembled.created_at,
        )
    with pytest.raises(ValueError) as error:
        call()
    exception = error.value
    assert exception.__cause__ is None
    assert exception.__context__ is None
    assert not getattr(exception, "__notes__", ())
    assert marker not in str(exception)


def test_emulator_pins_qemu_directory_across_replacement(tmp_path, monkeypatch):
    qemu = tmp_path / "qemu"
    replacement = tmp_path / "replacement"
    qemu.mkdir()
    replacement.mkdir()
    for path, content in ((qemu, b"original"), (replacement, b"replacement")):
        (path / "source.lock").write_text(json.dumps({"qemu": {"commit": "a" * 40}}))
        patches = path / "patches"
        patches.mkdir()
        (patches / "series").write_bytes(b"a.patch\n")
        (patches / "a.patch").write_bytes(content)
    parse = evidence._json_loads

    def swap(text):
        result = parse(text)
        qemu.rename(tmp_path / "old-qemu")
        qemu.symlink_to(replacement, target_is_directory=True)
        return result

    monkeypatch.setattr(evidence, "_json_loads", swap)
    result = record.emulator(qemu, binary_sha256="b" * 64, options=[], seed=1)
    assert result.patch_series_sha256 == sha(b"a.patch\noriginal")


def test_emulator_refuses_symlinked_qemu_directory(tmp_path):
    link = tmp_path / "qemu"
    link.symlink_to(QEMU, target_is_directory=True)
    with pytest.raises(OSError):
        record.emulator(link, binary_sha256="b" * 64, options=[], seed=1)
