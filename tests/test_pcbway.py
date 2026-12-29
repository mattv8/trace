import copy
import csv
import hashlib
import json
import re
import shutil
import zipfile
from html import unescape
from pathlib import Path

import pytest
from pypdf import PdfWriter

from tracecad import pcbway, qualification
from tracecad.circuits.garage import policy
from tracecad.firmware.inventory import inventory
from tracecad.firmware.qualification import digest as firmware_digest
from tracecad.firmware.qualification import evaluate
from tracecad.manufacturing import qualify
from tracecad.sim import qualification as release_qualification
from tracecad.sim import service
from tracecad.store import SOURCE_FILES, Store

REVISION = "a" * 32


def package(directory, design, revision=REVISION, findings=()):
    """The gate of a run with passing firmware, whose simulation gave the report that is stored now."""
    mcus = inventory(design)
    assignments, scenarios, runs = {}, {}, []
    for mcu in mcus:
        image = "b" * 64
        assignments[mcu["ref"]] = {"target": mcu["target"], "image": image}
        scenarios[mcu["ref"]] = {}
        for scenario_id in mcu["required"]:
            scenario = {"id": scenario_id, "checks": [{"kind": "level"}]}
            scenario_digest = firmware_digest(scenario)
            scenarios[mcu["ref"]][scenario_id] = {"scenario": scenario, "digest": scenario_digest}
            runs.append({"revision": revision, "design_sha256": firmware_digest(design),
                         "id": f"{len(runs):032x}", "origin": "local", "engine": "sha256:" + "c" * 64,
                         "ref": mcu["ref"], "target": mcu["target"], "image": image,
                         "digest": scenario_digest, "scenario": scenario, "kind": "qualification",
                         "status": "pass", "checks": [{"status": "pass"}], "seq": len(runs)})
    snapshot = {"assignments": assignments, "scenarios": scenarios, "runs": runs}
    evaluation = evaluate(design, revision, snapshot)
    firmware = {"revision": revision, "design_sha256": firmware_digest(design), "evaluation": evaluation}
    report = json.loads((directory / pcbway.SIMULATION).read_text())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(qualification, "simulate", lambda *_: report)
        return qualify(directory, design, revision, list(findings), firmware)


def messages(directory, design, revision=REVISION, findings=()):
    return [blocker["message"] for blocker in package(directory, design, revision, findings)["blockers"]]


EXPECTED_ARCHIVE = {
    "board-F_Cu.gtl",
    "board-B_Cu.gbl",
    "board-In1_Cu.g1",
    "board-In2_Cu.g2",
    "board-F_Mask.gts",
    "board-B_Mask.gbs",
    "board-F_Silkscreen.gto",
    "board-B_Silkscreen.gbo",
    "board-F_Paste.gtp",
    "board-B_Paste.gbp",
    "board-Edge_Cuts.gm1",
    "board.drl",
    "assembly.pdf",
    "pcbway-bom.csv",
    "pcbway-cpl.csv",
    "pcbway-checklist.md",
    "firmware-qualification.json",
    "SHA256SUMS.txt",
}
RESOLVED_EVIDENCE = [
    {
        "id": identifier,
        "category": "decision",
        "text": "checked",
        "status": "resolved",
        "source": "datasheet p.1",
    }
    for identifier in pcbway.REQUIRED_EVIDENCE
] + [
    {
        "id": "pin-review",
        "category": "decision",
        "text": "pins",
        "status": "resolved",
        "source": "datasheet",
    }
]
# Verbatim from a real KiCad 10 export of the garage controller (board-Edge_Cuts.gm1).
REAL_EDGE_CUTS = """%TF.GenerationSoftware,KiCad,Pcbnew,10.0.9*%
%TF.CreationDate,2026-12-21T11:25:55-07:00*%
%TF.ProjectId,board,626f6172-642e-46b6-9963-61645f706362,rev?*%
%TF.SameCoordinates,Original*%
%TF.FileFunction,Profile,NP*%
%FSLAX46Y46*%
G04 Gerber Fmt 4.6, Leading zero omitted, Abs format (unit mm)*
G04 Created by KiCad (PCBNEW 10.0.9) date 2026-12-21 11:25:55*
%MOMM*%
%LPD*%
G01*
G04 APERTURE LIST*
%TA.AperFunction,Profile*%
%ADD10C,0.050000*%
%TD*%
G04 APERTURE END LIST*
D10*
X0Y0D02*
X40000000Y0D01*
X40000000Y0D02*
X40000000Y-30000000D01*
X40000000Y-30000000D02*
X0Y-30000000D01*
X0Y-30000000D02*
X0Y0D01*
M02*
"""
# Verbatim excerpt of the real KiCad 10 drill export (plated section, J3 and J2 holes).
REAL_DRILL = """M48
; #@! TA.AperFunction,Plated,PTH,ComponentDrill
METRIC
%
G90
G05
T2
X2.45Y-23.9
X2.45Y-25.25
X9.75Y-27.86G85X9.75Y-28.66
G05
M30
"""
# Verbatim rows from the real KiCad 10 position export.
REAL_POSITION = """Ref,Val,Package,PosX,PosY,Rot,Side
"U1","ESP32-MINI-1-N4","ESP32-MINI-1",7.000000,-12.600000,-0.000000,top
"J2","Conn_01x06","JST_GH_BM06B-GHS-TBT_1x06-1MP_P1.25mm_Vertical",36.540000,-6.980000,-90.000000,top
"J3","USB4085","USB_C_Receptacle_GCT_USB4085",2.450000,-23.900000,-0.000000,top
"""


def make_design(**overrides):
    design = {
        "name": "garage-test",
        "width": 40.0,
        "height": 30.0,
        "layers": 4,
        "components": [
            {
                "ref": "U1",
                "value": "ESP32-MINI-1-N4",
                "footprint": "Espressif:ESP32-MINI-1",
                "mpn": "ESP32-MINI-1-N4",
                "pins": {"11": "SIGNAL"},
                "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"},
                "x": 7.0,
                "y": 12.6,
                "rotation": 0,
            },
            {
                "ref": "R1",
                "value": "220",
                "footprint": "Resistor_SMD:R_0402_1005Metric",
                "mpn": "RC0402FR-07220RL",
                "x": 16.81,
                "y": 0.85,
                "rotation": 0,
            },
            {
                "ref": "J2",
                "value": "Conn_01x06",
                "footprint": "Connector_JST:JST_GH",
                "mpn": "BM06B-GHS-TBT",
                "x": 36.54,
                "y": 6.98,
                "rotation": 90,
            },
        ],
        "evidence": copy.deepcopy(RESOLVED_EVIDENCE),
    }
    design.update(overrides)
    return design


