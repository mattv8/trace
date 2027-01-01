import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier

import pytest

from tracecad.sim import service
from tracecad.sim.backends import ngspice

WAIT_TIMEOUT_S = 30.0
RAW = """Title: example
Date: today
Plotname: Transient Analysis
Flags: real
No. Variables: 3
No. Points: 2
Variables:
	0	time	time
	1	v(n1)	voltage
	2	v(n2)	voltage
Values:
0	0
	1
	2
1	1
	3
	4
"""


def test_reads_all_vectors_and_points():
    data = ngspice._parse_raw(RAW.encode())
    assert data["variables"] == ["time", "v(n1)", "v(n2)"]
    assert data["values"] == [[0, 1, 2], [1, 3, 4]]


@pytest.mark.parametrize("raw", [RAW.replace("\t4\n", ""), RAW.replace("\t4\n", "\tnan\n")])
def test_rejects_incomplete_or_nonfinite_raw(raw):
    with pytest.raises(ValueError):
        ngspice._parse_raw(raw.encode())


@pytest.mark.parametrize(("flags", "values"), [
    ("real", "0 0\n1\n2 3\n1 1\n3\n4"),
    ("real", "0 0\n1\n2\n2 1\n3\n4"),
    ("real", "0 0 1\n1\n2\n1 1\n3\n4"),
    ("real", "0 0\n1\n2\n1 1\n3\n4\n5"),
    ("real", "0 0\n1\n2\n1 1\n3\n1e999"),
    ("complex", "0 0,0\n1,0\n2,0\n1 1,0\n3,0\n4, 0"),
    ("complex", "0 0,0\n1,0\n2,0\n1 1,0\n3,0\n4,0,1"),
    ("complex", "0 0,0\n1,0\n2,0\n1 1,0\n3,0\n4,nan"),
    ("complex", "0 0,0\n1,0\n2,0\n1 1,0\n3,0\n4"),
])
def test_rejects_malformed_raw_rows(flags, values):
    header = RAW.partition("Values:\n")[0].replace("Flags: real", f"Flags: {flags}")
    with pytest.raises(ValueError, match="Invalid or incomplete simulation output"):
        ngspice._parse_raw(f"{header}Values:\n{values}\n".encode())


def test_raw_keeps_negative_zero_and_accepts_ascii_field_separators():
    raw = RAW.replace("\t4\n", "\n\x1f-0\x1f\r\n")
    assert math.copysign(1, ngspice._parse_raw(raw.encode())["values"][-1][-1]) == -1


def test_imported_models_fail_closed(monkeypatch):
    monkeypatch.delenv("TRACE_NGSPICE_IMAGE", raising=False)
    with pytest.raises(ValueError, match="isolat"):
        ngspice.run({"private": True}, {"analysis": "op", "probes": []})

    with pytest.raises(ValueError, match="isolat"):
        ngspice.run({"models": {"U1": {"kind": "subckt", "private": True}}},
                    {"analysis": "op", "probes": []})


@pytest.mark.parametrize(
    ("analysis", "directive", "settings"),
    [
        ("op", ".op", {}),
        ("tran", ".tran 1u 10u", {"duration_s": 1e-5, "step_s": 1e-6}),
        ("dc", ".dc V1 0 1 0.25", {"sweep": {"start": 0, "stop": 1, "points": 5}}),
        ("ac", ".ac lin 5 1 1000", {"sweep": {"start": 1, "stop": 1000, "points": 5}}),
    ],
)
def test_real_solver_returns_multiple_vectors(analysis, directive, settings):
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    compiled = {
        "deck": f"Trace electrical analysis\nV1 in 0 DC 1 AC 1\nR1 in out 1000\nR2 out 0 1000\n{directive}",
        "vectors": ["v(in)", "v(out)"],
    }
    bench = {
        "analysis": analysis,
        "probes": [{"id": "input", "kind": "voltage"}, {"id": "output", "kind": "voltage"}],
        **settings,
    }
    wave = ngspice.run(compiled, bench)
    assert len(wave["x"]) > 0
    assert len(wave["traces"]) == 2
    assert wave["traces"][1]["values"][-1] == pytest.approx(0.5)


