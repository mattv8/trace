import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import urlsplit

import pytest

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tools" / "ngspice"
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
DIGEST_FIELDS = {"ngspice_sha256", "libm_sha256", "spinit_sha256", "tree_sha256"}
VALID_RAW_TEMPLATE = (
    "Title: t\n"
    "Date: {date}\n"
    "Plotname: Transient Analysis\n"
    "Flags: real\n"
    "No. Variables: 2\n"
    "No. Points: 1\n"
    "Variables:\n"
    "\t0\ttime\ttime\n"
    "\t1\tv(out)\tvoltage\n"
    "Values:\n"
    "0\t0.000000000000000e+00\n"
    "\t{value}\n"
)


def _load_tool(name: str) -> ModuleType:
    path = ROOT / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ngspice_{name.replace('-', '_')}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def validate_lock_pair(source_spec: dict, digests_spec: dict) -> None:
    assert source_spec["version"] == "45.2"
    assert digests_spec["version"] == source_spec["version"]
    assert HEX_SHA256.fullmatch(source_spec["sha256"])
    assert isinstance(source_spec["source_date_epoch"], int) and source_spec["source_date_epoch"] > 0

    urls = source_spec["urls"]
    assert isinstance(urls, list) and len(urls) >= 2
    hosts = set()
    for url in urls:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc and not parts.query and not parts.fragment
        assert "45.2" in parts.path
        hosts.add(parts.netloc)
    assert len(hosts) >= 2

    for kind in ("official", "installed"):
        assert set(digests_spec[kind]) == {"amd64", "arm64"}
        for arch, digests in digests_spec[kind].items():
            assert set(digests) == DIGEST_FIELDS, (kind, arch)
            for value in digests.values():
                assert HEX_SHA256.fullmatch(value), (kind, arch, value)
                assert len(set(value)) > 1, f"{kind}.{arch} still has a placeholder digest"

    if not source_spec["patches"]:
        assert digests_spec["installed"] == digests_spec["official"]
    else:
        for arch in ("amd64", "arm64"):
            assert (
                digests_spec["installed"][arch]["ngspice_sha256"]
                != digests_spec["official"][arch]["ngspice_sha256"]
            ), f"installed.{arch}.ngspice_sha256 must differ from official when patches exist"
            assert (
                digests_spec["installed"][arch]["tree_sha256"]
                != digests_spec["official"][arch]["tree_sha256"]
            ), f"installed.{arch}.tree_sha256 must differ from official when patches exist"


def test_source_and_digests_locks_are_separated_and_enforce_patch_digest_rules():
    source_lock = json.loads((ROOT / "source.lock").read_text(encoding="utf-8"))
    digests_lock = json.loads((ROOT / "digests.lock").read_text(encoding="utf-8"))
    assert set(source_lock) == {"ngspice"}
    assert set(digests_lock) == {"ngspice"}
    source_spec = source_lock["ngspice"]
    digests_spec = digests_lock["ngspice"]
    assert "official" not in source_spec and "installed" not in source_spec
    validate_lock_pair(source_spec, digests_spec)

    patched_source = {**source_spec, "patches": [{"file": "0001-speed.patch", "sha256": "a" * 64}]}
    stale_digests = json.loads(json.dumps(digests_spec))
    stale_digests["installed"]["amd64"]["ngspice_sha256"] = "ab" * 32
    stale_digests["installed"]["amd64"]["tree_sha256"] = "cd" * 32
    stale_digests["installed"]["arm64"] = dict(stale_digests["official"]["arm64"])
    with pytest.raises(AssertionError, match=r"installed\.arm64\.ngspice_sha256"):
        validate_lock_pair(patched_source, stale_digests)


def test_patches_directory_matches_single_list_in_source_lock():
    apply_patches = _load_tool("apply-patches")
    assert not (ROOT / "patches" / "series").exists()
    locked = apply_patches.read_locked_patches(ROOT / "source.lock")
    verified = apply_patches.verify_patch_directory(ROOT / "patches", locked)
    assert len(verified) == len(locked)