def digest(design):
    return hashlib.sha256(
        json.dumps(design, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def make_run(**overrides):
    """Shape of a passing qualification run as tracecad.qualification.simulate reports it."""
    run = {
        "settings": {"scenario": "startup"},
        "status": "simulated",
        "engine": "ngspice",
        "checks": [{"name": "Analysis endpoint", "status": "pass"}],
        "limitations": [],
        "blockers": [],
        "passed": True,
        "stimulus": {
            "kind": "capture",
            "method": "calculation",
            "sha256": hashlib.sha256(
                (Path(__file__).resolve().parents[1] / "tracecad" / "circuits" / "garage" / "rmt_capture.json").read_bytes()
            ).hexdigest(),
        },
    }
    run.update(overrides)
    return run


GARAGE_CHECK_NAMES = ("Source handover", "Handover continuity", "Command pulse width")


def passing_garage_runs():
    """One passing run per GARAGE_QUALIFICATION request, each with its own checks."""
    from tracecad.circuits.garage.model import GARAGE_QUALIFICATION, GarageSettings

    return [
        make_run(
            settings=GarageSettings.model_validate(request).model_dump(),
            checks=[{"name": name, "status": "pass"} for name in GARAGE_CHECK_NAMES],
        )
        for request in GARAGE_QUALIFICATION
    ]


def write_simulation(directory, design, revision=REVISION, **overrides):
    report = {
        "revision": revision,
        "design_sha256": digest(design),
        "profile": "garage",
        "passed": True,
        "blockers": [],
        "runs": passing_garage_runs(),
        "limitations": [
            "Simulation is not physical validation or a manufacturing safety certification."
        ],
    }
    report.update(overrides)
    (directory / "simulation.json").write_text(json.dumps(report))


def write_artifacts(directory, design):
    directory.mkdir(parents=True, exist_ok=True)
    roles = {
        "F_Cu": "Copper,L1,Top",
        "B_Cu": f"Copper,L{design['layers']},Bot",
        "In1_Cu": "Copper,L2,Inr",
        "In2_Cu": "Copper,L3,Inr",
        "F_Mask": "Soldermask,Top",
        "B_Mask": "Soldermask,Bot",
        "F_Silkscreen": "Legend,Top",
        "B_Silkscreen": "Legend,Bot",
        "F_Paste": "Paste,Top",
        "B_Paste": "Paste,Bot",
        "Edge_Cuts": "Profile,NP",
    }
    for name in pcbway._gerber_names(design["layers"]):
        layer = name.removeprefix("board-").split(".")[0]
        (directory / name).write_text(
            f"%TF.FileFunction,{roles[layer]}*%\n%FSLAX46Y46*%\n%MOMM*%\n"
            "%ADD10C,0.100000*%\nD10*\nX1000000Y-1000000D03*\nM02*\n"
        )
    (directory / "board-Edge_Cuts.gm1").write_text(REAL_EDGE_CUTS)
    (directory / "board.drl").write_text(REAL_DRILL)
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    with (directory / "assembly.pdf").open("wb") as handle:
        pdf.write(handle)
    with (directory / "bom.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Reference", "Value", "Footprint", "MPN"])
        for component in design["components"]:
            writer.writerow(
                [
                    component["ref"],
                    component["value"],
                    component["footprint"],
                    component["mpn"],
                ]
            )
    with (directory / "position.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side"])
        for component in design["components"]:
            writer.writerow(
                [
                    component["ref"],
                    component["value"],
                    component["footprint"],
                    f"{component['x']:.6f}",
                    f"{-component['y']:.6f}",
                    f"{-component['rotation']:.6f}",
                    "top",
                ]
            )
    write_simulation(directory, design)


def archive_text(directory, name):
    with zipfile.ZipFile(directory / "pcbway-submission.zip") as archive:
        return archive.read(name).decode()


@pytest.fixture
def ready(tmp_path):
    design = make_design()
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    return directory, design


def test_a_run_without_points_waits_for_a_sign_off_with_an_allowlisted_archive(ready):
    directory, design = ready
    gate = package(directory, design)
    assert (gate["status"], gate["points"], gate["sign_off"]) == ("needs_sign_off", [], None)
    assert gate["submission_files"] == []
    archive_path = directory / pcbway.SUBMISSION
    assert gate["submission_sha256"] == hashlib.sha256(archive_path.read_bytes()).hexdigest()
    assert {step["status"] for step in gate["steps"]} == {"pass"}
    assert gate["simulation"] == {"passed": len(passing_garage_runs()), "cases": len(passing_garage_runs())}
    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == EXPECTED_ARCHIVE
    cpl = archive_text(directory, "pcbway-cpl.csv")
    assert "U1,7.000,-12.600,Top,0" in cpl
    assert "J2,36.540,-6.980,Top,270" in cpl
    assert "Designator,Quantity,Value,Footprint,MPN" in archive_text(
        directory, "pcbway-bom.csv"
    )
    assert REVISION in archive_text(directory, "pcbway-checklist.md")


def test_real_exported_placement_matches_native_frame(tmp_path):
    design = make_design(
        components=[
            {
                "ref": "U1",
                "value": "ESP32-MINI-1-N4",
                "footprint": "Espressif:ESP32-MINI-1",
                "mpn": "ESP32-MINI-1-N4",
                "pins": {"11": "SIGNAL"},
                "mcu": {"target": "esp32-mini-1-n4", "pads": {"32": "11"}, "source": "https://example.com/mcu"},
                "x": 7.0,
                "y": 12.6,
                "rotation": 0,
            },
            {
                "ref": "J2",
                "value": "Conn_01x06",
                "footprint": "Connector_JST:JST_GH",
                "mpn": "BM06B-GHS-TBT",
                "x": 36.54,
                "y": 6.98,
                "rotation": 90,
            },
            {
                "ref": "J3",
                "value": "USB4085",
                "footprint": "Connector_USB:USB_C_Receptacle_GCT_USB4085",
                "mpn": "USB4085-GF-A",
                "x": 2.45,
                "y": 23.9,
                "rotation": 0,
            },
        ]
    )
    directory = tmp_path / "real"
    write_artifacts(directory, design)
    (directory / "position.csv").write_text(REAL_POSITION)
    assert messages(directory, design) == []
    cpl = archive_text(directory, "pcbway-cpl.csv")
    assert "J2,36.540,-6.980,Top,270" in cpl
    assert "J3,2.450,-23.900,Top,0" in cpl


def test_cpl_is_unshifted_native_frame_not_lower_left(ready):
    directory, design = ready
    messages(directory, design)
    cpl = archive_text(directory, "pcbway-cpl.csv")
    assert "17.400" not in cpl
    assert "U1,7.000,-12.600" in cpl


def test_checklist_documents_origin_units_axis_and_rotation(ready):
    directory, design = ready
    messages(directory, design)
    checklist = (directory / "pcbway-checklist.md").read_text()
    assert "top-left corner" in checklist
    assert "Units: mm" in checklist
    assert "Y increases upward (Y = -design y)" in checklist
    assert "Rotation = -design rotation, modulo 360" in checklist
    assert "waits for the owner's sign-off" in checklist and "blocked" not in checklist


