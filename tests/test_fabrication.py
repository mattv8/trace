import copy
import csv
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter

from tracecad import fabrication
from tracecad.circuits.garage import policy
from tracecad.firmware.inventory import inventory
from tracecad.firmware.qualification import digest as firmware_digest
from tracecad.firmware.qualification import evaluate
from tracecad.jobs import Jobs
from tracecad.store import RevisionConflict, Store


def prepare_qualified(directory, design, revision, findings):
    """Exercise artifact checks with passing, policy-evaluated firmware evidence."""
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
    return fabrication.prepare(directory, design, revision, findings, firmware=firmware)

REVISION = "a" * 32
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
    "bom.csv",
    "positions.csv",
    "manufacturing-checklist.md",
    "firmware-qualification.json",
    "simulation.json",
    "release-decisions.json",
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
    for identifier in fabrication.ALL_REQUIRED_EVIDENCE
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
    for name in fabrication._gerber_names(design["layers"]):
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
    (directory / "erc.json").write_text(json.dumps({"sheets": [{"violations": []}]}))
    native = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    for name in ("drc.json", "parity.json"):
        (directory / name).write_text(json.dumps(native))


def archive_text(directory, name):
    with zipfile.ZipFile(directory / "manufacturing-submission.zip") as archive:
        return archive.read(name).decode()


def make_directory(tmp_path, **overrides):
    """Write artifacts for a design built with ``overrides``, so the simulation digest matches it."""
    design = make_design(**overrides)
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    return directory, design


@pytest.fixture
def ready(tmp_path):
    design = make_design()
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    return directory, design


def test_eligible_design_writes_allowlisted_submission(ready):
    directory, design = ready
    assert prepare_qualified(directory, design, REVISION, []) == []
    with zipfile.ZipFile(directory / "manufacturing-submission.zip") as archive:
        assert set(archive.namelist()) == EXPECTED_ARCHIVE
        entries = [line.split("  ", 1) for line in archive.read("SHA256SUMS.txt").decode().splitlines()]
        assert len(entries) == len(archive.namelist()) - 1
        assert {name for _, name in entries} == set(archive.namelist()) - {"SHA256SUMS.txt"}
        for digest, name in entries:
            assert digest == hashlib.sha256(archive.read(name)).hexdigest()
        rows = list(csv.DictReader(archive.read("bom.csv").decode().splitlines()))
        assert {row["Designator"]: int(row["Quantity"]) for row in rows} == {
            component["ref"]: 1 for component in design["components"]
        }
    cpl = archive_text(directory, "positions.csv")
    assert "U1,7.000,-12.600,Top,0" in cpl
    assert "J2,36.540,-6.980,Top,270" in cpl
    assert "Designator,Quantity,Value,Footprint,MPN" in archive_text(
        directory, "bom.csv"
    )
    assert REVISION in archive_text(directory, "manufacturing-checklist.md")


def test_board_only_features_are_not_bought_or_placed(ready):
    directory, design = ready
    design["components"].append({
        "ref": "H1", "value": "hole", "footprint": "MountingHole:M3",
        "x": 5, "y": 5, "rotation": 0, "assembly": "board-only",
    })
    assert fabrication._bom_reasons(directory, design) == []
    assert fabrication._placement_reasons(directory, design) == []
    assert all("H1" not in row["Designator"] for row in fabrication._bom_rows(design))
    assert all(row["Designator"] != "H1" for row in fabrication._cpl_rows(design))


def test_board_only_feature_outside_board_still_blocks(ready):
    directory, design = ready
    design["components"].append({
        "ref": "H1", "value": "hole", "footprint": "MountingHole:M3",
        "x": -1, "y": 5, "rotation": 0, "assembly": "board-only",
    })
    assert "placement: H1 is outside the board" in fabrication._placement_reasons(directory, design)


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
    assert prepare_qualified(directory, design, REVISION, []) == []
    cpl = archive_text(directory, "positions.csv")
    assert "J2,36.540,-6.980,Top,270" in cpl
    assert "J3,2.450,-23.900,Top,0" in cpl


def test_cpl_is_unshifted_native_frame_not_lower_left(ready):
    directory, design = ready
    prepare_qualified(directory, design, REVISION, [])
    cpl = archive_text(directory, "positions.csv")
    assert "17.400" not in cpl
    assert "U1,7.000,-12.600" in cpl


def test_checklist_documents_origin_units_axis_and_rotation(ready):
    directory, design = ready
    prepare_qualified(directory, design, REVISION, [])
    checklist = (directory / "manufacturing-checklist.md").read_text()
    assert "top-left corner" in checklist
    assert "Units: mm" in checklist
    assert "Y increases upward (Y = -design y)" in checklist
    assert "Rotation = -design rotation, modulo 360" in checklist
    assert "blocked" not in checklist.split("## Blockers")[0]


def test_shifted_outline_blocks(ready):
    directory, design = ready
    # Same rectangle shifted to Y 0..30, as a lower-left origin export would produce.
    shifted = "%FSLAX46Y46*%\n%MOMM*%\nX0Y0D02*\nX40000000Y0D01*\nX40000000Y30000000D01*\nX0Y30000000D01*\nM02*\n"
    (directory / "board-Edge_Cuts.gm1").write_text(shifted)
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert any(item.startswith("outline: Edge_Cuts does not span") for item in reasons)


def test_drill_outside_board_blocks(ready):
    directory, design = ready
    (directory / "board.drl").write_text(REAL_DRILL.replace("X2.45Y-23.9", "X2.45Y5.0"))
    assert (
        "drill: board.drl has holes outside the board origin frame"
        in prepare_qualified(directory, design, REVISION, [])
    )


def test_checklist_written_when_archive_blocked(ready):
    directory, design = ready
    (directory / "manufacturing-submission.zip").write_bytes(b"stale")
    assert prepare_qualified(directory, design, "b" * 32, [])
    assert not (directory / "manufacturing-submission.zip").exists()
    checklist = (directory / "manufacturing-checklist.md").read_text()
    assert "blocked" in checklist and "simulation: revision does not match" in checklist


def test_placement_tolerances_are_separate(ready):
    _, design = ready
    j2 = design["components"][2]
    close = {"PosX": "36.545", "PosY": "-6.985", "Rot": "-90.005", "Side": "top"}
    assert fabrication._component_placement_reasons(j2, close, design) == []
    rotated = {**close, "Rot": "-90.5"}
    assert fabrication._component_placement_reasons(j2, rotated, design) == [
        "placement: J2 rotation differs from design"
    ]
    moved = {**close, "PosX": "36.6"}
    assert any(
        "J2 XY differs" in item
        for item in fabrication._component_placement_reasons(j2, moved, design)
    )


@pytest.mark.parametrize("revision", ["", "   "])
def test_empty_revision_blocks(ready, revision):
    directory, design = ready
    assert prepare_qualified(directory, design, revision, []) == ["revision: missing"]
    assert not (directory / "manufacturing-submission.zip").exists()


def test_empty_simulation_revision_blocks(ready):
    directory, design = ready
    write_simulation(directory, design, revision="")
    assert "simulation: revision does not match the current revision" in prepare_qualified(
        directory, design, REVISION, []
    )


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
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert any(reason in item for item in reasons)
    assert not (directory / "manufacturing-submission.zip").exists()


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
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert any(item.startswith(f"simulation: run 2 {problem}") for item in reasons)