def test_rejects_transient_with_large_missing_interval():
    parsed = ngspice._parse_raw(RAW.encode())
    with pytest.raises(ValueError):
        ngspice._wave(
            parsed,
            {"vectors": ["v(n1)"]},
            {"analysis": "tran", "duration_s": 1, "step_s": 0.1,
             "probes": [{"id": "v", "kind": "voltage"}]},
            "47",
        )


def test_real_solver_maps_source_current():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    wave = ngspice.run(
        {"deck": "Trace electrical analysis\nV1 in 0 1\nR1 in 0 1000\n.op", "vectors": ["i(v1)"]},
        {"analysis": "op", "probes": [{"id": "current", "kind": "current"}]},
    )
    assert wave["traces"][0]["values"] == pytest.approx([-0.001])


def test_rejects_sweep_with_missing_points():
    parsed = ngspice._parse_raw(RAW.encode())
    with pytest.raises(ValueError):
        ngspice._wave(
            parsed,
            {"vectors": ["v(n1)"]},
            {"analysis": "dc", "sweep": {"start": 0, "stop": 1, "points": 5},
             "probes": [{"id": "v", "kind": "voltage"}]},
            "47",
        )


def test_real_ac_phase_is_in_degrees():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    wave = ngspice.run(
        {"deck": "Trace electrical analysis\nV1 in 0 DC 0 AC 1\nR1 in out 1000\nC1 out 0 1u\n.ac lin 5 100 1000",
         "vectors": ["v(out)"]},
        {"analysis": "ac", "sweep": {"start": 100, "stop": 1000, "points": 5},
         "probes": [{"id": "phase", "kind": "phase"}]},
    )
    assert -82 < wave["traces"][0]["values"][-1] < -80


def test_only_a_plot_beyond_the_output_limit_is_refused(monkeypatch):
    executable = ngspice.shutil.which("ngspice")
    if not executable:
        pytest.skip("ngspice is not installed")
    circuit = "Trace electrical analysis\nV1 in 0 SIN(0 1 1k)\nR1 in 0 1000\n.tran 1u 1m 0 1u"
    bench = {"analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6, "probes": [{"id": "v", "kind": "voltage"}]}
    complete = len(ngspice._execute(executable, circuit + "\n.option filetype=ascii\n.save v(in)\n.end\n"))
    whole_exec, whole_limit = ngspice.LIMITED_EXEC, ngspice.MAX_RAW_BYTES

    def run_with_limit(size):
        monkeypatch.setattr(ngspice, "LIMITED_EXEC", whole_exec.replace(str(whole_limit + 1), str(size + 1)))
        monkeypatch.setattr(ngspice, "MAX_RAW_BYTES", size)
        return ngspice.run({"deck": circuit, "vectors": ["v(in)"]}, bench)

    assert run_with_limit(complete)["x"][-1] == pytest.approx(1e-3)
    with pytest.raises(ValueError, match="size limit"):
        run_with_limit(complete - 1)


def test_private_runner_uses_pinned_isolated_container(monkeypatch):
    image = "sha256:" + "a" * 64
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", image)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True, raising=False)
    captured = {}

    def invoke(command, deck, name):
        captured.update(command=command, deck=deck, name=name)
        return b"Title: test\nCommand: ngspice-47\nFlags: real\nNo. Variables: 1\nNo. Points: 1\nVariables:\n0 v(in) voltage\nValues:\n0 1\n\nNote: done\n", b""

    monkeypatch.setattr(ngspice, "_container_io", invoke, raising=False)
    wave = ngspice.run(
        {"private": True, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]},
        {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]},
    )
    command = captured["command"]
    assert command[:3] == ["/usr/bin/docker", "run", "--pull=never"]
    for option in ["--rm", "--network=none", "--read-only", "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges", "--user", "65534:65534",
                   "--pids-limit", "16", "--cpus", "1", "--ulimit", "cpu=20:21", "--memory", "256m",
                   "--tmpfs", "/tmp:rw,noexec,nosuid,size=32m", "--entrypoint", "ngspice"]:
        assert option in command
    assert command[-3:] == [image, "-n", "-b"]
    assert "--log-driver=none" in command
    assert not any(option in command for option in ("--env", "-e", "--mount", "-v", "--volume"))
    assert captured["name"] in command
    assert captured["deck"].startswith(b"Trace electrical analysis\n.op")
    assert wave["version"] == "47" and wave["traces"][0]["values"] == [1]