def test_shifted_outline_blocks(ready):
    directory, design = ready
    # Same rectangle shifted to Y 0..30, as a lower-left origin export would produce.
    shifted = "%FSLAX46Y46*%\n%MOMM*%\nX0Y0D02*\nX40000000Y0D01*\nX40000000Y30000000D01*\nX0Y30000000D01*\nM02*\n"
    (directory / "board-Edge_Cuts.gm1").write_text(shifted)
    reasons = messages(directory, design)
    assert any(item.startswith("outline: Edge_Cuts does not span") for item in reasons)


def test_drill_outside_board_blocks(ready):
    directory, design = ready
    (directory / "board.drl").write_text(REAL_DRILL.replace("X2.45Y-23.9", "X2.45Y5.0"))
    assert (
        "Some holes are outside the board (board.drl)."
        in messages(directory, design)
    )


def test_checklist_written_when_archive_blocked(ready):
    directory, design = ready
    (directory / "pcbway-submission.zip").write_bytes(b"stale")
    (directory / "board-F_Cu.gtl").unlink()
    gate = package(directory, design)
    assert gate["status"] == "blocked" and gate["submission_sha256"] is None
    assert not (directory / "pcbway-submission.zip").exists()
    checklist = unescape((directory / "pcbway-checklist.md").read_text())
    assert "**blocked**" in checklist and "file: board-F_Cu.gtl missing or empty" in checklist


def test_placement_tolerances_are_separate(ready):
    _, design = ready
    j2 = design["components"][2]
    close = {"PosX": "36.545", "PosY": "-6.985", "Rot": "-90.005", "Side": "top"}
    assert pcbway._component_placement_reasons(j2, close, design) == []
    rotated = {**close, "Rot": "-90.5"}
    assert pcbway._component_placement_reasons(j2, rotated, design) == [
        "placement: J2 rotation differs from design"
    ]
    moved = {**close, "PosX": "36.6"}
    assert any(
        "J2 XY differs" in item
        for item in pcbway._component_placement_reasons(j2, moved, design)
    )


@pytest.mark.parametrize("revision", ["", "   "])
def test_empty_revision_blocks(ready, revision):
    directory, design = ready
    assert messages(directory, design, revision) == ["revision: missing"]
    assert not (directory / "pcbway-submission.zip").exists()


def test_empty_simulation_revision_blocks(ready):
    directory, design = ready
    write_simulation(directory, design, revision="")
    assert "simulation: revision does not match the current revision" in pcbway._simulation_reasons(directory, design, REVISION)


@pytest.mark.parametrize(
    "overrides, reason",
    [
        ({"revision": "b" * 32}, "revision does not match"),
        ({"design_sha256": "0" * 64}, "design digest does not match"),
        ({"passed": False}, "not passed"),
        ({"blockers": ["supply failed"]}, "blockers present"),
        ({"runs": []}, "no runs"),
        ({"profile": ""}, "profile missing or unsupported"),
        ({"profile": "unsupported"}, "profile missing or unsupported"),
    ],
)
def test_mismatched_or_partial_report_blocks(ready, overrides, reason):
    directory, design = ready
    write_simulation(directory, design, **overrides)
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert any(reason in item for item in reasons)


@pytest.mark.parametrize(
    "run, problem",
    [
        (make_run(passed=False), "did not pass"),
        (make_run(status="error"), "is stale or incomplete"),
        (make_run(engine="spice-lite"), "is not from the ngspice solver"),
        (make_run(blockers=["Analysis endpoint failed."]), "has blockers"),
        (
            make_run(checks=[{"name": "Analysis endpoint", "status": "fail"}]),
            "has failed or unknown checks",
        ),
        (
            make_run(checks=[{"name": "Analysis endpoint", "status": "unknown"}]),
            "has failed or unknown checks",
        ),
        (make_run(checks=[]), "has no checks"),
        (make_run(checks="pass"), "has no checks"),
        (make_run(settings=None), "has malformed settings"),
        ("not a run", "is malformed"),
    ],
)
def test_malformed_failed_or_stale_run_blocks(ready, run, problem):
    directory, design = ready
    write_simulation(directory, design, runs=[make_run(), run])
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert any(item.startswith(f"simulation: run 2 {problem}") for item in reasons)


def test_missing_stimulus_is_stale(ready):
    directory, design = ready
    runs = passing_garage_runs()
    del runs[1]["stimulus"]
    write_simulation(directory, design, runs=runs)
    reason = "simulation: run 2 is stale: no stimulus recorded; rerun qualification"
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert reasons == [reason]


@pytest.mark.parametrize("stimulus", [
    {"status": "rejected"},
    {"kind": "pin-trace", "method": "emulated-peripheral", "sha256": "a" * 64},
    {**make_run()["stimulus"], "sha256": "0" * 64},
    {**make_run()["stimulus"], "method": "mock"},
    {**make_run()["stimulus"], "label": "untrusted"},
    None,
    [],
])
def test_noncanonical_stimulus_blocks_archive(ready, stimulus):
    directory, design = ready
    runs = passing_garage_runs()
    runs[1]["stimulus"] = stimulus
    write_simulation(directory, design, runs=runs)
    assert pcbway._simulation_reasons(directory, design, REVISION) == [
        "simulation: run 2 was not driven by the pinned calculation"
    ]


def test_unreadable_capture_blocks_archive(ready, monkeypatch):
    from tracecad.circuits.garage import model as garage_model

    directory, design = ready

    def fail():
        raise OSError("private detail")

    monkeypatch.setattr(garage_model, "capture_identity", fail)
    assert pcbway._simulation_reasons(directory, design, REVISION) == ["simulation: pinned capture unreadable"]


@pytest.mark.parametrize("profile", ["passive", "led"])
def test_other_profiles_do_not_require_or_examine_stimulus(ready, profile):
    directory, design = ready
    run = make_run()
    del run["stimulus"]
    write_simulation(directory, design, profile=profile, runs=[run, make_run(stimulus=["invalid"])])
    assert pcbway._simulation_reasons(directory, design, REVISION) == []


def test_export_gate_is_enforced_for_canonical_stimulus(ready, monkeypatch):
    from types import SimpleNamespace

    from tracecad import evidence

    directory, design = ready
    monkeypatch.setattr(evidence, "evaluate_stimulus", lambda *args, **kwargs: SimpleNamespace(passed=False))
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert reasons == [f"simulation: run {index} was not driven by the pinned calculation"
                       for index, _ in enumerate(passing_garage_runs(), 1)]


@pytest.mark.parametrize(("original", "replacement"), [
    ('"method": "calculation"', '"method": "mock", "method": "calculation"'),
    ('"stimulus": {', '"stimulus": null, "stimulus": {'),
])
def test_duplicate_simulation_members_block_archive(ready, original, replacement):
    directory, design = ready
    path = directory / pcbway.SIMULATION
    text = path.read_text()
    assert original in text
    path.write_text(text.replace(original, replacement, 1))
    assert pcbway._read_json(path) is not None
    assert pcbway._simulation_reasons(directory, design, REVISION) == [
        "simulation: simulation.json missing or unreadable"
    ]