def test_missing_stimulus_is_stale_and_in_checklist(ready):
    directory, design = ready
    runs = passing_garage_runs()
    del runs[1]["stimulus"]
    write_simulation(directory, design, runs=runs)
    reason = "simulation: run 2 is stale: no stimulus recorded; rerun qualification"
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert reasons == [reason]
    assert reason in (directory / fabrication.CHECKLIST).read_text()
    assert not (directory / fabrication.SUBMISSION).exists()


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
    assert prepare_qualified(directory, design, REVISION, []) == [
        "simulation: run 2 was not driven by the pinned calculation"
    ]
    assert not (directory / fabrication.SUBMISSION).exists()


def test_unreadable_capture_blocks_archive(ready, monkeypatch):
    from tracecad.circuits.garage import model as garage_model

    directory, design = ready

    def fail():
        raise OSError("private detail")

    monkeypatch.setattr(garage_model, "capture_identity", fail)
    assert prepare_qualified(directory, design, REVISION, []) == ["simulation: pinned capture unreadable"]
    assert not (directory / fabrication.SUBMISSION).exists()


@pytest.mark.parametrize("profile", ["passive", "led"])
def test_other_profiles_do_not_require_or_examine_stimulus(ready, profile):
    directory, design = ready
    run = make_run()
    del run["stimulus"]
    write_simulation(directory, design, profile=profile, runs=[run, make_run(stimulus=["invalid"])])
    assert prepare_qualified(directory, design, REVISION, []) == []


def test_export_gate_is_enforced_for_canonical_stimulus(ready, monkeypatch):
    from types import SimpleNamespace

    from tracecad import evidence

    directory, design = ready
    monkeypatch.setattr(evidence, "evaluate_stimulus", lambda *args, **kwargs: SimpleNamespace(passed=False))
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert reasons == [f"simulation: run {index} was not driven by the pinned calculation"
                       for index, _ in enumerate(passing_garage_runs(), 1)]
    assert not (directory / fabrication.SUBMISSION).exists()


@pytest.mark.parametrize(("original", "replacement"), [
    ('"method": "calculation"', '"method": "mock", "method": "calculation"'),
    ('"stimulus": {', '"stimulus": null, "stimulus": {'),
])
def test_duplicate_simulation_members_block_archive(ready, original, replacement):
    directory, design = ready
    path = directory / fabrication.SIMULATION
    text = path.read_text()
    assert original in text
    path.write_text(text.replace(original, replacement, 1))
    assert fabrication._read_json(path) is not None
    assert prepare_qualified(directory, design, REVISION, []) == [
        "simulation: simulation.json missing or unreadable"
    ]
    assert not (directory / fabrication.SUBMISSION).exists()


def test_export_gate_exception_removes_archive_and_writes_checklist(ready, monkeypatch):
    from tracecad import evidence

    directory, design = ready
    (directory / fabrication.SUBMISSION).write_bytes(b"stale")

    def fail(*args, **kwargs):
        raise RuntimeError("private gate detail")

    monkeypatch.setattr(evidence, "evaluate_stimulus", fail)
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert reasons == [f"simulation: run {index} was not driven by the pinned calculation"
                       for index, _ in enumerate(passing_garage_runs(), 1)]
    checklist = (directory / fabrication.CHECKLIST).read_text()
    assert all(reason in checklist for reason in reasons)
    assert "private gate detail" not in checklist and "private gate detail" not in str(reasons)
    assert not (directory / fabrication.SUBMISSION).exists()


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
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report, allow_nan=False, indent=2))
    reasons = fabrication._simulation_reasons(tmp_path, design, REVISION)
    for index in handover:
        assert f"simulation: run {index} has failed or unknown checks" in reasons


def test_export_rechecks_layout_even_with_matching_report_digest(tmp_path):
    from tracecad.cli import example

    design = example("garage-controller")
    design.pop("routing")
    report = {"revision": REVISION, "design_sha256": fabrication.design_digest(design), "profile": "garage",
              "passed": True, "blockers": [], "runs": passing_garage_runs()}
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    reasons = fabrication._simulation_reasons(tmp_path, design, REVISION)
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
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert f"simulation: run {index + 1} has failed or unknown checks" in reasons
    assert not (directory / fabrication.SUBMISSION).exists()


def test_missing_simulation_blocks(ready):
    directory, design = ready
    (directory / "simulation.json").unlink()
    assert prepare_qualified(directory, design, REVISION, []) == [
        "simulation: simulation.json missing or unreadable"
    ]


def test_missing_gerber_layer_blocks(ready):
    directory, design = ready
    (directory / "board-B_Cu.gbl").unlink()
    assert "file: board-B_Cu.gbl missing or empty" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_gerber_without_m02_blocks(ready):
    directory, design = ready
    (directory / "board-In1_Cu.g1").write_text("X0Y0D02*\n")
    assert "file: board-In1_Cu.g1 does not end with M02*" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_two_layer_board_needs_no_inner_layers(ready):
    directory, design = ready
    design = make_design(layers=2)
    write_artifacts(directory, design)
    for inner in ("board-In1_Cu.g1", "board-In2_Cu.g2"):
        (directory / inner).unlink()
    assert prepare_qualified(directory, design, REVISION, []) == []


def test_drill_without_plated_section_blocks(ready):
    directory, design = ready
    (directory / "board.drl").write_text("M48\nT1C0.3\nX1Y-1\nM30\n")
    assert "drill: board.drl has no plated hole section" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_non_pdf_assembly_blocks(ready):
    directory, design = ready
    (directory / "assembly.pdf").write_text("not a pdf")
    assert "assembly: assembly.pdf missing or not a PDF" in prepare_qualified(
        directory, design, REVISION, []
    )


@pytest.mark.parametrize("content", [b"%PDF-1.5\n%%EOF\n", b"%PDF-1.4 garbage"])
def test_fake_pdf_blocks(ready, content):
    directory, design = ready
    (directory / "assembly.pdf").write_bytes(content)
    assert any(
        "assembly:" in reason
        for reason in prepare_qualified(directory, design, REVISION, [])
    )


def test_pdf_without_pages_blocks(ready):
    directory, design = ready
    with (directory / "assembly.pdf").open("wb") as handle:
        PdfWriter().write(handle)
    assert any(
        "assembly:" in reason
        for reason in prepare_qualified(directory, design, REVISION, [])
    )


@pytest.mark.parametrize(
    "replacement",
    [
        "M02*\n",
        "%TF.FileFunction,Copper,L4,Bot*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nX1Y-1D03*\nM02*\n",
        "%TF.FileFunction,Copper,L1,Top*%\n%FSLAX46Y46*%\n%MOMM*%\nX1Y-1D03*\nM02*\n",
        "%TF.FileFunction,Copper,L1,Top*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD10*\nX1Y-1D02*\nM02*\n",
        "%TF.FileFunction,Copper,L1,Top*%\n%FSLAX46Y46*%\n%MOMM*%\n%ADD10C,0.1*%\nD11*\nX1Y-1D03*\nM02*\n",
    ],
)
def test_invalid_copper_gerber_blocks(ready, replacement):
    directory, design = ready
    (directory / "board-F_Cu.gtl").write_text(replacement)
    assert any(
        "board-F_Cu.gtl" in reason
        for reason in prepare_qualified(directory, design, REVISION, [])
    )
    assert not (directory / "manufacturing-submission.zip").exists()