@pytest.mark.parametrize("image", ["", "ngspice:latest", "sha256:" + "a" * 63])
def test_private_runner_rejects_unpinned_image(monkeypatch, image):
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", image)
    with pytest.raises(ValueError, match="isolat"):
        ngspice.run({"private": True}, {"analysis": "op", "probes": []})


# The source demands 0 V as soon as the node is above 0.5 V, and 1 V below.
WITHOUT_START = "Trace electrical analysis\nv1 in 0 dc 1 ac 1\nr1 in a 1k\nb1 a 0 v=(v(a)>0.5) ? 0 : 1\n"
ANALYSES = {
    "op": (".op", {}), "tran": (".tran 1u 1m 0 1u", {"duration_s": 1e-3, "step_s": 1e-6}),
    "dc": (".dc v1 0 1 0.5", {"sweep": {"source": "v1", "start": 0, "stop": 1, "points": 3}}),
    "ac": (".ac lin 3 1 10", {"sweep": {"start": 1, "stop": 10, "points": 3}}),
}


@pytest.mark.parametrize("analysis", ANALYSES)
def test_a_circuit_without_a_settled_state_is_named(analysis):
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    directive, settings = ANALYSES[analysis]
    with pytest.raises(ValueError, match="^OPERATING_POINT: the solver finds no settled state"):
        ngspice.run({"deck": WITHOUT_START + directive, "vectors": ["v(a)"]},
                    {"analysis": analysis, "probes": [{"id": "v", "kind": "voltage"}], **settings})


def test_a_run_that_stops_later_is_not_blamed_on_its_start():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    deck = WITHOUT_START.replace("v=(v(a)>0.5) ? 0 : 1", "i=(time>0.4m) ? 1e3*(((v(a)>0.5) ? 0 : 1)-v(a)) : 0")
    directive, settings = ANALYSES["tran"]
    with pytest.raises(ValueError, match="Timestep too small.*converg"):
        ngspice.run({"deck": deck + directive, "vectors": ["v(a)"]},
                    {"analysis": "tran", "probes": [{"id": "v", "kind": "voltage"}], **settings})


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("failed", [True, False])
def test_a_private_model_without_a_settled_state_shows_none_of_its_text(monkeypatch, tmp_path, stream, failed):
    """The container ends with or without an error. Either way only our own sentence reaches the user."""
    script = tmp_path / "docker"
    script.write_text("#!/bin/sh\ncat > /dev/null\n"
                      f"echo 'secret_node Error: The operating point could not be simulated successfully.' {'>&2' if stream == 'stderr' else ''}\n"
                      f"exit {int(failed)}\n")
    script.chmod(0o755)
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: str(script))
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    with pytest.raises(ValueError, match="^OPERATING_POINT: ") as error:
        ngspice.run({"private": True, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]},
                    {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]})
    assert "secret_node" not in str(error.value)


GMIN_FAILED = ("Warning: True gmin stepping failed", "^OPERATING_POINT: ")
SOURCE_FAILED = ("Warning: source stepping failed; doAnalyses: TRAN:  Timestep too small; time = 0.00042", "^OPERATING_POINT: ")
STOPPED_LATER = ("doAnalyses: TRAN:  Timestep too small; time = 0.00042", "Timestep too small.*converg")


def test_timestep_diagnostic_extracts_only_safe_structured_fields():
    from tracecad.sim.backends import ngspice

    error = ngspice._failure(b'doAnalyses: TRAN: Timestep too small; time = 0.00394, trouble with node "12"\n')
    assert error.time_s == pytest.approx(0.00394)
    assert error.node == "12"
    assert "12" not in str(error)


@pytest.mark.parametrize("value", [b"nan", b"inf", b"-1", b"1e999", b"1.2secret"])
def test_timestep_diagnostic_rejects_invalid_time(value):
    from tracecad.sim.backends import ngspice

    error = ngspice._failure(b"Timestep too small; time = " + value + b', trouble with node "secret"\n')
    assert error.time_s is None
    assert error.node is None


