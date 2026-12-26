import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "tools" / "ngspice"
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
DIGEST_FIELDS = {"ngspice_sha256", "libm_sha256", "spinit_sha256", "tree_sha256"}


def _load_tool(name: str):
    path = ROOT / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ngspice_{name.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_source_lock_pins_two_independent_https_urls_and_per_arch_digests():
    lock = json.loads((ROOT / "source.lock").read_text(encoding="utf-8"))
    assert set(lock) == {"ngspice"}
    spec = lock["ngspice"]
    assert spec["version"] == "45.2"
    assert HEX_SHA256.fullmatch(spec["sha256"])
    assert isinstance(spec["source_date_epoch"], int) and spec["source_date_epoch"] > 0

    urls = spec["urls"]
    assert isinstance(urls, list) and len(urls) >= 2
    hosts = set()
    for url in urls:
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc and not parts.query and not parts.fragment
        assert "45.2" in parts.path
        hosts.add(parts.netloc)
    assert len(hosts) >= 2

    for kind in ("official", "installed"):
        assert set(spec[kind]) == {"amd64", "arm64"}
        for arch, digests in spec[kind].items():
            assert set(digests) == DIGEST_FIELDS, (kind, arch)
            for value in digests.values():
                assert HEX_SHA256.fullmatch(value), (kind, arch, value)
                if arch == "arm64":
                    assert value != "0" * 64, (kind, arch)
        if not spec["patches"]:
            assert spec["installed"] == spec["official"]


def test_patches_directory_matches_source_lock():
    apply_patches = _load_tool("apply-patches")
    locked = apply_patches.read_locked_patches(ROOT / "source.lock")
    verified = apply_patches.verify_patch_directory(ROOT / "patches", locked)
    assert len(verified) == len(locked)


def test_apply_patches_enforces_order_digests_and_zero_fuzz(tmp_path):
    apply_patches = _load_tool("apply-patches")
    source_dir = tmp_path / "src"
    patches_dir = tmp_path / "patches"
    source_dir.mkdir()
    patches_dir.mkdir()
    (source_dir / "hello.c").write_text("int a = 1;\nint b = 2;\n", encoding="utf-8")

    good_patch = "--- a/hello.c\n+++ b/hello.c\n@@ -1,2 +1,2 @@\n-int a = 1;\n+int a = 10;\n int b = 2;\n"
    good_bytes = good_patch.encode("utf-8")
    good_sha = hashlib.sha256(good_bytes).hexdigest()
    (patches_dir / "0001-ten.patch").write_bytes(good_bytes)
    (patches_dir / "series").write_text("0001-ten.patch\n", encoding="utf-8")

    lock_path = tmp_path / "source.lock"
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0001-ten.patch", "sha256": "0" * 64}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])

    (patches_dir / "unlisted.patch").write_bytes(good_bytes)
    lock_path.write_text(
        json.dumps({"ngspice": {"patches": [{"file": "0001-ten.patch", "sha256": good_sha}]}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="do not match source.lock"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])
    (patches_dir / "unlisted.patch").unlink()

    second_bytes = b"--- a/hello.c\n+++ b/hello.c\n@@ -1,2 +1,2 @@\n int a = 10;\n-int b = 2;\n+int b = 20;\n"
    second_sha = hashlib.sha256(second_bytes).hexdigest()
    (patches_dir / "0002-twenty.patch").write_bytes(second_bytes)
    (patches_dir / "series").write_text("0002-twenty.patch\n0001-ten.patch\n", encoding="utf-8")
    lock_path.write_text(
        json.dumps({
            "ngspice": {
                "patches": [
                    {"file": "0001-ten.patch", "sha256": good_sha},
                    {"file": "0002-twenty.patch", "sha256": second_sha},
                ]
            }
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="does not match source.lock"):
        apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)])
    (patches_dir / "series").write_text("0001-ten.patch\n0002-twenty.patch\n", encoding="utf-8")

    assert apply_patches.main(["apply-patches.py", str(lock_path), str(patches_dir), str(source_dir)]) == 0
    assert (source_dir / "hello.c").read_text(encoding="utf-8") == "int a = 10;\nint b = 20;\n"

    # Applying an already-applied or offset patch must fail closed without changing the file.
    if shutil.which("patch"):
        with pytest.raises(RuntimeError, match="failed dry-run"):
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
        (root / "lib" / "ngspice" / f"{model}.cm").write_bytes(f"cm-{model}".encode())

    manifest_lines = []
    for file_path in sorted(
        (p for p in root.rglob("*") if p.is_file()),
        key=lambda p: "./" + p.relative_to(root).as_posix(),
    ):
        rel = "./" + file_path.relative_to(root).as_posix()
        digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
        manifest_lines.append(f"{digest}  {rel}\n")
    tree_sha = hashlib.sha256("".join(manifest_lines).encode("ascii")).hexdigest()
    digests = {
        "ngspice_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        "libm_sha256": hashlib.sha256(libm.read_bytes()).hexdigest(),
        "spinit_sha256": hashlib.sha256(spinit.read_bytes()).hexdigest(),
        "tree_sha256": tree_sha,
    }
    return binary, digests


@pytest.mark.skipif(not shutil.which("sha256sum"), reason="requires sha256sum")
def test_check_script_rejects_wrong_path_wrapper_script_and_tampered_files(tmp_path):
    fake_root = tmp_path / "opt-ngspice"
    _, digests = _build_fake_tree(fake_root)
    lock_path = tmp_path / "source.lock"
    lock_data = {
        "ngspice": {
            "version": "45.2",
            "installed": {"amd64": digests, "arm64": digests},
            "official": {"amd64": digests, "arm64": digests},
        }
    }
    lock_path.write_text(json.dumps(lock_data), encoding="utf-8")

    env = {
        **os.environ,
        "NGSPICE_ROOT": str(fake_root),
        "PATH": f"{fake_root / 'bin'}:{os.environ['PATH']}",
    }
    ok = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
    )
    assert ok.returncode == 0, ok.stderr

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
    (fake_root / "lib" / "ngspice" / "analog.cm").write_bytes(b"tampered")
    tampered = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(lock_path)], env=env, capture_output=True, text=True, check=False
    )
    assert tampered.returncode != 0
    assert "tree_sha256 mismatch" in tampered.stderr