def test_blank_paste_layer_is_allowed(ready):
    directory, design = ready
    (directory / "board-B_Paste.gbp").write_text(
        "%TF.FileFunction,Paste,Bot*%\n%FSLAX46Y46*%\n%MOMM*%\nM02*\n"
    )
    assert prepare_qualified(directory, design, REVISION, []) == []


def test_missing_placement_origin_is_advisory(ready):
    directory, design = ready
    design["evidence"] = [
        entry
        for entry in design["evidence"]
        if entry["id"] != "placement-origin"
    ]
    write_simulation(directory, design)
    assert prepare_qualified(directory, design, REVISION, []) == []
    assert "placement&#45;origin" in (directory / "manufacturing-checklist.md").read_text()


@pytest.mark.parametrize(
    "field,value",
    [("source", ""), ("status", "open"), ("category", "fact"), ("text", "")],
)
def test_incomplete_placement_origin_is_advisory(ready, field, value):
    directory, design = ready
    entry = next(
        item for item in design["evidence"] if item["id"] == "placement-origin"
    )
    entry[field] = value
    write_simulation(directory, design)
    assert prepare_qualified(directory, design, REVISION, []) == []


def test_checklist_explains_footprint_anchor_datum(ready):
    directory, design = ready
    prepare_qualified(directory, design, REVISION, [])
    checklist = (directory / "manufacturing-checklist.md").read_text()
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
    assert "bom: R1 MPN differs from design" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_bom_missing_component_blocks(ready):
    directory, design = ready
    lines = (directory / "bom.csv").read_text().splitlines()
    (directory / "bom.csv").write_text(
        "\n".join(line for line in lines if not line.startswith("R1,")) + "\n"
    )
    assert "bom: R1 missing" in prepare_qualified(directory, design, REVISION, [])


def test_missing_position_reference_blocks(ready):
    directory, design = ready
    lines = (directory / "position.csv").read_text().splitlines()
    (directory / "position.csv").write_text(
        "\n".join(line for line in lines if not line.startswith("R1,")) + "\n"
    )
    assert "placement: R1 missing from position.csv" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_duplicate_position_reference_blocks(ready):
    directory, design = ready
    lines = (directory / "position.csv").read_text().splitlines()
    (directory / "position.csv").write_text("\n".join([*lines, lines[1]]) + "\n")
    assert "placement: duplicate reference U1" in prepare_qualified(
        directory, design, REVISION, []
    )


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
        for item in prepare_qualified(directory, design, REVISION, [])
    )


def test_component_outside_board_blocks(ready):
    directory, design = ready
    design["components"][0]["x"] = 41.0
    write_simulation(directory, design)
    assert "placement: U1 is outside the board" in prepare_qualified(
        directory, design, REVISION, []
    )


def test_missing_or_unsourced_evidence_is_advisory(ready):
    directory, design = ready
    design["evidence"] = [
        entry for entry in design["evidence"] if entry["id"] != "pinout-polarity"
    ]
    write_simulation(directory, design)
    assert prepare_qualified(directory, design, REVISION, []) == []
    design = make_design()
    design["evidence"][0]["source"] = " "
    write_simulation(directory, design)
    assert prepare_qualified(directory, design, REVISION, []) == []


def test_review_required_warning_does_not_block(ready):
    directory, design = ready
    findings = [{"severity": "warning", "code": "review_required", "message": "review"}]
    assert prepare_qualified(directory, design, REVISION, findings) == []


def test_review_required_that_is_not_a_warning_blocks(ready):
    directory, design = ready
    findings = [{"severity": "error", "code": "review_required", "message": "review"}]
    assert prepare_qualified(directory, design, REVISION, findings) == [
        "finding review_required: review"
    ]


def test_prior_manufacturing_warning_is_advisory(ready):
    directory, design = ready
    findings = [
        {"severity": "warning", "code": "manufacturing_blocked", "message": "earlier blocker"}
    ]
    assert prepare_qualified(directory, design, REVISION, findings) == []


@pytest.mark.parametrize("code", ["route_blocked", "routing_stale", "route_unsupported", "routed_path",
                                  "assembly_export_mismatch", "plane_cutout", "ground_plane"])
def test_machine_detected_routing_or_artifact_issues_remain_blocking(ready, code):
    directory, design = ready
    findings = [
        {
            "severity": "warning",
            "code": code,
            "message": "Net ACC_IN: no route",
        }
    ]
    assert any(code in reason for reason in prepare_qualified(directory, design, REVISION, findings))


@pytest.mark.parametrize("code", ["generic_symbols", "unlisted_pads"])
def test_pin_warnings_do_not_require_a_review(ready, code):
    directory, design = ready
    finding = [
        {"severity": "warning", "code": code, "message": "passive pins"}
    ]
    assert prepare_qualified(directory, design, REVISION, finding) == []
    design = make_design(
        evidence=[entry for entry in RESOLVED_EVIDENCE if entry["id"] != "pin-review"]
    )
    write_simulation(directory, design)
    assert prepare_qualified(directory, design, REVISION, finding) == []


@pytest.mark.parametrize("code", ["generic_symbols", "unlisted_pads"])
def test_a_pin_review_does_not_accept_an_error(ready, code):
    directory, design = ready
    finding = [{"severity": "error", "code": code, "message": "wrong pin"}]
    assert prepare_qualified(directory, design, REVISION, finding) == [f"finding {code}: wrong pin"]


def test_unsourced_pin_review_does_not_block_generic_symbol_warning(ready):
    directory, design = ready
    for entry in design["evidence"]:
        if entry["id"] == "pin-review":
            entry["source"] = None
            entry["status"] = "open"
    write_simulation(directory, design)
    finding = [
        {"severity": "warning", "code": "generic_symbols", "message": "passive pins"}
    ]
    assert prepare_qualified(directory, design, REVISION, finding) == []


@pytest.mark.parametrize(
    "changes, finding_changes",
    [
        ({}, {}),
        ({"id": "overhang-u2"}, {}),
        ({"category": "datasheet"}, {}),
        ({"status": "open"}, {}),
        ({"source": " "}, {}),
        ({"text": " "}, {}),
        ({}, {"severity": "error"}),
        ({}, {"ref": ""}),
        ({}, {"ref": None}),
    ],
)
def test_overhang_warning_is_advisory_but_error_blocks(ready, changes, finding_changes):
    directory, design = ready
    evidence = {"id": "overhang-u1", "category": "decision", "text": "Intentional",
                "status": "resolved", "source": "Manufacturer guidance"}
    evidence.update(changes)
    design["evidence"].append(evidence)
    write_simulation(directory, design)
    finding = {"severity": "warning", "code": "courtyard_overhang", "ref": "U1",
               "message": "Courtyard extends beyond board"}
    finding.update(finding_changes)
    reasons = prepare_qualified(directory, design, REVISION, [finding])
    assert ("finding courtyard_overhang: Courtyard extends beyond board" in reasons) == (
        finding["severity"] == "error"
    )


def test_checklist_written_when_artifacts_missing(tmp_path):
    directory = tmp_path / "empty"
    directory.mkdir()
    design = make_design()
    write_simulation(directory, design)
    reasons = prepare_qualified(directory, design, REVISION, [])
    assert "file: board-F_Cu.gtl missing or empty" in reasons
    assert (
        "- file: board-F_Cu.gtl missing or empty"
        in (directory / "manufacturing-checklist.md").read_text()
    )
    assert not (directory / "manufacturing-submission.zip").exists()