@pytest.mark.skipif(not shutil.which("patch"), reason="requires patch")
def test_apply_patches_enforces_order_digests_exact_hunks_and_allows_offset_in_paths(tmp_path):
    apply_patches = _load_tool("apply-patches")
    source_dir = tmp_path / "src"
    patches_dir = tmp_path / "patches"
    source_dir.mkdir()
    patches_dir.mkdir()
    (patches_dir / ".gitkeep").write_bytes(b"")

    target_file = source_dir / "offset_fuzz_helper.c"
    target_file.write_text("int a = 1;\nint b = 2;\nint c = 3;\n", encoding="utf-8")

    p1 = (
        b"--- ngspice-45.2.orig/offset_fuzz_helper.c\n"
        b"+++ ngspice-45.2/offset_fuzz_helper.c\n"
        b"@@ -1,3 +1,3 @@\n"
        b"-int a = 1;\n"
        b"+int a = 10;\n"
        b" int b = 2;\n"
        b" int c = 3;\n"
    )
    p1_sha = hashlib.sha256(p1).hexdigest()
    (patches_dir / "0001-ten.patch").write_bytes(p1)

    lock_path = tmp_path / "source.lock"
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0001-ten.patch", "sha256": "0" * 64}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])

    (patches_dir / "unlisted.patch").write_bytes(p1)
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0001-ten.patch", "sha256": p1_sha}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="do not match source.lock"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])
    (patches_dir / "unlisted.patch").unlink()

    p2 = (
        b"--- a/offset_fuzz_helper.c\n"
        b"+++ b/offset_fuzz_helper.c\n"
        b"@@ -1,3 +1,3 @@\n"
        b" int a = 10;\n"
        b"-int b = 2;\n"
        b"+int b = 20;\n"
        b" int c = 3;\n"
    )
    p2_sha = hashlib.sha256(p2).hexdigest()
    (patches_dir / "0002-twenty.patch").write_bytes(p2)

    # Wrong order in source.lock fails dry-run because patch 2 expects int a = 10.
    lock_path.write_text(
        json.dumps({
            "ngspice": {
                "patches": [
                    {"file": "0002-twenty.patch", "sha256": p2_sha},
                    {"file": "0001-ten.patch", "sha256": p1_sha},
                ]
            }
        }),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="failed dry-run"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])

    # Exact zero-offset, zero-fuzz patches on a file whose name contains 'offset' and 'fuzz' succeed.
    lock_path.write_text(
        json.dumps({
            "ngspice": {
                "patches": [
                    {"file": "0001-ten.patch", "sha256": p1_sha},
                    {"file": "0002-twenty.patch", "sha256": p2_sha},
                ]
            }
        }),
        encoding="utf-8",
    )
    assert apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)]) == 0
    assert target_file.read_text(encoding="utf-8") == "int a = 10;\nint b = 20;\nint c = 3;\n"

    # A patch whose hunk requires a line offset must be rejected even though patch --fuzz=0 exits 0 on pure offset.
    target_file.write_text("// header line\nint a = 10;\nint b = 20;\nint c = 3;\n", encoding="utf-8")
    offset_patch = (
        b"--- a/offset_fuzz_helper.c\n"
        b"+++ b/offset_fuzz_helper.c\n"
        b"@@ -2,2 +2,2 @@\n"
        b" int b = 20;\n"
        b"-int c = 3;\n"
        b"+int c = 30;\n"
    )
    offset_sha = hashlib.sha256(offset_patch).hexdigest()
    (patches_dir / "0001-ten.patch").unlink()
    (patches_dir / "0002-twenty.patch").unlink()
    (patches_dir / "0003-offset.patch").write_bytes(offset_patch)
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0003-offset.patch", "sha256": offset_sha}]}}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="offset"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])

    # Path traversal outside source_dir is rejected before running patch.
    traversal = b"--- a/../escape.c\n+++ b/../escape.c\n@@ -0,0 +1 @@\n+int bad;\n"
    traversal_sha = hashlib.sha256(traversal).hexdigest()
    (patches_dir / "0003-offset.patch").unlink()
    (patches_dir / "0004-escape.patch").write_bytes(traversal)
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0004-escape.patch", "sha256": traversal_sha}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Disallowed path component"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])