def test_compare_detects_single_byte_differences_and_ignores_only_date_and_rusage():
    compare = _load_tool("compare")
    synthetic = compare.CircuitCase("case", "Title\n.end\n", use_spinit=False, literal_messages=True)
    compiled = compare.CircuitCase("trace-case", "Title\n.end\n", use_spinit=False, literal_messages=False)

    raw_a = b"Title: t\nDate: Fri Dec 25 10:00:00  2026\nNo. Variables: 1\nValues:\n0\t1.000000000000000e+00\n"
    raw_b = b"Title: t\nDate: Fri Dec 25 10:00:09  2026\nNo. Variables: 1\nValues:\n0\t1.000000000000000e+00\n"
    msg_a = b"Circuit: t\n Reference value :  2.50000e-01\r\nTotal analysis time (seconds) = 0.010 \nDRAM currently available = 1000.0 MB.\n"
    msg_b = b"Circuit: t\n Reference value :  6.10000e-01\r\nTotal analysis time (seconds) = 0.025 \nDRAM currently available = 998.5 MB.\n"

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

    raw_changed = raw_b.replace(b"1.000000000000000e+00", b"1.000000000000001e+00")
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


def test_ci_runner_uses_pinned_ngspice_when_required():
    if os.environ.get("TRACE_REQUIRE_PINNED_NGSPICE") != "1":
        pytest.skip("TRACE_REQUIRE_PINNED_NGSPICE is not enabled")
    assert shutil.which("ngspice") == "/opt/ngspice/bin/ngspice"
    result = subprocess.run(
        ["sh", str(ROOT / "check.sh"), str(ROOT / "source.lock")], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