def test_archive_excludes_private_sources(ready):
    directory, design = ready
    (directory / "design.json").write_text(json.dumps(design))
    (directory / "board.kicad_pcb").write_text("(kicad_pcb)")
    assert prepare_qualified(directory, design, REVISION, []) == []
    with zipfile.ZipFile(directory / "manufacturing-submission.zip") as archive:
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
    ({"code": "review_required", "severity": "warning"}, {}, True),
    ({"code": "review_required", "severity": "error"}, {}, False),
    (None, {}, False),
])
def test_finding_acceptance_baseline(finding, record, accepted):
    record = {"status": "resolved", "source": "source", "category": "decision", "text": "text", **record}
    reasons = fabrication._finding_reasons([finding], fabrication._resolved_evidence({"evidence": [record]}))
    assert (not reasons) is accepted


@pytest.mark.parametrize(("category", "text", "satisfied"), [
    ("decision", "text", True), ("datasheet", "text", False), ("decision", " ", False),
])
def test_placement_origin_acceptance_baseline(category, text, satisfied):
    design = {"evidence": [{"id": "placement-origin", "status": "resolved", "source": "source",
                            "category": category, "text": text}]}
    reasons = fabrication._evidence_reasons(design, fabrication._resolved_evidence(design))
    assert any("placement-origin" in reason for reason in reasons) is not satisfied


def release_fixture():
    design = {"simulation_spec": {"testbenches": [
        {"id": "power", "corners": [{"id": "hot"}], "assertions": [{"id": "rail"}]},
        {"id": "probe", "purpose": "diagnostic", "assertions": [{"id": "rail"}]},
    ]}}
    run = {"purpose": "release", "settings": {"bench": "power", "corner": "hot"},
           "status": "simulated", "passed": True, "checks": [{"name": "rail", "status": "pass"}]}
    return design, {"runs": [run], "inventory": [{"bench": "power", "corner": "hot"}], "open": []}


@pytest.mark.parametrize("first_article", [False, True])
def test_legacy_release_run_without_purpose_and_explicit_nonrelease_runs(tmp_path, monkeypatch, first_article):
    from tracecad.sim import qualification

    design, report = release_fixture()
    report["design_sha256"] = fabrication.design_digest(design)
    run = report["runs"][0]
    run.pop("purpose")
    run.update({"engine": "ngspice", "blockers": []})
    monkeypatch.setattr(qualification, "reasons", lambda *_: [])
    monkeypatch.setattr(qualification, "first_article_reasons", lambda *_: [])

    def reasons():
        (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
        return fabrication._simulation_reasons(tmp_path, design, REVISION, report, first_article=first_article)

    assert not reasons()
    assert not fabrication._release_run_problems(run, ("power", "hot", frozenset({"rail"})))
    assert not fabrication._run_problems(run)
    for change in ({"purpose": "diagnostic"}, {"purpose": None}, {"purpose": "other"},
                   {"purpose": ""}, {"diagnostic_suite_digest": "a" * 64}):
        run.update(change)
        assert reasons() == ["simulation: report contains a diagnostic run"]
        assert fabrication._release_run_problems(run, ("power", "hot", frozenset({"rail"})))
        assert fabrication._run_problems(run)
        for key in change:
            run.pop(key)


@pytest.mark.parametrize("first_article", [False, True])
@pytest.mark.parametrize("change", [
    {"purpose": "diagnostic"}, {"purpose": None}, {"purpose": "exploratory"},
    {"diagnostic_suite_digest": "a" * 64}, {"diagnostic_suite_digest": ""},
])
def test_diagnostic_runs_never_qualify_a_package(tmp_path, monkeypatch, first_article, change):
    from tracecad.sim import qualification

    design, report = release_fixture()
    monkeypatch.setattr(qualification, "reasons", lambda *_: [])
    monkeypatch.setattr(qualification, "first_article_reasons", lambda *_: [])
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, REVISION, report, first_article=first_article) == []
    report["runs"][0].update(change)
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    reasons = fabrication._simulation_reasons(tmp_path, design, REVISION, report, first_article=first_article)
    assert reasons == ["simulation: report contains a diagnostic run"]


@pytest.mark.parametrize("tamper", [
    lambda report: report.update(inventory=[{"bench": "probe", "corner": "hot"}]),
    lambda report: report["runs"][0]["settings"].update(bench="probe"),
    lambda report: report["runs"][0].update(purpose=None),
    lambda report: report["runs"][0].pop("status"),
    lambda report: report["runs"][0]["checks"][0].update(status="fail"),
    lambda report: report["runs"][0]["checks"].append({"name": "extra", "status": "pass"}),
    lambda report: report.update(runs=[]),
])
def test_tampered_release_inventory_cannot_qualify(tmp_path, monkeypatch, tamper):
    from tracecad.sim import qualification

    design, report = release_fixture()
    monkeypatch.setattr(qualification, "reasons", lambda *_: [])
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert not fabrication._simulation_reasons(tmp_path, design, REVISION, report)
    tamper(report)
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, REVISION, report)


def test_release_inventory_accepts_implicit_nominal_corner(tmp_path, monkeypatch):
    from tracecad.sim import qualification

    design, report = release_fixture()
    design["simulation_spec"]["testbenches"][0].pop("corners")
    report["inventory"][0]["corner"] = "nominal"
    report["runs"][0]["settings"].pop("corner")
    monkeypatch.setattr(qualification, "reasons", lambda *_: [])
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert not fabrication._simulation_reasons(tmp_path, design, REVISION, report)


def test_release_coverage_requires_its_own_record():
    finding = {"severity": "warning", "code": "release_coverage",
               "message": "Release coverage changed: power.", "benches": ["power"]}
    assert fabrication.finding_step(finding) == "simulation"
    assert fabrication._finding_reasons([finding], set())
    assert not fabrication._finding_reasons([finding], {"release-coverage"})


def test_automatic_findings_keep_errors_but_make_review_warnings_advisory():
    findings = [
        {"severity": "warning", "code": "generic_symbols", "message": "Review pins"},
        {"severity": "warning", "code": "release_coverage", "message": "Coverage changed"},
        {"severity": "error", "code": "drc_clearance", "message": "Clearance violation"},
    ]
    assert fabrication._finding_reasons(findings, set(), automatic=True) == [
        "finding drc_clearance: Clearance violation"
    ]


def test_pin_review_is_advisory_but_cannot_clear_a_driver_error():
    findings = [
        {"severity": "warning", "code": "pin_driver_uncertain", "message": "Unknown enable"},
        {"severity": "error", "code": "pin_driver_conflict", "message": "Two drivers"},
        {"severity": "error", "code": "pin_undriven_input", "message": "Missing driver"},
    ]
    for resolved in (set(), {"pin-review"}):
        assert fabrication._finding_reasons(findings, resolved, automatic=True) == [
            "finding pin_driver_conflict: Two drivers",
            "finding pin_undriven_input: Missing driver",
        ]


def test_decision_reasons_only_require_undecided_simulation_warnings():
    from tracecad.manufacturing import decision_reasons

    decisions = {"items": [
        {"id": "simulation:one", "kind": "simulation", "title": "One", "decision": None},
        {"id": "simulation:two", "kind": "simulation", "title": "Two",
         "decision": {"kind": "risk"}},
        {"id": "firmware:one", "kind": "firmware", "title": "Firmware", "decision": None},
    ]}
    assert decision_reasons(decisions) == ["simulation: One"]