def test_timestep_diagnostic_rejects_time_cut_at_extraction_limit():
    prefix = b"Timestep too small;"
    text = prefix + b" " * (512 - len(b" time = 0.003")) + b" time = 0.003945, trouble with node '12'\n"
    error = ngspice._failure(text)
    assert error.time_s is None


def test_private_failure_does_not_join_separate_streams(monkeypatch):
    monkeypatch.setattr(ngspice, "isolated_command", lambda *args: ["fake"])
    monkeypatch.setattr(ngspice, "_container_io", lambda *args: (b"Timestep too small; time = 0.003", b"945,"))
    with pytest.raises(ngspice.TimestepTooSmall) as error:
        ngspice._execute_private("deck", 1)
    assert error.value.time_s is None


def test_failed_container_does_not_join_separate_streams(monkeypatch):
    monkeypatch.setattr(ngspice, "remove_container", lambda *_: None)
    program = ("import sys; sys.stdin.buffer.read(); "
               "sys.stdout.write('Timestep too small; time = 0.003'); "
               "sys.stderr.write('945,'); sys.exit(1)")
    with pytest.raises(ngspice.TimestepTooSmall) as error:
        ngspice._container_io([sys.executable, "-c", program], b"deck", "name")
    assert error.value.time_s is None


def test_complete_failure_detail_on_second_stream_is_retained():
    error = ngspice._failure(b"Timestep too small\n",
                             b'Timestep too small; time = 0.00394, trouble with node "12"\n')
    assert error.time_s == pytest.approx(0.00394)
    assert error.node == "12"


@pytest.mark.parametrize(("private", "ending", "printed", "message"), [
    *((private, "exit 1", *case) for private in (False, True) for case in (GMIN_FAILED, SOURCE_FAILED, STOPPED_LATER)),
    # Each of these waits for the clock. Only the isolated solver has its own way to name a run that the clock stops.
    (False, "exec sleep 30", *SOURCE_FAILED),
    (True, "exec sleep 30", *GMIN_FAILED),
    (True, "exec sleep 30", *STOPPED_LATER),
])
def test_a_failed_search_for_a_start_is_named_however_the_run_ends(monkeypatch, tmp_path, private, ending, printed, message):
    """The clock stops the solver, or it gives up later. What it had printed about the start still tells why."""
    script = tmp_path / "solver"
    script.write_text(f"#!/bin/sh\n[ \"$1\" = rm ] && exit 0\ncat > /dev/null\necho 'secret_node {printed}' >&2\n{ending}\n")
    script.chmod(0o755)
    if ending != "exit 1":
        monkeypatch.setattr(ngspice, "TIMEOUT_SECONDS", 7)  # Enough to start and print although the machine stands still for 5 s.
    monkeypatch.setattr(ngspice, "_version", lambda _: "47")
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: str(script))
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    with pytest.raises(ValueError, match=message) as error:
        ngspice.run({"private": private, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]},
                    {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]})
    assert "secret_node" not in str(error.value)