def test_an_exception_in_the_stimulus_check_is_a_reason(ready, monkeypatch):
    from tracecad import evidence

    directory, design = ready

    def fail(*args, **kwargs):
        raise RuntimeError("private gate detail")

    monkeypatch.setattr(evidence, "evaluate_stimulus", fail)
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert reasons == [f"simulation: run {index} was not driven by the pinned calculation"
                       for index, _ in enumerate(passing_garage_runs(), 1)]
    assert "private gate detail" not in str(reasons)


@pytest.mark.skipif(not shutil.which("ngspice"), reason="requires ngspice")
def test_original_garage_report_blocks_export_on_handover_continuity(tmp_path, original_garage):
    from tracecad.qualification import simulate

    design = original_garage
    report = simulate(design, REVISION)
    assert not report["passed"]
    failing = [index for index, run in enumerate(report["runs"], start=1) if not run["passed"]]
    handover = [index for index, run in enumerate(report["runs"], start=1)
                if run["settings"]["scenario"] in {"handover", "handover_command"}]
    assert handover and failing == handover
    for index in handover:
        statuses = {check.get("name"): check.get("status") for check in report["runs"][index - 1]["checks"]}
        assert statuses.get("Source handover") == "pass"
        assert statuses.get("Handover continuity") == "fail"
    (tmp_path / pcbway.SIMULATION).write_text(json.dumps(report, allow_nan=False, indent=2))
    reasons = pcbway._simulation_reasons(tmp_path, design, REVISION)
    for index in handover:
        assert f"simulation: run {index} has failed or unknown checks" in reasons