def test_automatic_gate_rejects_missing_native_reports(ready, monkeypatch):
    from tracecad import manufacturing

    directory, design = ready
    for name in ("erc.json", "drc.json", "parity.json"):
        (directory / name).unlink()
    gate = manufacturing.qualify(directory, design, REVISION, [])
    assert any(item["code"] == "native_checks_unavailable" for item in gate["blockers"])


def test_automatic_gate_does_not_drop_unreported_native_violations(ready, monkeypatch):
    from tracecad import manufacturing, qualification

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    (directory / "erc.json").write_text(json.dumps({"sheets": [{"violations": [
        {"severity": "warning", "type": "pin_not_connected", "description": "Unconnected pin"}
    ]}]}))
    gate = manufacturing.qualify(directory, design, REVISION, [])
    assert gate["status"] == "blocked"
    assert not (directory / manufacturing.SUBMISSION).exists()


def test_native_exclusions_are_informational(ready, monkeypatch):
    from tracecad import manufacturing, qualification

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    (directory / "erc.json").write_text(json.dumps({"sheets": [{"violations": [
        {"severity": "exclusion", "type": "excluded", "description": "Excluded pin"}
    ]}]}))
    gate = manufacturing.qualify(directory, design, REVISION,
                                 [{"severity": "info", "code": "excluded", "message": "Excluded pin"}])
    assert gate["status"] == "eligible", gate["blockers"]


@pytest.mark.parametrize("first_article", [False, True])
def test_disagreeing_native_reports_withhold_package(ready, monkeypatch, first_article):
    from tracecad import manufacturing, qualification

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    monkeypatch.setattr(manufacturing, "_approval_reasons", lambda *_: [])
    (directory / "erc.json").write_text(json.dumps({"sheets": [{"violations": []}]}))
    native = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    (directory / "drc.json").write_text(json.dumps(native))
    (directory / "parity.json").write_text(json.dumps({**native, "schematic_parity": [{}]}))
    gate = manufacturing.qualify(directory, design, REVISION, [], first_article={} if first_article else None)
    assert gate["status"] == "blocked"
    assert any(b["code"] == "native_checks_unavailable" and b["source_kind"] == "kicad" for b in gate["blockers"])
    assert next(step for step in gate["steps"] if step["id"] == "checks")["status"] == "fail"
    assert not (directory / manufacturing.SUBMISSION).exists()
    assert not (directory / manufacturing.FIRST_ARTICLE_SUBMISSION).exists()


def test_actions_preserve_grouped_details_refs_and_inputs():
    from tracecad.manufacturing import _actions

    blockers = [
        {"step": "checks", "code": "custom", "severity": "warning", "message": "First instruction.", "ref": "R1"},
        {"step": "checks", "code": "custom", "severity": "warning", "message": "Second instruction.", "ref": "R2"},
    ]
    original = json.loads(json.dumps(blockers))
    enriched, actions = _actions(blockers, {}, [])
    assert blockers == original
    assert all(item["source_kind"] == "kicad" for item in enriched)
    assert actions[0]["source_kind"] == "kicad"
    assert actions[0]["count"] == 2
    assert actions[0]["refs"] == ["R1", "R2"]
    assert actions[0]["action"] == "First instruction."
    assert actions[0]["details"] == ["Second instruction."]


def test_actions_do_not_repeat_single_sentence_title_as_detail():
    from tracecad.manufacturing import _actions

    blockers = [
        {"step": "checks", "code": "custom", "severity": "warning", "message": "Placement origin", "ref": "R1"},
    ]
    _, actions = _actions(blockers, {}, [])
    assert actions[0]["action"] == "Placement origin"
    assert actions[0]["details"] == []


def test_actions_keep_distinct_multi_sentence_action_and_message_details():
    from tracecad.manufacturing import _actions

    about = "Confirm the solder mask opening. Then regenerate the artwork."
    blockers = [
        {"step": "checks", "code": "custom", "severity": "warning",
         "message": "Mask web is 0.05 mm.", "ref": "R1", "evidence": "mask-web"},
    ]
    required = [{"id": "mask-web", "about": about}]
    _, actions = _actions(blockers, {}, required)
    assert actions[0]["action"] == "Confirm the solder mask opening."
    assert actions[0]["details"] == ["Then regenerate the artwork.", "Mask web is 0.05 mm."]


def test_release_rejects_contradictory_qualification_state(tmp_path, monkeypatch):
    from tracecad.sim import qualification

    design, report = release_fixture()
    monkeypatch.setattr(qualification, "reasons", lambda *_: [])
    monkeypatch.setattr(qualification, "first_article_reasons", lambda *_: [])
    report["qualification_state"] = "not_run"
    (tmp_path / fabrication.SIMULATION).write_text(json.dumps(report))
    assert fabrication._simulation_reasons(tmp_path, design, REVISION, report)


def test_release_coverage_is_advisory(ready, monkeypatch):
    from tracecad import qualification
    from tracecad.manufacturing import qualify

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    finding = {"severity": "warning", "code": "release_coverage",
               "message": "Release coverage changed: power.", "benches": ["power"]}
    findings = [finding]
    gate = qualify(directory, design, REVISION, findings)
    assert any(item["code"] == "release_coverage" and item["step"] == "simulation"
               and item["benches"] == ["power"] for item in gate["advisories"])
    assert next(step for step in gate["steps"] if step["id"] == "simulation")["status"] == "pass"
    assert findings.count(finding) == 1


def test_not_run_cases_are_accounted_but_tampering_is_not():
    from tracecad.sim.qualification import NOT_RUN

    design, report = release_fixture()
    report.update(runs=[], qualification_state="not_run",
                  open=[{"message": f"{NOT_RUN}: missing approval", "names": ["power/hot"]}])
    assert fabrication._release_reasons(design, report) == ["simulation: qualification did not run"]
    report["open"][0]["names"] = []
    assert any("not listed as not run" in reason for reason in fabrication._release_reasons(design, report))
    report["inventory"] = []
    assert any("declared cases" in reason for reason in fabrication._release_reasons(design, report))


def test_qualification_groups_missing_prerequisites(monkeypatch):
    from tracecad.sim import qualification

    spec = object()
    plan = [{"bench": "power", "corner": "hot"}, {"bench": "power", "corner": "cold"}]
    monkeypatch.setattr(qualification, "inventory", lambda _: plan)
    monkeypatch.setattr(qualification, "_parts", lambda *_: [])
    policy = lambda _: (["missing approval", "missing approval"], None, spec)
    report = qualification._qualify({}, REVISION, policy)
    assert report["qualification_state"] == "not_run"
    assert report["inventory"] == plan
    assert report["skipped"] == [{"cause": "missing approval", "cases": ["power/hot", "power/cold"]}]
    assert not report["runs"]
    assert report["passed"] is False


def test_qualification_without_spec_reports_skipped_causes():
    from tracecad.sim import qualification

    report = qualification._qualify({}, REVISION, lambda _: (["missing specification"], None, None))
    assert report["open"] == [{"message": f"{qualification.PREREQUISITE_NOT_RUN}: missing specification",
                               "cause": "missing specification", "names": []}]
    assert report["skipped"] == [{"cause": "missing specification", "cases": []}]