def _build_fake_tree(root: Path, *, elf_magic: bytes = b"\x7fELF") -> tuple[Path, dict[str, str]]:
    (root / "bin").mkdir(parents=True)
    (root / "lib" / "ngspice").mkdir(parents=True)
    (root / "share" / "ngspice" / "scripts").mkdir(parents=True)

    binary = root / "bin" / "ngspice"
    binary.write_bytes(elf_magic + b"fake-ngspice-binary")
    binary.chmod(0o755)
    for interp in ("ld-linux-x86-64.so.2", "ld-linux-aarch64.so.1"):
        loader = root / "lib" / interp
        loader.write_bytes(b"\x7fELFfake-loader")
        loader.chmod(0o755)
    libm = root / "lib" / "libm.so.6"
    libm.write_bytes(b"\x7fELFfake-libm")
    spinit = root / "share" / "ngspice" / "scripts" / "spinit"
    spinit.write_text("* fake spinit\n", encoding="utf-8")
    for model in ("analog", "digital", "spice2poly", "table", "tlines", "xtradev", "xtraevt"):
        (root / "lib" / "ngspice" / f"{model}.cm").write_bytes(f"\x7fELFcm-{model}".encode())
    for extra in ("ivlng.so", "ivlng.vpi"):
        (root / "lib" / "ngspice" / extra).write_bytes(f"\x7fELF{extra}".encode())

    manifest_lines = []
    for file_path in sorted(
        (p for p in root.rglob("*") if p.is_file()),
        key=lambda p: ("./" + p.relative_to(root).as_posix()).encode("utf-8"),
    ):
        rel = "./" + file_path.relative_to(root).as_posix()
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        manifest_lines.append(f"{digest}  {rel}\n")
    tree_sha = hashlib.sha256("".join(manifest_lines).encode("utf-8")).hexdigest()
    digests = {
        "ngspice_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "libm_sha256": hashlib.sha256(libm.read_bytes()).hexdigest(),
        "spinit_sha256": hashlib.sha256(spinit.read_bytes()).hexdigest(),
        "tree_sha256": tree_sha,
    }
    return binary, digests