def test_export_rechecks_layout_even_with_matching_report_digest(tmp_path):
    from tracecad.cli import example

    design = example("garage-controller")
    design.pop("routing")
    report = {"revision": REVISION, "design_sha256": pcbway.design_digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    (tmp_path / pcbway.SIMULATION).write_text(json.dumps(report))
    reasons = pcbway._simulation_reasons(tmp_path, design, REVISION)
    assert any("layout" in reason for reason in reasons)


def test_garage_policy_requires_current_inventory_and_named_checks():
    runs = passing_garage_runs()
    assert policy.run_reasons(runs) == []
    assert policy.run_reasons(runs[:-1])
    command = next(run for run in runs if run["settings"]["scenario"] == "handover_command")
    command["checks"] = [check for check in command["checks"] if check["name"] != "Command pulse width"]
    assert policy.run_reasons(runs)


def test_failed_handover_continuity_check_blocks_archive(ready):
    directory, design = ready
    runs = passing_garage_runs()
    index = next(i for i, run in enumerate(runs) if run["settings"]["scenario"] == "handover")
    check = next(check for check in runs[index]["checks"] if check["name"] == "Handover continuity")
    check["status"] = "fail"
    write_simulation(directory, design, runs=runs)
    reasons = pcbway._simulation_reasons(directory, design, REVISION)
    assert f"simulation: run {index + 1} has failed or unknown checks" in reasons


def test_missing_simulation_blocks(ready):
    directory, design = ready
    (directory / "simulation.json").unlink()
    assert pcbway._simulation_reasons(directory, design, REVISION) == [
        "simulation: simulation.json missing or unreadable"
    ]


def test_missing_gerber_layer_blocks(ready):
    directory, design = ready
    (directory / "board-B_Cu.gbl").unlink()
    assert "file: board-B_Cu.gbl missing or empty" in messages(directory, design)


def test_gerber_without_m02_blocks(ready):
    directory, design = ready
    (directory / "board-In1_Cu.g1").write_text("X0Y0D02*\n")
    assert "file: board-In1_Cu.g1 does not end with M02*" in messages(directory, design)


def test_two_layer_board_needs_no_inner_layers(ready):
    directory, design = ready
    design = make_design(layers=2)
    write_artifacts(directory, design)
    for inner in ("board-In1_Cu.g1", "board-In2_Cu.g2"):
        (directory / inner).unlink()
    assert messages(directory, design) == []


def test_drill_without_plated_section_blocks(ready):
    directory, design = ready
    (directory / "board.drl").write_text("M48\nT1C0.3\nX1Y-1\nM30\n")
    assert "The board has no plated holes." in messages(directory, design)


def test_non_pdf_assembly_blocks(ready):
    directory, design = ready
    (directory / "assembly.pdf").write_text("not a pdf")
    assert "assembly: assembly.pdf missing or not a PDF" in messages(directory, design)


@pytest.mark.parametrize("content", [b"%PDF-1.5\n%%EOF\n", b"%PDF-1.4 garbage"])
def test_fake_pdf_blocks(ready, content):
    directory, design = ready
    (directory / "assembly.pdf").write_bytes(content)
    assert any(
        "assembly:" in reason
        for reason in messages(directory, design)
    )


def test_pdf_without_pages_blocks(ready):
    directory, design = ready
    with (directory / "assembly.pdf").open("wb") as handle:
        PdfWriter().write(handle)
    assert any(
        "assembly:" in reason
        for reason in messages(directory, design)
    )


@pytest.mark.parametrize(
    "replacement",
    [
        "M02*\n",
        "%TF.FileFunction,Copper,L4,Bot*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nX1Y-1D03*\nM02*\n",
        "%TF.FileFunction,Copper,L1,Top*%\n%FSLAX46Y46*%\n%MOMM*%\nX1Y-1D03*\nM02*\n",
        "%TF.FileFunction,Copper,L1,Top*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD11*\nX1Y-1D03*\nM02*\n",
    ],
)
def test_invalid_copper_gerber_blocks(ready, replacement):
    directory, design = ready
    (directory / "board-F_Cu.gtl").write_text(replacement)
    assert any(
        "board-F_Cu.gtl" in reason
        for reason in messages(directory, design)
    )
    assert not (directory / "pcbway-submission.zip").exists()


def test_blank_paste_layer_is_allowed(ready):
    directory, design = ready
    (directory / "board-B_Paste.gbp").write_text(
        "%TF.FileFunction,Paste,Bot*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    )
    assert messages(directory, design) == []


def test_placement_origin_requires_sourced_decision(ready):
    directory, design = ready
    design["evidence"] = [
        entry
        for entry in design["evidence"]
        if entry["id"] != "pcbway-placement-origin"
    ]
    write_simulation(directory, design)
    assert any(
        "pcbway-placement-origin" in reason
        for reason in messages(directory, design)
    )


@pytest.mark.parametrize(
    "field,value",
    [("source", ""), ("status", "open"), ("category", "fact"), ("text", "")],
)
def test_placement_origin_must_be_a_sourced_resolved_decision(ready, field, value):
    directory, design = ready
    entry = next(
        item for item in design["evidence"] if item["id"] == "pcbway-placement-origin"
    )
    entry[field] = value
    write_simulation(directory, design)
    assert any(
        "pcbway-placement-origin" in reason
        for reason in messages(directory, design)
    )


def test_checklist_explains_footprint_anchor_datum(ready):
    directory, design = ready
    messages(directory, design)
    checklist = (directory / "pcbway-checklist.md").read_text()
    assert "Mid X" in checklist and "Mid Y" in checklist
    assert "footprint anchor" in checklist and "off-center" in checklist


def test_bom_missing_mpn_blocks(ready):
    directory, design = ready
    (directory / "bom.csv").write_text(
        "Reference,Value,Footprint,MPN\n"
        "U1,ESP32-MINI-1-N4,Espressif:ESP32-MINI-1,ESP32-MINI-1-N4\n"
        "R1,220,Resistor_SMD:R_0402_1005Metric,\n"
        "J2,Conn_01x06,Connector_JST:JST_GH,BM06B-GHS-TBT\n"
    )
    assert "bom: R1 MPN differs from design" in messages(directory, design)


def test_bom_missing_component_blocks(ready):
    directory, design = ready
    lines = (directory / "bom.csv").read_text().splitlines()
    (directory / "bom.csv").write_text(
        "\n".join(line for line in lines if not line.startswith("R1,")) + "\n"
    )
    assert "bom: R1 missing" in messages(directory, design)


def test_missing_position_reference_blocks(ready):
    directory, design = ready
    lines = (directory / "position.csv").read_text().splitlines()
    (directory / "position.csv").write_text(
        "\n".join(line for line in lines if not line.startswith("R1,")) + "\n"
    )
    assert "R1 is not in KiCad's placement file, so the assembler will not place it." in messages(directory, design)


def test_duplicate_position_reference_blocks(ready):
    directory, design = ready
    lines = (directory / "position.csv").read_text().splitlines()
    (directory / "position.csv").write_text("\n".join([*lines, lines[1]]) + "\n")
    assert "placement: duplicate reference U1" in messages(directory, design)


@pytest.mark.parametrize(
    "row, reason",
    [
        (
            "U1,ESP32,ESP32-MINI-1,9.000,-12.600,0,top",
            "placement: U1 XY differs from design",
        ),
        (
            "U1,ESP32,ESP32-MINI-1,7.000,12.600,0,top",
            "placement: U1 XY differs from design",
        ),
        (
            "U1,ESP32,ESP32-MINI-1,7.000,-12.600,90,top",
            "placement: U1 rotation differs from design",
        ),
        (
            "U1,ESP32,ESP32-MINI-1,7.000,-12.600,0,bottom",
            "placement: U1 must be on the top side",
        ),
        (
            "U1,ESP32,ESP32-MINI-1,nan,-12.600,0,top",
            "placement: U1 has non-finite coordinates",
        ),
        (
            "U1,ESP32,ESP32-MINI-1,x,-12.600,0,top",
            "placement: U1 has invalid coordinates",
        ),
    ],
)
def test_invalid_placement_blocks(ready, row, reason):
    directory, design = ready
    lines = (directory / "position.csv").read_text().splitlines()
    lines[1] = row
    (directory / "position.csv").write_text("\n".join(lines) + "\n")
    assert any(
        item.startswith(reason)
        for item in messages(directory, design)
    )


def test_component_outside_board_blocks(ready):
    directory, design = ready
    design["components"][0]["x"] = 41.0
    write_simulation(directory, design)
    assert "U1 is outside the board." in messages(directory, design)


def test_missing_or_unsourced_evidence_blocks(ready):
    directory, design = ready
    design["evidence"] = [
        entry for entry in design["evidence"] if entry["id"] != "pcbway-pinout"
    ]
    assert "Pad numbering and pin 1: still open (pcbway-pinout)." in messages(directory, design)
    design = make_design()
    design["evidence"][0]["source"] = " "
    write_simulation(directory, design)
    assert "Board stackup: still open (pcbway-stackup)." in messages(directory, design)


def test_pcbway_blocked_is_never_ignored(ready):
    directory, design = ready
    findings = [
        {"severity": "warning", "code": "pcbway_blocked", "message": "earlier blocker"}
    ]
    assert messages(directory, design, findings=findings) == [
        "earlier blocker"
    ]


def test_engineering_and_job_findings_block(ready):
    directory, design = ready
    findings = [
        {
            "severity": "warning",
            "code": "route_blocked",
            "message": "Net ACC_IN: no route",
        }
    ]
    assert messages(directory, design, findings=findings) == [
        "Net ACC_IN: no route"
    ]


@pytest.mark.parametrize("code", ["generic_symbols", "unlisted_pads"])
def test_findings_about_pins_require_a_resolved_pin_review(ready, code):
    directory, design = ready
    finding = [
        {"severity": "warning", "code": code, "message": "passive pins"}
    ]
    assert messages(directory, design, findings=finding) == []
    design = make_design(
        evidence=[entry for entry in RESOLVED_EVIDENCE if entry["id"] != "pin-review"]
    )
    write_simulation(directory, design)
    assert messages(directory, design, findings=finding) == [
        "passive pins"
    ]


@pytest.mark.parametrize("code", ["generic_symbols", "unlisted_pads"])
def test_a_pin_review_does_not_accept_an_error(ready, code):
    directory, design = ready
    finding = [{"severity": "error", "code": code, "message": "wrong pin"}]
    assert messages(directory, design, findings=finding) == ["wrong pin"]


def test_unsourced_pin_review_does_not_acknowledge_generic_symbols(ready):
    directory, design = ready
    for entry in design["evidence"]:
        if entry["id"] == "pin-review":
            entry["source"] = None
            entry["status"] = "open"
    write_simulation(directory, design)
    finding = [
        {"severity": "warning", "code": "generic_symbols", "message": "passive pins"}
    ]
    assert "passive pins" in messages(directory, design, findings=finding)


@pytest.mark.parametrize(
    "changes, finding_changes, accepted",
    [
        ({}, {}, True),
        ({"id": "overhang-u2"}, {}, False),
        ({"category": "datasheet"}, {}, False),
        ({"status": "open"}, {}, False),
        ({"source": " "}, {}, False),
        ({"text": " "}, {}, False),
        ({}, {"severity": "error"}, False),
        ({}, {"ref": ""}, False),
        ({}, {"ref": None}, False),
    ],
)
def test_overhang_requires_matching_sourced_decision(ready, changes, finding_changes, accepted):
    directory, design = ready
    evidence = {"id": "overhang-u1", "category": "decision", "text": "Intentional",
                "status": "resolved", "source": "Manufacturer guidance"}
    evidence.update(changes)
    design["evidence"].append(evidence)
    write_simulation(directory, design)
    finding = {"severity": "warning", "code": "courtyard_overhang", "ref": "U1",
               "message": "Courtyard extends beyond board"}
    finding.update(finding_changes)
    reasons = messages(directory, design, findings=[finding])
    assert ("Courtyard extends beyond board" not in reasons) is accepted


def test_checklist_written_when_artifacts_missing(tmp_path):
    directory = tmp_path / "empty"
    directory.mkdir()
    design = make_design()
    write_simulation(directory, design)
    reasons = messages(directory, design)
    assert "file: board-F_Cu.gtl missing or empty" in reasons
    assert "file: board-F_Cu.gtl missing or empty" in unescape((directory / "pcbway-checklist.md").read_text())
    assert not (directory / "pcbway-submission.zip").exists()


def test_archive_excludes_private_sources(ready):
    directory, design = ready
    (directory / "design.json").write_text(json.dumps(design))
    (directory / "board.kicad_pcb").write_text("(kicad_pcb)")
    assert messages(directory, design) == []
    with zipfile.ZipFile(directory / "pcbway-submission.zip") as archive:
        names = set(archive.namelist())
    assert "design.json" not in names and "board.kicad_pcb" not in names
    assert names == EXPECTED_ARCHIVE


@pytest.mark.parametrize(("finding", "record", "accepted"), [
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U1"}, {"id": "overhang-u1"}, True),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": " U1 "}, {"id": "overhang-u1"}, True),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U1"}, {"id": "overhang-u1", "category": "datasheet"}, False),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U1"}, {"id": "overhang-u1", "text": " "}, False),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U1"}, {"id": "overhang-u1", "source": ""}, False),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U1"}, {"id": "overhang-u1", "status": "open"}, False),
    ({"code": "courtyard_overhang", "severity": "warning", "ref": "U2"}, {"id": "overhang-u1"}, False),
    ({"code": "courtyard_overhang", "severity": "error", "ref": "U1"}, {"id": "overhang-u1"}, False),
    ({"code": "courtyard_overhang", "severity": "warning"}, {"id": "overhang-u1"}, False),
    *[({"code": code, "severity": severity}, record, accepted)
      for code in ("generic_symbols", "unlisted_pads")
      for severity, record, accepted in (("warning", {"id": "pin-review"}, True), ("warning", {}, False),
                                          ("error", {"id": "pin-review"}, False))],
    *[({"code": code, "severity": "warning"}, {"id": "pin-review"}, False)
      for code in ("no_validation_profile", "open_decision", "unverified_assumptions")],
    ({"code": "review_required", "severity": "warning"}, {}, False),
])
def test_finding_acceptance_baseline(finding, record, accepted):
    record = {"status": "resolved", "source": "source", "category": "decision", "text": "text", **record}
    assert (not pcbway.unsettled_findings([finding], {"evidence": [record]})) is accepted


