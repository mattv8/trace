"""Compare two ngspice solver targets byte by byte across a fixed set of circuits."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tracecad.sim.backends import ngspice as ngspice_backend

SOLVER_IN_IMAGE = "/opt/ngspice/bin/ngspice"
TIMEOUT_SECONDS = 120
ACCOUNTING_LINE = re.compile(
    rb"^(?:"
    rb"Total (?:analysis|elapsed|CPU) time[^\r\n]*|"
    rb"(?:elapsed|CPU) time since last call[^\r\n]*|"
    rb"Total DRAM available = [^\r\n]*|"
    rb"DRAM currently available = [^\r\n]*|"
    rb"Maximum ngspice program size = [^\r\n]*|"
    rb"Current ngspice program size = [^\r\n]*|"
    rb"Shared ngspice pages = [^\r\n]*|"
    rb"Text \(code\) pages = [^\r\n]*|"
    rb"Stack = [^\r\n]*|"
    rb"Library pages = [^\r\n]*|"
    rb"\d+ page faults, [^\r\n]*"
    rb")\r?\n?$"
)
# ngspice prints this after every 0.25 s of processor time, so a faster program prints fewer of them.
PROGRESS = re.compile(rb" Reference value : [ -]\d\.\d{5}e[+-]\d{2,3}\r")
# The first line of each point in an AC plot: its number and the complex frequency.
AC_FREQUENCY = re.compile(rb"^(\d+\t+[^,\s]+),[^,\s]+$", re.MULTILINE)


@dataclass(frozen=True)
class CircuitCase:
    name: str
    deck: str
    use_spinit: bool
    literal_messages: bool
    output_mode: str = "raw"
    expected_returncode: int = 0
    expected_diagnostic: bytes | None = None


@dataclass(frozen=True)
class SolveOutput:
    returncode: int
    raw: bytes
    messages: bytes


def without_unset_frequency_part(raw: bytes) -> bytes:
    """Leave out the imaginary part of the frequency, which ngspice writes without ever setting it."""
    header, separator, values = raw.partition(b"\nValues:\n")
    if b"\nPlotname: AC Analysis\n" not in header:
        return raw
    points = int(re.search(rb"\nNo\. Points: *(\d+)", header)[1])
    values, replaced = AC_FREQUENCY.subn(rb"\1", values)
    if replaced != points:
        raise ValueError(f"Expected {points} complex frequencies in the AC plot, found {replaced}")
    return header + separator + values


def prepare_raw(raw: bytes, output_mode: str) -> bytes:
    if output_mode == "wrdata":
        return raw
    if not raw:
        return b""
    lines = raw.splitlines(keepends=True)
    date_indices = [idx for idx, line in enumerate(lines) if line.startswith(b"Date: ")]
    if len(date_indices) != 1:
        raise ValueError(f"Expected exactly one Date: header line in raw output, found {len(date_indices)}")
    index = date_indices[0]
    return without_unset_frequency_part(b"".join(lines[:index] + lines[index + 1 :]))


def validate_wrdata(raw: bytes) -> None:
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("wrdata output is not valid ASCII") from exc
    rows = [line.split() for line in text.splitlines() if line.strip()]
    if not rows:
        raise ValueError("wrdata output contains zero rows")
    width = len(rows[0])
    if width < 2:
        raise ValueError("wrdata output must contain at least two columns")
    data_rows = rows[1:] if rows[0][0].lower() == "time" else rows
    if not data_rows:
        raise ValueError("wrdata output contains zero data rows")
    for row in data_rows:
        if len(row) != width:
            raise ValueError("wrdata output has inconsistent column count")
        values = [float(token) for token in row]
        if not all(map(math.isfinite, values)):
            raise ValueError("wrdata output contains non-finite numbers")


def normalize_messages(messages: bytes, *, literal: bool) -> bytes:
    if literal:
        return messages
    kept = [line for line in PROGRESS.sub(b"", messages).splitlines(keepends=True) if not ACCOUNTING_LINE.match(line)]
    return b"".join(kept).rstrip(b"\r\n") + b"\n"


def run_local(executable: str, case: CircuitCase) -> SolveOutput:
    output_name = "out.txt" if case.output_mode == "wrdata" else "result.raw"
    flags = ["-b", "circuit.cir"] if case.output_mode == "wrdata" else ["-b", "-r", "result.raw", "circuit.cir"]
    if not case.use_spinit:
        flags.insert(0, "-n")
    with tempfile.TemporaryDirectory(prefix="trace-ngspice-cmp-") as directory:
        work = Path(directory)
        (work / "circuit.cir").write_text(case.deck, encoding="ascii")
        completed = subprocess.run(
            [executable, *flags],
            cwd=work,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=TIMEOUT_SECONDS,
            check=False,
            env={"PATH": os.defpath, "HOME": directory, "LC_ALL": "C"},
        )
        raw_path = work / output_name
        raw = raw_path.read_bytes() if raw_path.is_file() else b""
        return SolveOutput(completed.returncode, raw, completed.stdout)


def run_docker(image: str, case: CircuitCase) -> SolveOutput:
    spinit_flag = "" if case.use_spinit else "-n "
    output_name = "out.txt" if case.output_mode == "wrdata" else "result.raw"
    raw_flag = "" if case.output_mode == "wrdata" else "-r result.raw "
    script = (
        'set -eu; [ "$(command -v ngspice || true)" = "' + SOLVER_IN_IMAGE + '" ]; '
        'work="$(mktemp -d)"; trap \'rm -rf "$work"\' EXIT; cd "$work"; '
        "cat > circuit.cir; : > " + output_name + "; status=0; "
        f'env -i PATH="$PATH" HOME="$work" LC_ALL=C ngspice {spinit_flag}-b {raw_flag}circuit.cir > messages 2>&1 || status=$?; '
        'printf "%s\\n" "$status" > exit_code; '
        f"tar -cf - exit_code messages {output_name}"
    )
    container_name = f"trace-solver-cmp-{secrets.token_hex(6)}"
    command = [
        "docker", "run", "--rm", "--name", container_name, "--network", "none", "--cpus", "2",
        "-i", "--entrypoint", "sh", image, "-c", script,
    ]
    try:
        completed = subprocess.run(
            command, input=case.deck.encode("ascii"), capture_output=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, check=False)
        raise
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", "replace")
        raise RuntimeError(f"Container run in {image} failed for {case.name}:\n{detail}")
    with tarfile.open(fileobj=io.BytesIO(completed.stdout), mode="r:") as archive:
        rc_file = archive.extractfile("exit_code")
        msg_file = archive.extractfile("messages")
        raw_file = archive.extractfile(output_name)
        if rc_file is None or msg_file is None or raw_file is None:
            raise RuntimeError(f"Container archive missing solve outputs for {case.name}")
        return SolveOutput(
            int(rc_file.read().decode("ascii").strip()),
            raw_file.read(),
            msg_file.read(),
        )


def execute_target(target: str, case: CircuitCase) -> SolveOutput:
    kind, _, value = target.partition(":")
    if kind == "local" and value:
        return run_local(value, case)
    if kind == "docker" and value:
        return run_docker(value, case)
    raise ValueError(f"Invalid target {target!r}; expected local:<path> or docker:<image>")


def program_sha256(target: str) -> str:
    kind, _, value = target.partition(":")
    if kind == "local":
        return hashlib.sha256(Path(value).read_bytes()).hexdigest()
    command = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "sha256sum", value, SOLVER_IN_IMAGE]
    return subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=True).stdout.split()[0]


def fixed_synthetic_cases() -> list[CircuitCase]:
    nonlinear_deck = (
        "Trace fixed nonlinear and XSPICE parity circuit\n"
        ".option noacct filetype=ascii method=trap reltol=1e-4\n"
        "V1 in 0 PULSE(0 3.3 10n 5n 5n 200n 500n)\n"
        "R1 in mid 220\n"
        "D1 mid out DMOD\n"
        "C1 out 0 1n\n"
        "B1 f1 0 V=tanh(v(out)*1.7)+pow(abs(v(mid))+0.01,1.35)-exp(-v(in)*0.4)\n"
        "B2 f2 0 V=v(out)>1.1 ? ln(v(out)+1.0)*sin(v(in)) : cos(v(mid))*0.25\n"
        "A1 %v(out) %v(lim) lim1\n"
        ".model DMOD D(IS=1.2e-14 N=1.07 CJO=12p)\n"
        ".model lim1 limit(in_offset=0 gain=1.5 out_lower_limit=0.1 out_upper_limit=2.5 limit_range=0.1 fraction=FALSE)\n"
        ".save v(in) v(mid) v(out) v(f1) v(f2) v(lim)\n"
        ".tran 5n 1u\n"
        ".end\n"
    )
    error_deck = (
        "Trace fixed diagnostic parity circuit\n"
        ".option noacct filetype=ascii\n"
        "V1 a 0 5\n"
        "V2 a 0 3\n"
        ".op\n"
        ".end\n"
    )
    derivative_deck = (
        "Trace fixed derivative parity circuit\n"
        ".option noacct filetype=ascii method=gear reltol=1e-4\n"
        "V1 in 0 SIN(0 2 1meg)\n"
        "R1 in out 1k\n"
        "C1 out 0 100p\n"
        "B1 slope 0 V=1e-7*ddt(v(out))+1e-7*ddt(v(out))*v(in)\n"
        "B2 power 0 V=ddt(v(out)*v(out))*1e-7+abs(ddt(v(in)))*1e-8\n"
        "R2 slope 0 1k\n"
        "R3 power 0 1k\n"
        ".save v(in) v(out) v(slope) v(power)\n"
        ".tran 5n 2u\n"
        ".end\n"
    )
    overflow_deck = (
        "Trace fixed failing formula parity circuit\n"
        ".option noacct filetype=ascii\n"
        "V1 in 0 PULSE(1 2 10n 5n 5n 200n 500n)\n"
        "B1 out 0 V=(v(in)*1e200)*(v(in)*1e200)+(v(in)*1e200)*(v(in)*1e200)\n"
        "R1 out 0 1k\n"
        ".save v(in) v(out)\n"
        ".tran 5n 100n\n"
        ".end\n"
    )
    small_signal_deck = (
        "Trace fixed small-signal parity circuit\n"
        ".option noacct filetype=ascii\n"
        "V1 in 0 DC 1 AC 1\n"
        "R1 in mid 1k\n"
        "C1 mid 0 1n\n"
        "B1 out 0 V=tanh(v(mid)*1.7)+tanh(v(mid)*1.7)*v(in)\n"
        "R2 out 0 1k\n"
        ".save v(in) v(mid) v(out)\n"
        ".ac dec 5 1k 10meg\n"
        ".end\n"
    )
    return [
        CircuitCase("synthetic-nonlinear-xspice", nonlinear_deck, use_spinit=True, literal_messages=True),
        CircuitCase(
            "synthetic-voltage-loop-error",
            error_deck,
            use_spinit=False,
            literal_messages=True,
            expected_returncode=1,
            expected_diagnostic=b"singular matrix",
        ),
        CircuitCase("synthetic-derivative", derivative_deck, use_spinit=False, literal_messages=True),
        CircuitCase(
            "synthetic-formula-out-of-range",
            overflow_deck,
            use_spinit=False,
            literal_messages=True,
            expected_returncode=1,
            expected_diagnostic=b"out of range for *",
        ),
        CircuitCase("synthetic-small-signal", small_signal_deck, use_spinit=False, literal_messages=True),
    ]


def trace_compiled_cases() -> list[CircuitCase]:
    tests_dir = str(REPO_ROOT / "tests")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from garage_example_cases import fixture

    from tracecad.circuits.garage import transfer as garage_transfer
    from tracecad.sim import service

    cases: list[CircuitCase] = []
    amp_design = json.loads((REPO_ROOT / "examples/amplifier/design.json").read_text(encoding="utf-8"))
    for corner in ("nominal", "saturation"):
        _, _, compiled = service._compile(amp_design, {"bench": "operating-point", "corner": corner})
        deck = compiled["deck"] + "\n.option filetype=ascii\n.save " + " ".join(compiled["vectors"]) + "\n.end\n"
        cases.append(CircuitCase(f"amplifier-op-{corner}", deck, use_spinit=False, literal_messages=False))

    transfer = garage_transfer.set_up({
        "direction": "loss",
        "input_v": 20,
        "load_ma": 500,
        "corner": "nominal",
        "switchover": "typical",
    })
    transfer_deck = garage_transfer.deck(transfer)
    cases.append(
        CircuitCase(
            "garage-transfer-loss-20v-500ma",
            transfer_deck,
            use_spinit=False,
            literal_messages=False,
            output_mode="wrdata",
        )
    )

    for fixture_name, bench, corner in (
        ("loader", "usb-handover", "nominal"),
        ("stress", "tvs-disturbance", "nominal"),
        ("stress", "accessory-insertion", "stiff-30v"),
    ):
        design = fixture(fixture_name)
        _, _, compiled = service._compile(design, {"bench": bench, "corner": corner})
        saved = [*compiled["vectors"], *dict.fromkeys(g["vector"] for g in compiled.get("guards", []))]
        deck = compiled["deck"] + "\n.option filetype=ascii\n.save " + " ".join(saved) + "\n.end\n"
        cases.append(CircuitCase(f"{fixture_name}-{bench}-{corner}", deck, use_spinit=False, literal_messages=False))
    return cases


def first_diff_offset(left: bytes, right: bytes) -> int:
    limit = min(len(left), len(right))
    for idx in range(limit):
        if left[idx] != right[idx]:
            return idx
    return limit


def validate_solve_semantics(case: CircuitCase, side_name: str, out: SolveOutput) -> None:
    if case.expected_returncode == 0:
        match = ngspice_backend.FAILURE_DIAGNOSTIC.search(out.messages)
        if match is not None:
            raise AssertionError(
                f"{case.name} ({side_name}): unexpected failure diagnostic {match.group(0)!r} despite exit=0"
            )
        if not out.raw:
            raise AssertionError(f"{case.name} ({side_name}): expected non-empty output")
        try:
            if case.output_mode == "wrdata":
                validate_wrdata(out.raw)
            else:
                parsed = ngspice_backend._parse_raw(out.raw)
                if not parsed["values"]:
                    raise ValueError("raw plot contains zero points")
        except ValueError as exc:
            raise AssertionError(f"{case.name} ({side_name}): invalid simulation output: {exc}") from exc
    else:
        if not case.expected_diagnostic:
            raise ValueError(f"{case.name}: expected_diagnostic is required when expected_returncode != 0")
        if ngspice_backend.FAILURE_DIAGNOSTIC.search(out.messages) is None:
            raise AssertionError(
                f"{case.name} ({side_name}): missing failure diagnostic in messages for expected failure"
            )
        if case.expected_diagnostic.lower() not in out.messages.lower():
            raise AssertionError(
                f"{case.name} ({side_name}): expected diagnostic {case.expected_diagnostic!r} not found in messages"
            )


def compare_outputs(case: CircuitCase, left: SolveOutput, right: SolveOutput) -> None:
    if left.returncode != right.returncode:
        raise AssertionError(
            f"{case.name}: exit code mismatch ({left.returncode} != {right.returncode})"
        )
    if left.returncode != case.expected_returncode:
        raise AssertionError(
            f"{case.name}: expected exit code {case.expected_returncode}, got {left.returncode}"
        )
    validate_solve_semantics(case, "left", left)
    validate_solve_semantics(case, "right", right)
    left_raw = prepare_raw(left.raw, case.output_mode)
    right_raw = prepare_raw(right.raw, case.output_mode)
    if left_raw != right_raw:
        offset = first_diff_offset(left_raw, right_raw)
        raise AssertionError(
            f"{case.name}: raw output differs at byte {offset} "
            f"(lengths {len(left_raw)} vs {len(right_raw)})"
        )
    left_msg = normalize_messages(left.messages, literal=case.literal_messages)
    right_msg = normalize_messages(right.messages, literal=case.literal_messages)
    if left_msg != right_msg:
        offset = first_diff_offset(left_msg, right_msg)
        raise AssertionError(
            f"{case.name}: messages differ at byte {offset} "
            f"(lengths {len(left_msg)} vs {len(right_msg)}):\n"
            f"--- left ---\n{left_msg.decode('utf-8', 'replace')}\n"
            f"--- right ---\n{right_msg.decode('utf-8', 'replace')}"
        )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--left", required=True, help="local:<path> or docker:<image>")
    parser.add_argument("--right", required=True, help="local:<path> or docker:<image>")
    parser.add_argument("--require-different", action="store_true", help="Fail if both targets are the same program")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    left_sha, right_sha = program_sha256(args.left), program_sha256(args.right)
    print(f"left  {left_sha} {args.left}\nright {right_sha} {args.right}")
    if args.require_different and left_sha == right_sha:
        raise ValueError("Both targets are the same program")
    for case in [*fixed_synthetic_cases(), *trace_compiled_cases()]:
        left_out = execute_target(args.left, case)
        right_out = execute_target(args.right, case)
        compare_outputs(case, left_out, right_out)
        print(
            f"ok {case.name}: exit={left_out.returncode} "
            f"raw_bytes={len(prepare_raw(left_out.raw, case.output_mode))} "
            f"msg_bytes={len(normalize_messages(left_out.messages, literal=case.literal_messages))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