def overloaded_design() -> dict:
    """A regulator that finds no settled state to start from."""
    regulator = {"mpn": "AP2112K-3.3TRG1", "footprint": "Package_TO_SOT_SMD:SOT-23-5"}
    return {"name": "start", "components": [
        {"ref": "U1", "value": "AP2112", "pins": {"1": "IN", "2": "GND", "3": "IN", "5": "OUT"}, **regulator},
        {"ref": "C1", "value": "10uF", "pins": {"1": "OUT", "2": "GND"}}, {"ref": "R1", "value": "33", "pins": {"1": "OUT", "2": "GND"}}],
        "simulation_spec": {"version": 1, "ground": "GND", "bindings": {
            "U1": {"model": "ap2112", "pin_map": {"vin": "1", "gnd": "2", "en": "3", "out": "5"}},
            **{ref: {"model": model, "pin_map": {"p": "1", "n": "2"}} for ref, model in (("C1", "capacitor"), ("R1", "resistor"))}},
            "testbenches": [{"id": "b", "analysis": "tran", "duration_s": 1e-3, "step_s": 1e-6,
                             "sources": [{"id": "s", "net": "IN", "kind": "dc", "value": 5.0}],
                             "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}]}]}}


def test_a_supply_that_cannot_start_its_load_is_reported_with_the_way_out():
    """The solver reaches the settled state of the packaged AP2112 on 5 V only with its last method. The way out works."""
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    design = overloaded_design()
    report = service.run(design, {})
    assert report["status"] == "unavailable"
    assert [item["code"] for item in report["diagnostics"]][-1] == "OPERATING_POINT"
    assert "initial_v" in report["diagnostics"][-1]["message"]
    design["simulation_spec"]["testbenches"][0]["initial_v"] = {"OUT": 0.0}
    started = service.run(design, {})
    assert started["status"] == "simulated"
    assert started["traces"][0]["values"][-1] == pytest.approx(3.3, rel=0.01)


def test_private_failure_is_sanitized_and_never_uses_native(monkeypatch):
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True, raising=False)

    def fail(*args):
        raise OSError("private model text")

    monkeypatch.setattr(ngspice, "_container_io", fail)
    monkeypatch.setattr(ngspice, "_execute", lambda *args: pytest.fail("native fallback"))
    with pytest.raises(ValueError, match="Isolated simulation") as error:
        ngspice.run(
            {"private": True, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]},
            {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]},
        )
    assert "private model text" not in str(error.value)


def test_private_rejects_image_with_implicit_volumes(monkeypatch):
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: False, raising=False)
    with pytest.raises(ValueError, match="isolat"):
        ngspice.run(
            {"private": True, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]},
            {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]},
        )


def test_container_timeout_forces_named_cleanup(monkeypatch):
    calls = []
    monkeypatch.setattr(ngspice, "TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(ngspice.subprocess, "run", lambda command, **kwargs: calls.append(command))
    with pytest.raises(TimeoutError):
        ngspice._container_io([sys.executable, "-c", "import time; time.sleep(60)"], b"deck", "test-container")
    assert calls == [[sys.executable, "rm", "-f", "test-container"]]


def test_container_stream_parser_with_real_ngspice():
    executable = ngspice.shutil.which("ngspice")
    if not executable:
        pytest.skip("ngspice is not installed")
    deck = (b"test\nV1 in 0 1\nR1 in 0 1000\n.op\n.save v(in)\n"
            b".control\nset filetype=ascii\nrun\nwrite /dev/stdout\nquit\n.endc\n.end\n")
    output, errors = ngspice._container_io([executable, "-b"], deck, "unused")
    raw, version = ngspice._container_raw(output, errors)
    assert version
    parsed = ngspice._parse_raw(raw)
    assert parsed["values"][0][parsed["variables"].index("v(in)")] == 1


def test_container_stream_parser_accepts_blank_lines_between_points():
    output = RAW.replace("1\t1\n", "\n1\t1\n").encode() + b"\nngspice-42 done\n"
    raw, version = ngspice._container_raw(output, b"")
    assert version == "42"
    assert ngspice._parse_raw(raw)["values"][-1] == [1, 3, 4]


@pytest.mark.parametrize("line", [
    ".control", ".include /etc/passwd", ".inc file", ".lib file",
    "+ more", "Abridge in out model", "  .ENDC",
])
def test_native_rejects_unsafe_deck_lines(line):
    compiled = {"deck": f"Trace electrical analysis\n{line}\n.op", "vectors": ["v(n)"]}
    with pytest.raises(ValueError, match="deck"):
        ngspice.run(compiled, {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]})


@pytest.mark.parametrize("deck", ["V1 in 0 1\n.op", "\nV1 in 0 1\n.op", ".op"])
def test_rejects_missing_compiler_title(deck):
    with pytest.raises(ValueError, match="deck"):
        ngspice.run({"deck": deck, "vectors": ["v(in)"]},
                    {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]})


@pytest.mark.parametrize("diagnostic", [
    b"Warning: singular matrix: check node", b"Error: convergence failed",
    b"Warning: source stepping failed", b"no convergence",
])
def test_container_rejects_numerical_failure(diagnostic):
    raw = RAW.encode() + b"\nngspice-42 done\n" + diagnostic + b"\n"
    with pytest.raises(ValueError):
        ngspice._container_raw(raw, b"")