@pytest.mark.parametrize(("category", "text", "satisfied"), [
    ("decision", "text", True), ("datasheet", "text", False), ("decision", " ", False),
])
def test_placement_origin_acceptance_baseline(category, text, satisfied):
    design = {"evidence": [{"id": "pcbway-placement-origin", "status": "resolved", "source": "source",
                            "category": category, "text": text}]}
    missing = {blocker["evidence"] for blocker in pcbway.evidence_blockers(design)}
    assert ("pcbway-placement-origin" in missing) is not satisfied


def remove_lines(path, reference):
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith(f"{reference},")))


def without_mpn(directory, design):
    design["components"][1]["mpn"] = ""
    write_artifacts(directory, design)


def not_placed(directory, design):
    remove_lines(directory / "position.csv", "J2")


def outside_the_board(directory, design):
    design["components"][1]["x"] = 41.0
    write_artifacts(directory, design)


def holes_outside(directory, design):
    (directory / "board.drl").write_text(REAL_DRILL.replace("X2.45Y-23.9", "X2.45Y5.0"))


def empty_copper(directory, design):
    path = directory / "board-In1_Cu.g1"
    path.write_text(path.read_text().replace("X1000000Y-1000000D03*\n", ""))


def no_plated_holes(directory, design):
    (directory / "board.drl").write_text("M48\nT1C0.3\nX1Y-1\nM30\n")


@pytest.mark.parametrize(("change", "code", "ref", "message"), [
    (without_mpn, "missing_mpn", "R1", "R1 has no manufacturer part number."),
    (not_placed, "not_in_placement_file", "J2",
     "J2 is not in KiCad's placement file, so the assembler will not place it."),
    (outside_the_board, "part_off_board", "R1", "R1 is outside the board."),
    (holes_outside, "holes_off_board", None, "Some holes are outside the board (board.drl)."),
    (empty_copper, "empty_copper_layer", None, "Copper layer In1.Cu is empty."),
    (no_plated_holes, "no_plated_holes", None, "The board has no plated holes."),
])
def test_the_owner_may_accept_a_fact_of_the_design(ready, change, code, ref, message):
    directory, design = ready
    change(directory, design)
    gate = package(directory, design)
    assert [(point["kind"], point["code"], point["ref"], point["message"]) for point in gate["points"]] == [
        ("warning", code, ref, message)]
    assert gate["status"] == "needs_sign_off" and (directory / pcbway.SUBMISSION).is_file()
    assert next(step for step in gate["steps"] if step["id"] == "pcbway_rules")["status"] == "open"


def broken_gerber(directory, design):
    path = directory / "board-F_Cu.gtl"
    path.write_text(path.read_text().removesuffix("M02*\n"))


def empty_outline(directory, design):
    path = directory / "board-Edge_Cuts.gm1"
    path.write_text(re.sub(r"(?m)^(X\d+Y-?\d+)D01\*$", r"\1D02*", path.read_text()))


def broken_pdf(directory, design):
    (directory / "assembly.pdf").write_text("no PDF")


def other_part_list(directory, design):
    remove_lines(directory / "bom.csv", "R1")


def drill_without_a_start(directory, design):
    (directory / "board.drl").write_text("M30\n")


@pytest.mark.parametrize("change", [broken_gerber, empty_outline, broken_pdf, other_part_list, drill_without_a_start])
def test_nobody_can_accept_a_broken_export(ready, change):
    directory, design = ready
    change(directory, design)
    gate = package(directory, design)
    assert {point["kind"] for point in gate["points"]} == {"broken"}
    assert gate["status"] == "blocked" and not (directory / pcbway.SUBMISSION).exists()
    assert {step["id"]: step["status"] for step in gate["steps"]} == {
        "checks": "pass", "simulation": "pass", "firmware": "pass", "pcbway_rules": "fail",
        "review_package": "pass", "submission_package": "fail"}


def test_the_placement_file_leaves_out_a_mounting_hole(ready):
    directory, design = ready
    design["components"].append({"ref": "H1", "value": "MountingHole", "footprint": "MountingHole:M3", "mpn": "",
                                 "x": 3, "y": 3, "rotation": 0})
    write_artifacts(directory, design)
    remove_lines(directory / "position.csv", "H1")
    gate = package(directory, design)
    assert gate["status"] == "needs_sign_off"
    assert {point["message"] for point in gate["points"]} == {
        "H1 has no manufacturer part number.",
        "H1 is not in KiCad's placement file, so the assembler will not place it."}
    lines = archive_text(directory, "pcbway-cpl.csv").splitlines()
    assert [line.split(",")[0] for line in lines] == ["Designator", "U1", "R1", "J2"]


def test_failures_can_be_signed_but_checks_that_did_not_run_can_not(ready):
    directory, design = ready
    error = {"severity": "error", "code": "clearance", "message": "Too close"}
    gate = package(directory, design, findings=[error])
    assert gate["status"] == "needs_sign_off" and gate["points"][0]["kind"] == "error"
    assert gate["steps"][0]["status"] == "fail" and gate["steps"][0]["detail"] == "Too close"
    gate = package(directory, design, findings=[error, {**error, "code": "parity_unavailable"}])
    assert gate["status"] == "blocked" and gate["points"][0]["kind"] == "broken"