def test_first_article_keeps_specific_simulation_blockers(ready, monkeypatch):
    from tracecad import manufacturing
    from tracecad.sim import qualification

    directory, design = ready
    design["simulation_spec"] = {}
    report = {"passed": False, "blockers": ["Run 1: does not compile."], "runs": []}
    monkeypatch.setattr(qualification, "exploratory_models", lambda _: [])
    monkeypatch.setattr(qualification, "qualify_first_article", lambda *_: report)
    monkeypatch.setattr(manufacturing, "_approval_reasons", lambda *_: ["missing approval"])
    monkeypatch.setattr(fabrication, "prepare", lambda *_args, **_kwargs: ["simulation: not passed"])
    gate = manufacturing.qualify(directory, design, REVISION, [], first_article={})
    assert any(item["message"] == "simulation: Run 1: does not compile." for item in gate["blockers"])


def test_gate_groups_skipped_and_distinguishes_native_checks(ready, monkeypatch):
    from tracecad import qualification
    from tracecad.manufacturing import qualify

    directory, design = ready
    design["evidence"] = [item for item in design["evidence"] if item.get("id") != "pin-review"]
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    report.update(passed=False, blockers=["operator approval is missing"], runs=[],
                  qualification_state="not_run",
                  skipped=[{"cause": "operator approval is missing", "cases": ["power/hot"]}])
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    (directory / "erc.json").write_text(json.dumps({"sheets": [{"violations": []}]}))
    native = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    for name in ("drc.json", "parity.json"):
        (directory / name).write_text(json.dumps(native))
    findings = [{"severity": "warning", "code": "generic_symbols", "message": "one"},
                {"severity": "warning", "code": "generic_symbols", "message": "two"},
                {"severity": "warning", "code": "release_coverage", "message": "Coverage changed."},
                {"severity": "error", "code": "drc_clearance", "message": "Clearance error."}]
    gate = qualify(directory, design, REVISION, findings)
    assert gate["native_checks"] == {"state": "clean", "erc": 0, "drc": 0, "parity": 0}
    steps = {step["id"]: step for step in gate["steps"]}
    assert steps["simulation"]["status"] == "skipped"
    assert steps["simulation"]["skipped"] == report["skipped"]
    assert gate["status"] == "blocked"
    assert any(item["code"] == "release_coverage" for item in gate["advisories"])
    assert any(item["code"] == "release_coverage" for item in gate["advisory_actions"])
    assert next(item for item in gate["blockers"] if item["code"] == "drc_clearance")["source_kind"] == "kicad"
    assert next(item for item in gate["actions"] if item["code"] == "drc_clearance")["source_kind"] == "kicad"
    assert steps["submission_package"]["status"] == "skipped"
    assert any(action["count"] == 2 for action in gate["advisory_actions"])
    messages = [blocker["message"] for blocker in gate["blockers"] if blocker["step"] == "simulation"]
    assert messages.count("simulation: operator approval is missing") == 1
    native["violations"].append({"type": "clearance"})
    (directory / "drc.json").write_text(json.dumps(native))
    (directory / "parity.json").write_text(json.dumps(native))
    assert qualify(directory, design, REVISION, [])["native_checks"]["state"] == "findings"
    (directory / "parity.json").unlink()
    assert qualify(directory, design, REVISION, [])["native_checks"] == {
        "state": "unknown", "erc": None, "drc": None, "parity": None}


def test_failed_run_is_reported_as_a_failure(ready, monkeypatch):
    from tracecad import qualification
    from tracecad.manufacturing import qualify

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    report.update(passed=False, blockers=["assertion failed"], qualification_state="ran",
                  runs=[{"passed": False, "settings": {"bench": "power", "corner": "hot"}}])
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    gate = qualify(directory, design, REVISION, [])
    step = next(step for step in gate["steps"] if step["id"] == "simulation")
    assert step["status"] == "fail"
    assert step["failed_cases"] == {"failed": 1, "total": 1, "cases": ["power/hot"]}


def test_checklist_reports_firmware_that_passed_in_emulation(ready):
    directory, design = ready
    assert prepare_qualified(directory, design, REVISION, []) == []
    checklist = (directory / fabrication.CHECKLIST).read_text()
    assert "## Firmware qualification\n\n- Passed in emulation. This is not a measurement on hardware.\n" in checklist


@pytest.mark.parametrize("first_article", [False, True])
def test_post_publication_native_report_disagreement_blocks_download(ready, tmp_path, monkeypatch, first_article):
    from contextlib import nullcontext

    from tracecad import manufacturing, qualification
    from tracecad.firmware.service import Lab, ledger_for
    from tracecad.jobs import Jobs, _firmware_binding

    directory, design = ready
    report = json.loads((directory / fabrication.SIMULATION).read_text())
    monkeypatch.setattr(qualification, "simulate", lambda *_: report)
    monkeypatch.setattr(manufacturing, "_approval_reasons", lambda *_: [])

    erc = {"sheets": [{"violations": []}]}
    native = {"violations": [], "unconnected_items": [], "schematic_parity": []}
    (directory / "erc.json").write_text(json.dumps(erc))
    (directory / "drc.json").write_text(json.dumps(native))
    (directory / "parity.json").write_text(json.dumps(native))

    class FakeStore:
        def __init__(self, root):
            self.root = root

        def job_dir(self, name, job_id):
            return self.root / "projects" / name / "jobs" / job_id

        def inspect(self, name, rev=None):
            return {"name": name, "revision": REVISION, "design": design}

        def source(self, name, rev):
            path = self.root / "projects" / name / "source" / rev
            path.mkdir(parents=True, exist_ok=True)
            return path

        def evidence_dir(self, name):
            return self.root / "evidence" / name

        def release_read(self, name, rev):
            return nullcontext(design)

    store = FakeStore(tmp_path / "store")
    name = design["name"]
    jobs = Jobs(store)
    monkeypatch.setattr(jobs, "_revision", lambda *args: store.source(name, REVISION))
    queued = jobs.submit(name, REVISION, "manufacturing")
    files_dir = jobs._directory(name, queued["id"]) / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    for item in directory.iterdir():
        if item.is_file():
            (files_dir / item.name).write_bytes(item.read_bytes())
    firmware_eval = Lab(store, "local").qualification(name, REVISION)
    snapshot = ledger_for(store, name).snapshot(REVISION)
    binding = _firmware_binding(design, REVISION, snapshot)
    assert binding["evaluation"] == firmware_eval
    approval = {"fingerprint": "a" * 64, "approved_by": "owner", "approved_at": "2026-01-01T00:00:00Z", "deferred": []}
    from tracecad import release_decisions

    decisions = release_decisions.view(files_dir.parent.parent, design, REVISION, binding, job_id=queued["id"])
    gate = manufacturing.qualify(files_dir, design, REVISION, [], firmware=binding,
                                 first_article=approval if first_article else None,
                                 decisions=None if first_article else decisions)
    assert gate["status"] == "eligible", gate["blockers"]
    gate["job_id"] = queued["id"]
    filename = manufacturing.FIRST_ARTICLE_SUBMISSION if first_article else manufacturing.SUBMISSION
    job_path = jobs._directory(name, queued["id"]) / "job.json"
    record = json.loads(job_path.read_text())
    record.update(status="ready", files=[filename, "erc.json", "drc.json", "parity.json", "simulation.json"],
                  gate=gate, **({"release": "first_article"} if first_article else {}))
    job_path.write_text(json.dumps(record))
    if first_article:
        monkeypatch.setattr(jobs, "_verify_approval", lambda *args: None)

    assert jobs.get(name, queued["id"])["gate"]["status"] == "eligible"
    with jobs.open_submission(name, queued["id"], filename) as handle:
        assert handle.read()

    (files_dir / "parity.json").write_text(json.dumps({**native, "schematic_parity": [{}]}))
    withdrawn = jobs.get(name, queued["id"])
    assert withdrawn["gate"]["status"] == "blocked"
    assert withdrawn["gate"]["submission_files"] == []
    with pytest.raises(FileNotFoundError):
        jobs.open_submission(name, queued["id"], filename)