def test_real_singular_matrix_fails_closed():
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    compiled = {"deck": "Trace electrical analysis\nR1 floating other 1000\n.op",
                "vectors": ["v(floating)"]}
    with pytest.raises(ValueError):
        ngspice.run(compiled, {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]})


def install_solver(path, version, on_probe="", on_run=""):
    path.write_text(
        '#!/bin/sh\nif [ "$2" = --version ]; then\n'
        '    echo probe >> "$0.probes"\n'
        f'    {on_probe}\n    echo ngspice-{version}\n    exit 0\nfi\n'
        f"{on_run}\ncat > result.raw <<'EOF'\n{RAW}EOF\n"
    )
    path.chmod(0o755)


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("prefix", ["", "doAnalyses: TRAN: "])
def test_batch_timestep_abort_refuses_even_a_complete_plot(tmp_path, monkeypatch, private, code, prefix):
    solver = tmp_path / "solver"
    plot = f"cat <<'EOF'\n{RAW}EOF\n"
    solver.write_text(
        "#!/bin/sh\n"
        f"echo '{prefix}Timestep too small; time = 0.00394, trouble with node \"12\"; secret_node' >&2\n"
        + (plot if private else plot.replace("cat <<", "cat > result.raw <<"))
        + f"echo 'ngspice-42 done'\nexit {code}\n"
    )
    solver.chmod(0o755)
    monkeypatch.setattr(ngspice.shutil, "which", lambda _: str(solver))
    monkeypatch.setattr(ngspice, "_version", lambda _: "42")
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    with pytest.raises(ValueError, match="Timestep too small.*converg") as error:
        ngspice._solve("Trace electrical analysis\n.tran 1 1", ["v(n1)", "v(n2)"], private)
    assert "secret_node" not in str(error.value)
    assert error.value.time_s == pytest.approx(0.00394)
    assert error.value.node == "12"


def solve_version():
    return ngspice._solve("Trace electrical analysis\n.tran 1 1", ["v(n1)", "v(n2)"], False)[1]


def test_queries_version_once_per_binary_even_when_replaced_with_same_size_and_time(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    solver, replacement = tmp_path / "ngspice", tmp_path / "upgrade"
    install_solver(solver, "45")
    install_solver(replacement, "47")
    stamp = solver.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    assert solve_version() == solve_version() == "45"
    replacement.replace(solver)
    assert solve_version() == solve_version() == "47"
    assert (tmp_path / "ngspice.probes").read_text().splitlines() == ["probe", "probe"]


def test_a_failed_probe_is_retried(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    install_solver(tmp_path / "ngspice", "47", on_probe='[ -e "$0.ready" ] || exit 1')
    with pytest.raises(ValueError, match="Unable to determine ngspice version"):
        solve_version()
    (tmp_path / "ngspice.ready").touch()
    assert solve_version() == "47"


def test_concurrent_version_requests_share_one_probe(tmp_path):
    solver = tmp_path / "ngspice"
    install_solver(solver, "47")
    start = Barrier(4, timeout=WAIT_TIMEOUT_S)

    def query():
        start.wait()
        return ngspice._version(str(solver))

    with ThreadPoolExecutor(4) as pool:
        results = [pool.submit(query) for _ in range(4)]
        assert [result.result() for result in results] == ["47"] * 4
    assert (tmp_path / "ngspice.probes").read_text().splitlines() == ["probe"]


def test_refuses_a_plot_from_a_different_version_even_if_the_path_is_restored(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    install_solver(tmp_path / "ngspice", "45")
    plot = RAW.replace("Date: today", "Command: ngspice-47, Build").encode()
    monkeypatch.setattr(ngspice, "_execute", lambda *_: plot)
    with pytest.raises(ValueError, match="ngspice"):
        solve_version()


@pytest.mark.parametrize("when", ["on_probe", "on_run"])
def test_refuses_a_result_if_the_solver_changes_during_the_call(tmp_path, monkeypatch, when):
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.defpath)
    install_solver(tmp_path / "ngspice", "45", **{when: 'mv "$0.next" "$0"'})
    install_solver(tmp_path / "ngspice.next", "47")
    with pytest.raises(ValueError, match="ngspice"):
        solve_version()
    assert solve_version() == "47"


def test_native_uses_isolated_exec_wrapper_without_preexec(monkeypatch):
    executable = ngspice.shutil.which("ngspice")
    if not executable:
        pytest.skip("ngspice is not installed")
    original = ngspice.subprocess.run
    calls = []

    def record(command, **kwargs):
        calls.append((command, kwargs))
        return original(command, **kwargs)

    monkeypatch.setattr(ngspice.subprocess, "run", record)
    ngspice.run(
        {"deck": "Trace electrical analysis\nV1 in 0 1\nR1 in 0 1000\n.op",
         "vectors": ["v(in)"]},
        {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]},
    )
    execution, kwargs = next(call for call in calls if "circuit.cir" in call[0])
    assert "preexec_fn" not in kwargs
    assert execution[0] == sys.executable
    assert "-I" in execution and "-S" in execution and "-n" in execution


def test_native_ignores_local_spiceinit(monkeypatch):
    if not ngspice.shutil.which("ngspice"):
        pytest.skip("ngspice is not installed")
    temporary_directory = ngspice.tempfile.TemporaryDirectory

    @contextmanager
    def with_hostile_init(**kwargs):
        with temporary_directory(**kwargs) as directory:
            Path(directory, ".spiceinit").write_text("quit\n")
            yield directory

    monkeypatch.setattr(ngspice.tempfile, "TemporaryDirectory", with_hostile_init)
    wave = ngspice.run(
        {"deck": "Trace electrical analysis\nV1 in 0 1\nR1 in 0 1000\n.op",
         "vectors": ["v(in)"]},
        {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]},
    )
    assert wave["traces"][0]["values"] == [1]