def test_the_findings_of_a_run_repeat_its_other_blockers_once(ready):
    directory, design = ready
    not_placed(directory, design)
    findings = [{"severity": "warning", "code": "silk", "message": "Silkscreen overlap"}]
    report = json.loads((directory / pcbway.SIMULATION).read_text())
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(qualification, "simulate", lambda *_: report)
        gate = qualify(directory, design, REVISION, findings)
    assert findings == [
        {"severity": "warning", "code": "silk", "message": "Silkscreen overlap"},
        *({"severity": "warning", **{key: blocker[key] for key in ("code", "message", "ref") if key in blocker}}
          for blocker in gate["blockers"][1:])]


def release_bench(bench_id, corners):
    """A release bench that holds its rail between 0 V and 5 V in every corner."""
    return {"id": bench_id, "analysis": "op", "corners": [{"id": corner} for corner in corners],
            "probes": [{"id": "rail", "kind": "voltage", "net": "rail"}],
            "assertions": [{"id": "rail", "requirement": "rail", "probe": "rail", "metric": "last", "minimum": 0, "maximum": 5}]}


def release_design(benches, **changes):
    """A design whose only content is its simulation, so that no part finding can hide what is under test."""
    spec = {"version": 1, "ground": "GND", "bindings": {}, "requirements": {"rail": "The rail stays between 0 V and 5 V."},
            "testbenches": benches}
    return {"name": "release-test", "components": [], "simulation_spec": spec, **changes}


GENERAL_DESIGN = release_design([release_bench("supply", ["hot"])])


def general_run(**changes):
    return {"settings": {"bench": "supply", "corner": "hot"}, "purpose": "release", "status": "simulated", "passed": True,
            "checks": [{"name": "rail", "status": "pass", "value": 1.0, "margin": 0.5}], **changes}


def general_report(**changes):
    return {"profile": "general", "passed": True, "blockers": [], "open": [], "runs": [general_run()],
            "inventory": [{"bench": "supply", "corner": "hot"}], "limitations": [], **changes}


def general_blockers(directory, report, archived=None, design=GENERAL_DESIGN):
    (directory / pcbway.SIMULATION).write_text(json.dumps(report if archived is None else archived))
    blockers = pcbway.simulation_blockers(directory, design, REVISION, report)
    return [(blocker["kind"], blocker["names"]) for blocker in blockers]


def release_report(monkeypatch, design, failing=(), calls=None):
    """What the release qualification of a design reports, with a solver that fails the cases in `failing`."""
    def run(_design, settings):
        case = (settings["bench"], settings["corner"])
        if calls is not None:
            calls.append(case)
        status = "fail" if case in failing else "pass"
        return {"status": "simulated", "engine": "ngspice", "version": "test",
                "checks": [{"name": "rail", "status": status, "value": 1.0, "margin": 0.5}], "limitations": []}

    monkeypatch.setattr(service, "run", run)
    return release_qualification.qualify(design, REVISION)


def release_messages(directory, design, report):
    """The blockers of a report as (kind, message), with the report stored for this run."""
    (directory / pcbway.SIMULATION).write_text(json.dumps(report))
    return [(blocker["kind"], blocker["message"]) for blocker in pcbway.simulation_blockers(directory, design, REVISION, report)]


def test_a_general_simulation_names_everything_that_is_open(tmp_path):
    failed = {"message": "Check rail fails in 1 case.", "names": ["hot"], "failed": True}
    gap = {"message": "1 part has no simulation model.", "names": ["J1"], "failed": False}
    failing_run = general_run(passed=False, checks=[{"name": "rail", "status": "fail", "value": 9.0, "margin": -4.0}])
    report = general_report(passed=False, open=[failed, gap], runs=[failing_run])
    assert general_blockers(tmp_path, report) == [("error", ["hot"]), ("simulation", ["J1"])]
    assert general_blockers(tmp_path, general_report()) == []
    inventory = [{"bench": "a", "corner": "b"}] * 3
    assert pcbway.simulation_result({**report, "inventory": inventory}) == {"passed": 0, "cases": 3}


@pytest.mark.parametrize("changes", [
    {"passed": False}, {"open": None}, {"runs": []}, {"runs": [general_run(passed=False)]}, {"runs": [], "inventory": []},
])
def test_a_general_report_that_contradicts_itself_is_broken(tmp_path, changes):
    blockers = general_blockers(tmp_path, general_report(**changes))
    assert blockers and all(blocker == ("broken", []) for blocker in blockers)


def test_release_qualification_simulates_only_release_benches(monkeypatch, tmp_path):
    design = release_design([release_bench("supply", ["nominal", "hot"])])
    design["diagnostic_suite"] = {"testbenches": [release_bench("diagnostic", ["override"])]}
    calls = []
    report = release_report(monkeypatch, design, calls=calls)
    assert calls == [("supply", "nominal"), ("supply", "hot")]
    assert report["inventory"] == [{"bench": "supply", "corner": "nominal"}, {"bench": "supply", "corner": "hot"}]
    assert report["passed"] and all(run["purpose"] == "release" for run in report["runs"])
    assert general_blockers(tmp_path, report, design=design) == []


def test_a_passing_diagnostic_never_passes_a_failing_release_case(monkeypatch, tmp_path):
    design = release_design([release_bench("supply", ["nominal", "hot"])])
    design["diagnostic_suite"] = {"testbenches": [release_bench("diagnostic", ["override"])]}
    report = release_report(monkeypatch, design, failing=[("supply", "hot")])
    assert not report["passed"]
    assert general_blockers(tmp_path, report, design=design) == [("error", ["hot"])]


def test_a_diagnostic_suite_never_stands_in_for_missing_release_benches(monkeypatch, tmp_path):
    design = release_design([])
    design["diagnostic_suite"] = {"testbenches": [release_bench("diagnostic", ["hot"])]}
    calls = []
    report = release_report(monkeypatch, design, calls=calls)
    assert calls == [] and not report["passed"]
    assert {kind for kind, _ in general_blockers(tmp_path, report, design=design)} == {"simulation"}


@pytest.mark.parametrize(("tamper", "expected"), [
    (lambda report: report["runs"].append({**report["runs"][0], "settings": {"bench": "diagnostic", "corner": "override"},
                                           "purpose": "diagnostic"}),
     "is a diagnostic run"),
    (lambda report: report["runs"][0].update(diagnostic_suite_digest="f" * 64), "is a diagnostic run"),
    (lambda report: report["runs"][0]["settings"].update(bench="diagnostic"), "is not the release case supply/nominal"),
    (lambda report: report["runs"][0].pop("purpose"), "is not stamped as a release run"),
    (lambda report: report.update(inventory=[{"bench": "diagnostic", "corner": "override"}]),
     "the declared cases are not the release cases"),
    (lambda report: report["runs"][0].pop("status"), "has no valid status"),
    (lambda report: report["runs"][0]["checks"][0].update(status="fail"), "do not support"),
    (lambda report: report["runs"][0]["checks"].append({"name": "extra", "status": "fail", "value": None, "margin": None}),
     "does not declare: extra"),
])
def test_tampered_reports_are_never_release_evidence(monkeypatch, tmp_path, tamper, expected):
    design = release_design([release_bench("supply", ["nominal", "hot"])])
    report = release_report(monkeypatch, design)
    tamper(report)
    blockers = release_messages(tmp_path, design, report)
    assert blockers and {kind for kind, _ in blockers} == {"broken"}
    assert any(expected in message for _, message in blockers)