def test_save_target_saves_and_rejects_unchanged_targets(tmp_path):
    store = Store(tmp_path)
    jobs = Jobs(store)
    design = make_design()
    for part in design["components"]:
        part.setdefault("pins", {"1": "SIGNAL"})
    revision = store.save(design, None)["revision"]
    with pytest.raises(ValueError, match="Manufacturing target is unchanged"):
        fabrication.save_target(store, jobs, "garage-test", revision, "generic", "assembly")
    saved = fabrication.save_target(store, jobs, "garage-test", revision, "jlcpcb", "assembly")
    assert fabrication.target_of(saved["design"])["profile"] == "jlcpcb"
    with pytest.raises(ValueError, match="Manufacturing target is unchanged"):
        fabrication.save_target(store, jobs, "garage-test", saved["revision"], "jlcpcb", "assembly")


def test_pcbway_choices_merge_and_clear(tmp_path):
    from tracecad.engine import PcbwayChoices

    store = Store(tmp_path)
    jobs = Jobs(store)
    design = make_design()
    for part in design["components"]:
        part.setdefault("pins", {"1": "SIGNAL"})
    revision = store.save(design, None)["revision"]
    saved = fabrication.save_target(store, jobs, "garage-test", revision, "pcbway", "assembly",
                                    pcbway=PcbwayChoices(process="standard", solder_mask_color="black"))
    assert saved["design"]["fabrication"]["pcbway"] == {"process": "standard", "solder_mask_color": "black"}
    with pytest.raises(ValueError, match="unchanged"):
        fabrication.save_target(store, jobs, "garage-test", saved["revision"], "pcbway", "assembly")
    with pytest.raises(ValueError, match="unchanged"):
        fabrication.save_target(store, jobs, "garage-test", saved["revision"], "pcbway", "assembly", pcbway=None)
    saved = fabrication.save_target(store, jobs, "garage-test", saved["revision"], "pcbway", "assembly",
                                    pcbway=PcbwayChoices(solder_mask_color="green"))
    assert saved["design"]["fabrication"]["pcbway"] == {"process": "standard", "solder_mask_color": "green"}
    saved = fabrication.save_target(store, jobs, "garage-test", saved["revision"], "pcbway", "assembly",
                                    pcbway=PcbwayChoices(process=None, solder_mask_color=None))
    assert "pcbway" not in saved["design"]["fabrication"]
    assert saved["design"]["fabrication"] == {"profile": "pcbway", "scope": "assembly"}


def test_invalid_target_is_named_before_a_stale_revision(tmp_path):
    from tracecad.engine import PcbwayChoices

    store = Store(tmp_path)
    design = make_design()
    for part in design["components"]:
        part.setdefault("pins", {"1": "SIGNAL"})
    store.save(design, None)
    stale = "0" * 32
    with pytest.raises(ValueError, match="at most 60"):
        fabrication.save_target(store, Jobs(store), "garage-test", stale, "generic", "assembly", "x" * 61)
    with pytest.raises(ValueError, match="only for the pcbway profile"):
        fabrication.save_target(store, Jobs(store), "garage-test", stale, "generic", "assembly",
                                pcbway=PcbwayChoices(process="standard"))
    with pytest.raises(RevisionConflict):
        fabrication.save_target(store, Jobs(store), "garage-test", stale, "pcbway", "assembly")


@pytest.mark.parametrize("first_article_release,record,status", [
    (False, None, "eligible"), (True, None, "blocked"), (True, "assembly-mask-u1", "blocked"),
    (True, "pad-spacing-u1", "eligible"),
])
def test_pad_spacing_is_advice_for_production_and_a_decision_for_a_first_article(
        tmp_path, monkeypatch, first_article_release, record, status):
    from tracecad import first_article, manufacturing

    directory, design = make_directory(tmp_path, fabrication={"profile": "pcbway", "scope": "assembly"})
    if record:
        design["evidence"].append({"id": record, "category": "decision", "status": "resolved",
                                   "text": "PCBWay keeps the bridge", "source": "PCBWay quote"})
    write_artifacts(directory, design)
    report = fabrication._read_json(directory / "simulation.json")
    monkeypatch.setattr("tracecad.qualification.simulate", lambda *args, **kwargs: report)
    approval = ({**first_article.proposal(design, REVISION, {}), "approved_by": "owner", "approved_at": "today"}
                if first_article_release else None)
    finding = {"severity": "warning", "code": "pcbway_pad_spacing", "ref": "U1", "evidence": "pad-spacing-u1",
               "message": "Pads too close"}
    gate = manufacturing.qualify(directory, design, REVISION, [finding], first_article=approval)
    assert gate["status"] == status
    assert [row["code"] for row in gate["advisories"]].count("pcbway_pad_spacing") == (status == "eligible")
    assert [row["code"] for row in gate["blockers"]] == (["pcbway_pad_spacing"] if status == "blocked" else [])


def test_pcbway_checklist_and_warning_gate():
    design = make_design(fabrication={"profile": "pcbway", "scope": "assembly"})
    assert fabrication.target_of(design) == {
        "profile": "pcbway", "scope": "assembly", "vendor": None, "is_default": False,
    }
    checklist = fabrication._checklist(design, REVISION, [])
    assert "- PCBWay process: Not decided" in checklist
    assert "- Outer copper: Not decided" in checklist
    assert "- Solder mask color: Not decided" in checklist
    design["fabrication"]["pcbway"] = {"process": "standard", "outer_copper_oz": 1, "solder_mask_color": "black"}
    checklist = fabrication._checklist(design, REVISION, [])
    assert "- PCBWay process: Standard PCB" in checklist
    assert "- Outer copper: 1 oz" in checklist
    assert "- Solder mask color: Black" in checklist
    finding = {"severity": "warning", "code": "pcbway_pad_spacing", "ref": "U1", "evidence": "pad-spacing-u1",
               "message": "Pads too close"}
    assert fabrication._finding_reasons([finding], set(), automatic=True) == []
    assert fabrication._finding_reasons([finding], set())
    assert fabrication._finding_reasons([finding], {"pad-spacing-u1"}) == []


@pytest.mark.parametrize(("profile", "scope", "width", "blocked"), [
    ("jlcpcb", "assembly", 9.0, True),
    ("jlcpcb", "assembly", 10.0, False),
    ("pcbway", "assembly", 9.0, True),
    ("jlcpcb", "bare_board", 5.0, False),
    ("jlcpcb", "bare_board", 4.9, True),
    ("oshpark", "bare_board", 6.0, True),
    ("oshpark", "bare_board", 6.35, False),
])
def test_profile_minimum_board_size(tmp_path, profile, scope, width, blocked):
    directory, design = make_directory(tmp_path, width=width, fabrication={"profile": profile, "scope": scope})
    reasons = fabrication._artifact_reasons(directory, design)
    assert any(reason.startswith("board: minimum dimension") for reason in reasons) is blocked