def test_check_script_handles_trailing_slash_unreadable_files_and_tampering(tmp_path):
    fake_root = tmp_path / "opt-ngspice"
    _, digests = _build_fake_tree(fake_root)
    lock_path = tmp_path / "digests.lock"
    lock_data = {
        "ngspice": {
            "version": "45.2",
            "installed": {"amd64": digests, "arm64": digests},
            "official": {"amd64": digests, "arm64": digests},
        }
    }
    lock_path.write_text(json.dumps(lock_data), encoding="utf-8")

    # Trailing slash on NGSPICE_ROOT must normalize cleanly and pass.
    env = {
        **os.environ,
        "NGSPICE_ROOT": f"{fake_root}/",
        "PATH": f"{fake_root / 'bin'}:{os.environ['PATH']}",
    }
    ok = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
    )
    assert ok.returncode == 0, ok.stderr

    # Missing ivlng.vpi must fail closed.
    ivlng_vpi = fake_root / "lib" / "ngspice" / "ivlng.vpi"
    saved_vpi = ivlng_vpi.read_bytes()
    ivlng_vpi.unlink()
    missing_vpi = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
    )
    assert missing_vpi.returncode != 0
    assert "ivlng.vpi" in missing_vpi.stderr
    ivlng_vpi.write_bytes(saved_vpi)

    # An unreadable file must fail closed (when not running as root).
    if os.geteuid() != 0:
        ivlng_vpi.chmod(0o000)
        try:
            unreadable = subprocess.run(
                ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
            )
            assert unreadable.returncode != 0
        finally:
            ivlng_vpi.chmod(0o644)

    # Another ngspice earlier on PATH must fail.
    decoy_dir = tmp_path / "decoy"
    decoy_dir.mkdir()
    decoy = decoy_dir / "ngspice"
    decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    decoy.chmod(0o755)
    bad_path_env = {**env, "PATH": f"{decoy_dir}:{env['PATH']}"}
    bad_path = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=bad_path_env, capture_output=True, text=True, check=False
    )
    assert bad_path.returncode != 0
    assert "Expected ngspice on PATH" in bad_path.stderr

    # A wrapper script in place of the ELF binary must fail even if its digest were pinned.
    script_root = tmp_path / "script-ngspice"
    _, script_digests = _build_fake_tree(script_root, elf_magic=b"#!/b")
    script_lock = tmp_path / "script.lock"
    script_lock.write_text(
        json.dumps({"ngspice": {"version": "45.2", "installed": {"amd64": script_digests, "arm64": script_digests}}}),
        encoding="utf-8",
    )
    script_env = {**os.environ, "NGSPICE_ROOT": str(script_root), "PATH": f"{script_root / 'bin'}:{os.environ['PATH']}"}
    bad_elf = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(script_lock)], env=script_env, capture_output=True, text=True, check=False
    )
    assert bad_elf.returncode != 0
    assert "not an ELF executable" in bad_elf.stderr

    # Tampering with a code model changes tree_sha256 and must fail.
    (fake_root / "lib" / "ngspice" / "analog.cm").write_bytes(b"\x7fELFtampered")
    tampered = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
    )
    assert tampered.returncode != 0
    assert "tree_sha256 mismatch" in tampered.stderr