def test_an_assertion_free_bench_never_passes_with_an_undeclared_check(monkeypatch, tmp_path):
    design = release_design([{"id": "supply", "analysis": "op", "corners": [{"id": "nominal"}]}])
    report = release_report(monkeypatch, design)
    assert report["runs"][0]["passed"] and report["runs"][0]["checks"]
    blockers = release_messages(tmp_path, design, report)
    assert any(kind == "broken" and "does not declare: rail" in message for kind, message in blockers)


def test_an_unrelated_open_point_never_hides_a_missing_release_case(monkeypatch, tmp_path):
    design = release_design([release_bench("supply", ["nominal", "hot"])])
    report = release_report(monkeypatch, design)
    report["runs"] = report["runs"][:1]
    report["passed"] = False
    report["open"] = [{"message": "1 part has no simulation model.", "names": ["J1"], "failed": False}]
    blockers = release_messages(tmp_path, design, report)
    assert any(kind == "broken" and "supply/hot" in message for kind, message in blockers)


def test_a_case_left_out_by_the_time_budget_is_listed_not_broken(monkeypatch, tmp_path):
    monkeypatch.setattr(release_qualification, "BUDGET_S", 0)
    design = release_design([release_bench("supply", ["nominal", "hot"])])
    report = release_report(monkeypatch, design)
    assert report["runs"] == [] and not report["passed"]
    blockers = release_messages(tmp_path, design, report)
    assert blockers and {kind for kind, _ in blockers} == {"simulation"}


def store_release_revision(store, design):
    def populate(path):
        (path / "design.json").write_text(json.dumps(design))
        for filename in SOURCE_FILES[1:]:
            (path / filename).write_text(filename)
        return []

    return store._publish(design["name"], None, populate)["revision"]


def test_the_persisted_diagnostic_suite_is_never_release_evidence(monkeypatch, tmp_path):
    from tracecad.sim import diagnostic_suite

    design = release_design([release_bench("supply", ["nominal"])],
                            components=[{"ref": "R1", "value": "1k", "pins": {"1": "OUT", "2": "GND"}}])
    design["simulation_spec"]["bindings"] = {"R1": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}}}
    store = Store(tmp_path / "store")
    revision = store_release_revision(store, design)
    saved = diagnostic_suite.apply(store, design["name"], revision, {"testbenches": [
        {"id": "diagnostic", "analysis": "op", "corners": [{"id": "override"}],
         "probes": [{"id": "out", "kind": "voltage", "net": "OUT"}]}]})
    assert diagnostic_suite.current(store, design["name"], revision)["digest"] == saved["digest"]
    stored = json.loads((store.source(design["name"], revision) / "design.json").read_text())
    calls = []
    report = release_report(monkeypatch, stored, calls=calls)
    assert calls == [("supply", "nominal")]
    assert all(run["purpose"] == "release" and "diagnostic_suite_digest" not in run for run in report["runs"])
    assert release_messages(tmp_path, stored, report) == []


def test_a_release_coverage_finding_is_a_simulation_point_not_an_engineering_check(ready):
    directory, design = ready
    finding = {"severity": "warning", "code": "release_coverage", "message": "Release coverage changed: power.", "benches": ["power"]}
    gate = package(directory, design, findings=[finding])
    steps = {step["id"]: step for step in gate["steps"]}
    assert steps["simulation"]["status"] == "open" and steps["simulation"]["detail"] == "Release coverage changed: power."
    assert steps["checks"]["status"] == "pass" and gate["status"] == "needs_sign_off"
    assert pcbway.finding_step(finding) == "simulation" and pcbway.finding_step({"code": "clearance"}) == "checks"


def test_the_archived_report_is_the_one_of_this_run(tmp_path):
    gap = {"message": "gap", "names": [], "failed": False}
    report = general_report(passed=False, open=[gap])
    assert general_blockers(tmp_path, report, archived=general_report()) == [("simulation", []), ("broken", [])]


@pytest.mark.parametrize(("runs", "kind"), [([], "simulation"), ([make_run(passed=False)], "error")])
def test_an_older_profile_lists_its_own_blockers_only(ready, runs, kind):
    directory, design = ready
    write_simulation(directory, design, passed=False, blockers=["ngspice is unavailable."], runs=runs)
    gate = package(directory, design)
    assert [(point["kind"], point["message"]) for point in gate["points"]] == [(kind, "ngspice is unavailable.")]
    assert gate["status"] == "needs_sign_off"


def test_a_report_of_an_older_profile_without_a_reason_is_broken(ready):
    directory, design = ready
    write_simulation(directory, design, passed=False)
    gate = package(directory, design)
    assert {point["kind"] for point in gate["points"]} == {"broken"} and gate["status"] == "blocked"


def test_checklist_lists_the_first_article_every_point_and_the_settled_records(ready):
    directory, design = ready
    text = "# Hot\n\n## Forged | <b>"
    design["evidence"].extend([
        {"id": "heat", "category": "question", "text": "Hot?", "status": "open", "disposition": {
            "needs": "built-board", "responsible": "Matt", "action": "Measure *it*.", "risk": "It burns.",
            "limit": "below 70 °C"}},
        {"id": "source-notes", "category": "datasheet", "text": "Rating", "status": "resolved", "source": text},
    ])
    write_artifacts(directory, design)
    heat = {"severity": "warning", "code": "open_question", "message": "Hot?", "evidence": "heat"}
    clearance = {"severity": "error", "code": "clearance", "message": "Too *close*"}
    gate = package(directory, design, findings=[heat, clearance, dict(clearance)])
    assert [point["kind"] for point in gate["points"]] == ["error", "built_board"]
    checklist = (directory / pcbway.CHECKLIST).read_text()
    headings = [line for line in checklist.splitlines() if line.startswith("## ")]
    assert headings[:4] == ["## First article", "## Open points", "## Simulation", "## Settled records"]
    assert "Forged" in checklist and not any("Forged" in heading for heading in headings)
    assert "*close*" not in checklist and "*it*" not in checklist and "<b>" not in checklist
    first = unescape(checklist.split("## First article")[1].split("## Open points")[0])
    for part in ("Matt", "Measure *it*.", "It burns.", "below 70 °C"):
        assert part in first
    rest = unescape(checklist)
    assert "Too *close* (2 times)" in rest
    settled = rest.split("## Settled records")[1]
    assert "source-notes" in settled and "- pin-review: datasheet" in settled