def test_ordinary_and_explicit_time_limits_reach_native_rlimit_and_wall_deadline(monkeypatch, tmp_path):
    probe = tmp_path / "rlimit-probe"
    raw_out = RAW.replace("v(n1)", "v(1)").replace("v(n2)", "v(2)")
    probe.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, resource\n"
        "cpu = list(resource.getrlimit(resource.RLIMIT_CPU))\n"
        "fsize = list(resource.getrlimit(resource.RLIMIT_FSIZE))\n"
        f"pathlib.Path({str(tmp_path / 'limits.json')!r}).write_text(json.dumps({{'cpu': cpu, 'fsize': fsize}}))\n"
        f"pathlib.Path('result.raw').write_text({raw_out!r})\n"
    )
    probe.chmod(0o755)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: str(probe) if name == "ngspice" else None)
    monkeypatch.setattr(ngspice, "_version", lambda _: "47")

    original_run = ngspice.subprocess.run
    deadlines = []

    def record_run(command, **kwargs):
        if "circuit.cir" in command:
            deadlines.append(kwargs.get("timeout"))
        return original_run(command, **kwargs)

    monkeypatch.setattr(ngspice.subprocess, "run", record_run)
    design = {
        "name": "divider",
        "components": [
            {"ref": "R1", "value": "1k", "pins": {"1": "N1", "2": "N2"}},
            {"ref": "R2", "value": "1k", "pins": {"1": "N2", "2": "GND"}},
        ],
        "simulation_spec": {
            "version": 1,
            "ground": "GND",
            "bindings": {
                "R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
                "R2": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
            },
            "testbenches": [{
                "id": "b",
                "analysis": "tran",
                "duration_s": 1.0,
                "step_s": 1.0,
                "sources": [{"id": "s", "net": "N1", "kind": "dc", "value": 3.0}],
                "probes": [
                    {"id": "p1", "kind": "voltage", "net": "N1"},
                    {"id": "p2", "kind": "voltage", "net": "N2"},
                ],
            }],
        },
    }
    import json

    service.solve(design, {"bench": "b", "corner": "nominal"})
    ordinary_limits = json.loads((tmp_path / "limits.json").read_text())
    service.solve(design, {"bench": "b", "corner": "nominal"}, 120)
    extended_limits = json.loads((tmp_path / "limits.json").read_text())

    expected_fsize = [16 * 1024 * 1024 + 1, 16 * 1024 * 1024 + 1]
    assert ngspice.MAX_RAW_BYTES == 16 * 1024 * 1024
    assert ngspice.MAX_POINTS == 100_000
    assert deadlines == [20.0, 120.0]
    assert ordinary_limits == {"cpu": [20, 21], "fsize": expected_fsize}
    assert extended_limits == {"cpu": [120, 121], "fsize": expected_fsize}