def test_compare_detects_single_byte_differences_and_fails_closed_on_broken_outputs():
    compare = _load_tool("compare")
    synthetic = compare.CircuitCase("case", "Title\n.end\n", use_spinit=False, literal_messages=True)
    compiled = compare.CircuitCase("trace-case", "Title\n.end\n", use_spinit=False, literal_messages=False)

    raw_a = VALID_RAW_TEMPLATE.format(date="Fri Dec 25 10:00:00  2026", value="1.000000000000000e+00").encode("ascii")
    raw_b = VALID_RAW_TEMPLATE.format(date="Fri Dec 25 10:00:09  2026", value="1.000000000000000e+00").encode("ascii")
    msg_a = b"Circuit: t\n Reference value :  2.50000e-01\r\nNo. of Data Rows : 5\nTotal analysis time (seconds) = 0.010 \nDRAM currently available = 1000.0 MB.\n"
    msg_b = b"Circuit: t\n Reference value :  6.10000e-01\r\nNo. of Data Rows : 5\nTotal analysis time (seconds) = 0.025 \nDRAM currently available = 998.5 MB.\n"

    compare.compare_outputs(
        compiled,
        compare.SolveOutput(0, raw_a, msg_a),
        compare.SolveOutput(0, raw_b, msg_b),
    )

    with pytest.raises(AssertionError, match="messages differ"):
        compare.compare_outputs(
            synthetic,
            compare.SolveOutput(0, raw_a, msg_a),
            compare.SolveOutput(0, raw_b, msg_b),
        )

    progress = b" Reference value :  6.10000e-01\r"
    for faster_or_slower in (msg_b.replace(progress, b""), msg_b.replace(progress, progress * 3)):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, raw_a, msg_a),
            compare.SolveOutput(0, raw_b, faster_or_slower),
        )
    with pytest.raises(AssertionError, match="messages differ"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, raw_a, msg_a),
            compare.SolveOutput(0, raw_b, msg_b.replace(progress + b"\n", b"")),
        )

    raw_changed = VALID_RAW_TEMPLATE.format(date="Fri Dec 25 10:00:09  2026", value="1.000000000000001e+00").encode("ascii")
    with pytest.raises(AssertionError, match="raw output differs"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, raw_a, msg_a),
            compare.SolveOutput(0, raw_changed, msg_b),
        )

    with pytest.raises(AssertionError, match="exit code mismatch"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, raw_a, msg_a),
            compare.SolveOutput(1, raw_b, msg_b),
        )

    # Deliberately broken case 1: exit=0 on both sides, but ngspice printed an Error: diagnostic.
    err_msg = b"Circuit: t\nError: 1.05e+255, 3.9e+109 out of range for *\nngspice-45.2 done\n"
    with pytest.raises(AssertionError, match="unexpected failure diagnostic"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, raw_a, err_msg),
            compare.SolveOutput(0, raw_b, err_msg),
        )

    # Deliberately broken case 2: exit=0 on both sides, but raw plot cannot be parsed.
    corrupt_raw = b"Title: t\nDate: Fri Dec 25 10:00:00  2026\ncorrupt body\n"
    with pytest.raises(AssertionError, match="invalid simulation output"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, corrupt_raw, msg_a),
            compare.SolveOutput(0, corrupt_raw, msg_b),
        )

    # Deliberately broken case 3: exit=0 on both sides, but raw plot has 0 points.
    zero_points_raw = (
        b"Title: t\nDate: Fri Dec 25 10:00:00  2026\nFlags: real\nNo. Variables: 2\nNo. Points: 0\n"
        b"Variables:\n\t0\ttime\ttime\n\t1\tv(out)\tvoltage\nValues:\n"
    )
    with pytest.raises(AssertionError, match="invalid simulation output"):
        compare.compare_outputs(
            compiled,
            compare.SolveOutput(0, zero_points_raw, msg_a),
            compare.SolveOutput(0, zero_points_raw, msg_b),
        )

    # Deliberately broken case 4: expected_returncode=1 exits 1 on both sides, but with the wrong error message.
    expected_fail = compare.CircuitCase(
        "expected-fail",
        "Title\n.end\n",
        use_spinit=False,
        literal_messages=True,
        expected_returncode=1,
        expected_diagnostic=b"singular matrix",
    )
    wrong_fail_msg = b"Error: shared library missing\n"
    with pytest.raises(AssertionError, match="expected diagnostic"):
        compare.compare_outputs(
            expected_fail,
            compare.SolveOutput(1, b"", wrong_fail_msg),
            compare.SolveOutput(1, b"", wrong_fail_msg),
        )
    right_fail_msg = b"Warning: singular matrix: check nodes v2#branch and v1#branch\nError: simulation aborted\n"
    compare.compare_outputs(
        expected_fail,
        compare.SolveOutput(1, b"", right_fail_msg),
        compare.SolveOutput(1, b"", right_fail_msg),
    )

    wrdata_case = compare.CircuitCase("wrdata-case", "Title\n.end\n", use_spinit=False, literal_messages=False, output_mode="wrdata")
    compare.compare_outputs(
        wrdata_case,
        compare.SolveOutput(0, b"time v(out)\n0.0 3.3\n1e-4 3.3\n", msg_a),
        compare.SolveOutput(0, b"time v(out)\n0.0 3.3\n1e-4 3.3\n", msg_b),
    )
    with pytest.raises(AssertionError, match="zero data rows"):
        compare.compare_outputs(
            wrdata_case,
            compare.SolveOutput(0, b"time v(out)\n", msg_a),
            compare.SolveOutput(0, b"time v(out)\n", msg_b),
        )


def test_ci_runner_uses_pinned_ngspice_when_required():
    if os.environ.get("TRACE_REQUIRE_PINNED_NGSPICE") != "1":
        pytest.skip("TRACE_REQUIRE_PINNED_NGSPICE is not enabled")
    assert shutil.which("ngspice") == "/opt/ngspice/bin/ngspice"
    result = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(ROOT / "digests.lock")], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