@pytest.mark.parametrize(("drill", "blocked"), [("0.2", True), ("0.254", False)])
def test_oshpark_drill_minimum_in_excellon_file(tmp_path, drill, blocked):
    directory, design = make_directory(tmp_path, fabrication={"profile": "oshpark", "scope": "bare_board"})
    (directory / "board.drl").write_text(f"M48\nMETRIC\nT1C{drill}\nM30\n")
    reasons = fabrication._artifact_reasons(directory, design)
    assert ("drill: board.drl has a tool below 0.254 mm" in reasons) is blocked


@pytest.mark.parametrize(("drill", "blocked"), [(0.2, True), (0.254, False)])
def test_oshpark_drill_minimum_in_placed_footprint_pads(tmp_path, drill, blocked):
    footprints = {"pad": {"pads": [{"number": "7", "drill": drill}]}}
    design = make_design(
        project_footprints=footprints, fabrication={"profile": "oshpark", "scope": "bare_board"})
    design["components"][0]["footprint"] = "Project:pad"
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    reasons = fabrication._artifact_reasons(directory, design)
    expected = "drill: Project:pad pad 7 below 0.254 mm"
    assert (expected in reasons) is blocked


def test_oshpark_ignores_unused_project_footprint_drills(tmp_path):
    footprints = {"pad": {"pads": [{"number": "7", "drill": 0.2}]}}
    directory, design = make_directory(
        tmp_path, project_footprints=footprints, fabrication={"profile": "oshpark", "scope": "bare_board"})
    reasons = fabrication._artifact_reasons(directory, design)
    assert not any(reason.startswith("drill: Project:") for reason in reasons)


ASSEMBLY_OPEN_RECORDS = [
    {"id": "assembly-process", "category": "decision", "text": "Assembly process not reviewed", "status": "open"},
    {"id": "placement-origin", "category": "decision", "text": "Placement origin not reviewed", "status": "open"},
]


def with_open_assembly_records(design):
    kept = [entry for entry in design["evidence"] if entry["id"] not in {"assembly-process", "placement-origin"}]
    design["evidence"] = [*kept, *copy.deepcopy(ASSEMBLY_OPEN_RECORDS)]
    return design


def test_bare_board_open_assembly_records_do_not_block_and_stay_stored(tmp_path):
    from html import unescape

    from tracecad.engine import review_findings

    design = with_open_assembly_records(make_design(fabrication={"profile": "generic", "scope": "bare_board"}))
    findings = review_findings(design)
    assert not any(finding.get("evidence") in {"assembly-process", "placement-origin"} for finding in findings)
    assert not ({item["id"] for item in fabrication.required_evidence(design)} & {"assembly-process", "placement-origin"})
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    reasons = prepare_qualified(directory, design, REVISION, findings)
    assert not [reason for reason in reasons if "not reviewed" in reason]
    checklist = unescape((directory / fabrication.CHECKLIST).read_text())
    advisory = checklist.split("## Advisory evidence and findings", 1)[1].split("## Release decisions", 1)[0]
    assert "assembly-process" not in advisory
    assert "placement-origin" not in advisory
    assert {entry["id"] for entry in design["evidence"] if entry["status"] == "open"} == {
        "assembly-process", "placement-origin",
    }


def test_assembly_scope_still_requires_open_assembly_records(tmp_path):
    from html import unescape

    from tracecad.engine import review_findings

    design = with_open_assembly_records(make_design(fabrication={"profile": "generic", "scope": "assembly"}))
    findings = review_findings(design)
    assert {finding.get("evidence") for finding in findings} >= {"assembly-process", "placement-origin"}
    assert {item["id"] for item in fabrication.required_evidence(design) if not item["satisfied"]} == {
        "assembly-process", "placement-origin",
    }
    evidence_reasons = fabrication._evidence_reasons(design, fabrication._resolved_evidence(design))
    assert "evidence: assembly-process must be resolved with a source" in evidence_reasons
    assert "evidence: placement-origin must be resolved with a source" in evidence_reasons
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    assert prepare_qualified(directory, design, REVISION, findings) == []
    checklist = unescape((directory / fabrication.CHECKLIST).read_text())
    advisory = checklist.split("## Advisory evidence and findings", 1)[1].split("## Release decisions", 1)[0]
    assert "assembly-process: Assembly process has no verified record in this design." in advisory
    assert "placement-origin: Placement origin has no verified record in this design." in advisory


def test_bare_board_checklist_omits_assembly_wording(tmp_path):
    directory, design = make_directory(tmp_path, fabrication={"profile": "generic", "scope": "bare_board"})
    assert prepare_qualified(directory, design, REVISION, []) == []
    checklist = (directory / fabrication.CHECKLIST).read_text()
    assert "Unverified fabrication evidence remains advisory." in checklist
    assert "fabrication and assembly" not in checklist.lower()
    assert "assembly review" not in checklist
    assert "## Board-only features excluded" not in checklist
    assert "CPL" not in checklist


def test_jlcpcb_submission_bom_uses_comment_column(tmp_path):
    directory, design = make_directory(tmp_path, fabrication={"profile": "jlcpcb", "scope": "assembly"})
    assert prepare_qualified(directory, design, REVISION, []) == []
    with zipfile.ZipFile(directory / fabrication.SUBMISSION) as archive:
        text = archive.read("bom.csv").decode()
    rows = list(csv.DictReader(text.splitlines()))
    assert text.splitlines()[0] == "Comment,Designator,Footprint,MPN"
    components = {component["ref"]: component for component in design["components"]}
    assert len(rows) == len(components)
    for row in rows:
        component = components[row["Designator"]]
        assert row == {
            "Comment": component["value"],
            "Designator": component["ref"],
            "Footprint": component["footprint"],
            "MPN": component["mpn"],
        }


def test_bare_board_archive_omits_assembly_files_and_allows_missing_mpn(tmp_path):
    design = make_design(fabrication={"profile": "generic", "scope": "bare_board"})
    design["components"][1]["mpn"] = ""
    directory = tmp_path / "artifacts"
    write_artifacts(directory, design)
    assert prepare_qualified(directory, design, REVISION, []) == []
    with zipfile.ZipFile(directory / fabrication.SUBMISSION) as archive:
        names = set(archive.namelist())
    assert not names & {"bom.csv", "positions.csv", "assembly.pdf", "board-F_Paste.gtp", "board-B_Paste.gbp"}
    assert "board-F_Mask.gts" in names


def test_vendor_is_escaped_in_checklist_and_kept_out_of_blockers(tmp_path):
    directory, design = make_directory(
        tmp_path, width=4.0, fabrication={"profile": "generic", "scope": "assembly", "vendor": "*Shop*"})
    reasons = prepare_qualified(directory, design, REVISION, [])
    checklist = (directory / fabrication.CHECKLIST).read_text()
    assert "- Profile: Generic" in checklist
    assert "- Vendor: &#42;Shop&#42;" in checklist
    assert reasons and all("Shop" not in reason for reason in reasons)
    assert not (directory / fabrication.SUBMISSION).exists()