def test_explicit_time_limit_reaches_isolated_container_ulimit_and_wall_deadline(monkeypatch):
    image = "sha256:" + "a" * 64
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", image)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    seen = []
    valid_out = (
        b"Title: test\nCommand: ngspice-47\nFlags: real\nNo. Variables: 1\nNo. Points: 1\n"
        b"Variables:\n0 v(in) voltage\nValues:\n0 1\n\nNote: done\n"
    )

    def capture_io(command, deck, name, timeout_s=None):
        seen.append((command, timeout_s))
        return valid_out, b""

    monkeypatch.setattr(ngspice, "_container_io", capture_io)
    compiled = {"private": True, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]}
    bench = {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]}

    ngspice.run(compiled, bench)
    ngspice.run(compiled, bench, timeout_s=120)

    ordinary_cmd, ordinary_timeout = seen[0]
    extended_cmd, extended_timeout = seen[1]
    assert ordinary_cmd[ordinary_cmd.index("--ulimit") + 1] == "cpu=20:21"
    assert ordinary_timeout is None
    assert extended_cmd[extended_cmd.index("--ulimit") + 1] == "cpu=120:121"
    assert extended_timeout == 120.0


@pytest.mark.parametrize("private", [False, True])
def test_explicit_time_limit_kills_overrun_and_fails_closed(monkeypatch, tmp_path, private):
    import time

    solver = tmp_path / "slow-solver"
    solver.write_text("#!/bin/sh\n[ \"$1\" = rm ] && exit 0\ncat > /dev/null\nexec sleep 30\n")
    solver.chmod(0o755)
    monkeypatch.setattr(ngspice, "TIMEOUT_SECONDS", 20)  # Less than the solver sleeps, so that an ignored limit shows.
    cleaned = []
    original_run = ngspice.subprocess.run

    def track_cleanup(command, **kwargs):
        if len(command) >= 4 and command[1:3] == ["rm", "-f"]:
            cleaned.append(command[3])
            return None
        return original_run(command, **kwargs)

    monkeypatch.setattr(ngspice.subprocess, "run", track_cleanup)
    monkeypatch.setattr(ngspice, "_version", lambda _: "47")
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: str(solver))
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)

    compiled = {"private": private, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]}
    bench = {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]}
    started = time.monotonic()
    with pytest.raises(ValueError, match="imulation failed or exceeded its limits$"):
        ngspice.run(compiled, bench, timeout_s=0.15)
    assert time.monotonic() - started < ngspice.TIMEOUT_SECONDS
    if private:
        assert len(cleaned) == 1 and cleaned[0].startswith("tracecad-ngspice-")


@pytest.mark.parametrize("private", [False, True])
@pytest.mark.parametrize("invalid_limit", [0, -1, 121, float("inf"), float("nan"), True, "20"])
def test_invalid_or_unbounded_time_limit_fails_closed(monkeypatch, private, invalid_limit):
    monkeypatch.setenv("TRACE_NGSPICE_IMAGE", "sha256:" + "a" * 64)
    monkeypatch.setattr(ngspice.shutil, "which", lambda name: "/usr/bin/ngspice")
    monkeypatch.setattr(ngspice, "_image_without_volumes", lambda *_: True)
    monkeypatch.setattr(ngspice, "_version", lambda _: "47")
    monkeypatch.setattr(ngspice.subprocess, "run", lambda *a, **k: pytest.fail("native solver started on invalid limit"))
    monkeypatch.setattr(ngspice.subprocess, "Popen", lambda *a, **k: pytest.fail("container started on invalid limit"))
    compiled = {"private": private, "deck": "Trace electrical analysis\n.op", "vectors": ["v(in)"]}
    bench = {"analysis": "op", "probes": [{"id": "v", "kind": "voltage"}]}
    with pytest.raises(ValueError, match="^Invalid simulation time limit$"):
        ngspice.run(compiled, bench, timeout_s=invalid_limit)
