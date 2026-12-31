import json

import anyio
import pytest

import tracecad.firmware.tools  # noqa: F401
from tracecad import project_notes as notes
from tracecad.cli import example
from tracecad.mcp_server import create_server
from tracecad.store import Store


@pytest.fixture
def server(tmp_path, monkeypatch):
    for key in ("TRACE_DIGIKEY_CLIENT_ID", "TRACE_DIGIKEY_CLIENT_SECRET",
                "TRACE_DIGIKEY_ACCOUNT_ID", "TRACE_MOUSER_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    symbols = tmp_path / "symbols"
    symbols.mkdir()
    (symbols / "Test.kicad_sym").write_text(
        '(kicad_symbol_lib\n\t(symbol "TEST123"\n'
        ' (property "Description" "A test component")\n'
        ' (property "Datasheet" "https://example.test/datasheet"))\n)'
    )
    monkeypatch.setenv("KICAD10_SYMBOL_DIR", str(symbols))

    def generate(design, destination, earlier_no_connects=()):
        (destination / "design.json").write_text(json.dumps(design))
        for name in ("board.kicad_pro", "board.kicad_sch", "board.kicad_pcb"):
            (destination / name).write_text(name)
        return []

    monkeypatch.setattr("tracecad.engine.generate", generate)
    return create_server(Store(tmp_path))


def call(server, tool_name, **arguments):
    async def invoke():
        result = await server.call_tool(tool_name, arguments)
        if isinstance(result, tuple):
            structured = result[1]
            return structured.get("result", structured)
        if isinstance(result, dict):
            return result
        return json.loads(result[0].text)
    return anyio.run(invoke)


def test_review_tool_and_prompt(server, monkeypatch):
    from tracecad import review
    from tracecad.review_prompt import REVIEW_PROMPT

    monkeypatch.setattr(review, "read", lambda store, jobs, name, revision: {"revision": revision, "name": name})
    assert call(server, "project_review", name="board", revision="rev") == {"name": "board", "revision": "rev"}

    async def prompt():
        result = await server.get_prompt("review_engineering_warnings", {"project": "board"})
        assert result.messages[0].content.text == REVIEW_PROMPT.replace("[project]", "board")

    anyio.run(prompt)


def test_review_tool_reads_a_real_project(tmp_path):
    store = Store(tmp_path)
    created = store.save(example("led-circuit"), None)
    result = call(create_server(store), "project_review", name="led-circuit")
    assert result["revision"] == created["revision"]
    assert result["kicad"]["state"] == "unknown"


def test_pcb_fabrication_and_capabilities(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    server = create_server(store)
    profiles = call(server, "pcb_capabilities")["manufacturing_profiles"]
    assert set(profiles) == {"generic", "jlcpcb", "pcbway", "oshpark"}
    spacing = profiles["pcbway"]["pad_spacing"]
    assert spacing["source"].startswith("https://www.pcbway.com/")
    assert spacing["verified_on"] == "2026-12-31"
    assert spacing["limits"]
    assert spacing["outer_copper_oz"] == [1, 2, 3]
    assert all("pad_spacing" not in profiles[name] for name in ("generic", "jlcpcb", "oshpark"))
    saved = call(server, "pcb_fabrication", name="led-circuit", expected=revision,
                 profile="oshpark", scope="bare_board")
    assert saved["revision"] != revision
    assert saved["design"]["fabrication"] == {"profile": "oshpark", "scope": "bare_board"}


def test_pcbway_choices_mcp_round_trip(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    server = create_server(store)
    saved = call(server, "pcb_fabrication", name="led-circuit", expected=revision, profile="pcbway",
                 scope="assembly", pcbway={"process": "standard", "solder_mask_color": "black"})
    assert saved["design"]["fabrication"]["pcbway"]["solder_mask_color"] == "black"
    changed = call(server, "pcb_fabrication", name="led-circuit", expected=saved["revision"], profile="pcbway",
                   scope="assembly", pcbway={"solder_mask_color": None})
    assert changed["design"]["fabrication"]["pcbway"] == {"process": "standard"}
    switched = call(server, "pcb_fabrication", name="led-circuit", expected=changed["revision"], profile="generic",
                    scope="assembly")
    assert "pcbway" not in switched["design"]["fabrication"]


def test_silkscreen_replaces_and_removes_labels(tmp_path):
    store = Store(tmp_path)
    created = store.save(example("led-circuit"), None)
    server = create_server(store)
    label = {"id": "mark", "text": "+", "x": 5, "y": 5}
    saved = call(server, "pcb_silkscreen", name="led-circuit", expected=created["revision"], texts=[label])
    assert saved["design"]["silkscreen"][0]["text"] == "+"
    replaced = call(server, "pcb_silkscreen", name="led-circuit", expected=saved["revision"],
                    texts=[{**label, "text": "-"}])
    assert [row["text"] for row in replaced["design"]["silkscreen"]] == ["-"]
    removed = call(server, "pcb_silkscreen", name="led-circuit", expected=replaced["revision"], texts=[])
    assert not removed["design"].get("silkscreen")


def test_project_footprint_edits_keep_the_drawing_and_reopen_review(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    head = store.save(example("led-circuit"), None)
    board = head["name"]
    pattern = {"source": "Supplier drawing, page 2",
               "courtyard": {"x": -2, "y": -2, "width": 4, "height": 4},
               "outline": {"x": -1, "y": -1, "width": 2, "height": 2},
               "pads": [{"number": "1", "x": 0, "y": 0, "width": 1, "height": 1, "shape": "rect"}]}
    saved = call(server, "pcb_footprints", name=board, expected=head["revision"], definitions={"jack": pattern})
    reviewed = call(server, "project_evidence", name=board, expected=saved["revision"],
                    entry={"id": "footprint-jack", "category": "decision", "source": "page 2",
                           "text": "Compared with drawing", "status": "resolved"})
    pattern["pads"][0]["width"] = 1.2
    updated = call(server, "pcb_footprints", name=board, expected=reviewed["revision"], definitions={"jack": pattern})
    assert next(item for item in updated["design"]["evidence"] if item["id"] == "footprint-jack")["status"] == "open"
    restored = store.restore(board, saved["revision"], updated["revision"])
    assert restored["design"]["project_footprints"]["jack"]["pads"][0]["width"] == 1


def test_restore_reports_rules_lost_from_the_current_revision(tmp_path):
    from tracecad.engineering import evidence_rules

    server = create_server(Store(tmp_path))
    design = example("garage-controller")
    original_rules = [rule["id"] for rule in evidence_rules(design)]
    assert original_rules
    unrelated = {**example("led-circuit"), "name": design["name"]}
    unrelated.pop("rules", None)
    first = call(server, "project_create", design=unrelated)
    design.pop("rules", None)
    matching = Store(tmp_path).save(design, first["revision"])
    restored = call(server, "project_restore", name=design["name"], expected=matching["revision"],
                    revision=first["revision"])
    assert restored["dropped_rules"] == list(dict.fromkeys(original_rules))
    assert restored["design"] == first["design"]


@pytest.mark.parametrize("damaged", ["board.kicad_sch", "design.json"])
def test_restore_accepts_damaged_head_and_keeps_conflict_behavior(tmp_path, damaged):
    store = Store(tmp_path)
    server = create_server(store)
    first = store.save(example("led-circuit"), None)
    changed = {**first["design"], "notes": ["changed"]}
    head = store.save(changed, first["revision"])
    path = tmp_path / "projects" / "led-circuit" / "revisions" / head["revision"] / damaged
    path.write_text("damaged")
    with pytest.raises(Exception, match="conflict"):
        call(server, "project_restore", name="led-circuit", revision=first["revision"], expected=first["revision"])
    restored = call(server, "project_restore", name="led-circuit", revision=first["revision"], expected=head["revision"])
    assert restored["design"] == first["design"]
    assert restored["dropped_rules"] == (None if damaged == "design.json" else [])


def test_restore_reports_a_weaker_rule(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    design = example("led-circuit")
    rule = {"id": "contacts", "about": "Contacts", "categories": ["measurement"], "required": True,
            "max_voltage_v": 48, "max_current_a": 1}
    first = store.save({**design, "rules": {"evidence": [rule]}}, None)
    strict = {**first["design"], "rules": {"evidence": [{**rule, "max_voltage_v": 24}]}}
    head = store.save(strict, first["revision"])
    restored = call(server, "project_restore", name="led-circuit", revision=first["revision"], expected=head["revision"])
    assert restored["dropped_rules"] == ["contacts"]


def test_system_notes_tools_and_prompts(server):
    from tracecad.mcp_server import SERVER_INSTRUCTIONS
    from tracecad.system_notes_guide import ADD_PARTS_PROMPT, SETUP_PROMPT

    empty = call(server, "system_notes")
    assert "next_step" in empty and "guide" in empty and "versions" not in empty
    saved = call(server, "system_notes_save", version=0, text="Diodes: 1N4148")
    assert saved["version"] == 1
    assert set(saved) == {"version", "saved", "writer"}
    updated = call(server, "system_notes_save", version=1, edits=[{"find": "1N4148", "replace": "1N5819"}])
    assert updated["version"] == 2
    assert "next_step" not in call(server, "system_notes")
    for args in ({"version": 2}, {"version": 2, "text": "", "edits": []}, {"version": 0, "text": "stale"}):
        with pytest.raises(Exception, match="pass either edits or text|changed"):
            call(server, "system_notes_save", **args)

    async def prompts():
        listed = await server.list_prompts()
        assert {"system_notes_setup", "system_notes_add_parts"} <= {prompt.name for prompt in listed}
        setup = await server.get_prompt("system_notes_setup", {})
        add = await server.get_prompt("system_notes_add_parts", {})
        assert setup.messages[0].content.text == SETUP_PROMPT
        assert add.messages[0].content.text == ADD_PARTS_PROMPT

    anyio.run(prompts)
    assert "read system_notes" in SERVER_INSTRUCTIONS[:2048]
    assert len(SERVER_INSTRUCTIONS) <= 4096


def test_project_inspect_offers_system_notes_until_they_are_set(server, tmp_path):
    from tracecad.mcp_server import SERVER_INSTRUCTIONS
    from tracecad.system_notes_guide import OFFER

    call(server, "project_create", design=example("led-circuit"))
    assert call(server, "project_inspect", name="led-circuit")["system_notes"] == {"version": 0, "next_step": OFFER}
    call(server, "system_notes_save", version=0, text="Diodes: 1N4148")
    assert call(server, "project_inspect", name="led-circuit")["system_notes"] == {"version": 1}
    assert "Before design work" not in SERVER_INSTRUCTIONS
    assert "read system_notes" in SERVER_INSTRUCTIONS[:2048]

    (Store(tmp_path).system_notes_dir() / "notes.sqlite3").write_bytes(b"damaged")
    inspected = call(server, "project_inspect", name="led-circuit")
    assert inspected["revision"] and inspected["design"]["name"] == "led-circuit"
    assert "next_step" not in inspected["system_notes"]


def test_system_notes_edit_schema(server):
    tools = anyio.run(server.list_tools)
    schema = next(tool.inputSchema for tool in tools if tool.name == "system_notes_save")
    edit_schema = schema["properties"]["edits"]["anyOf"][0]["items"]
    assert edit_schema == {"type": "object", "properties": {"find": {"type": "string"},
                           "replace": {"type": "string"}}, "required": ["find", "replace"],
                           "additionalProperties": False}


def test_every_tool_says_what_it_does(server):
    tools = anyio.run(server.list_tools)
    assert [tool.name for tool in tools if not (tool.description or "").strip()] == []


def test_project_notes_tools_preserve_design_and_enforce_versions(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    created = call(server, "project_create", design=example("led-circuit"))
    before = store.inspect("led-circuit")
    note = call(server, "project_note", name="led-circuit", text="First hand-off")
    assert note["author"]["kind"] == "agent"
    assert call(server, "project_notes", name="led-circuit")["notes"] == [note]
    assert call(server, "project_inspect", name="led-circuit")["project_notes"]["count"] == 1
    after = store.inspect("led-circuit")
    assert after["revision"] == created["revision"] == before["revision"]
    assert after["history"] == before["history"]
    updated = call(server, "project_note", name="led-circuit", text="Updated", id=note["id"], version=1)
    assert updated["version"] == 2
    with pytest.raises(Exception, match="The note changed"):
        call(server, "project_note", name="led-circuit", text="Stale", id=note["id"], version=1)
    for args in ({"id": note["id"]}, {"version": 2}):
        with pytest.raises(Exception, match="pass both id and version"):
            call(server, "project_note", name="led-circuit", text="Bad", **args)
    person = notes.add(store, "led-circuit", "Person's message", agent=False)
    assert call(server, "project_notes", name="led-circuit", search="Person")["notes"] == [person]
    limited = call(server, "project_notes", name="led-circuit", limit=1)
    assert limited["total"] == 2 and len(limited["notes"]) == 1
    for tool, args in (("project_note", {"text": "No"}), ("project_note_remove", {})):
        with pytest.raises(Exception, match="Agents can't change notes that people wrote"):
            call(server, tool, name="led-circuit", id=person["id"], version=1, **args)
    assert call(server, "project_note_remove", name="led-circuit", id=note["id"], version=2) == {"removed": note["id"]}


def test_project_notes_guidance_and_schema(tmp_path):
    server = create_server(Store(tmp_path))
    assert "read project_notes" in server.instructions
    assert "leave a project_note" in server.instructions
    description = call(server, "design_schema")["properties"]["notes"]["description"]
    assert "Facts about the board itself" in description
    assert "project_note" in description


def test_agents_are_told_to_work_without_credentials(tmp_path):
    server = create_server(Store(tmp_path), hosted=True)
    assert "Never ask the user for one" in server.instructions
    assert "do not call Trace's HTTP API" in server.instructions
    descriptions = {tool.name: tool.description for tool in anyio.run(server.list_tools)}
    assert "HTTP" not in descriptions["firmware_register"]


def test_project_and_schematic_cas(server):
    design = {"name": "test", "components": [{"ref": "R1", "pins": {"1": "GND"}}]}
    created = call(server, "project_create", design=design)
    revision = created["revision"]
    assert call(server, "project_snapshot", name="test") == revision
    result = call(server, "project_git_snapshot", name="test", revision=revision)
    assert result["manifest"]["revision"] == revision
    assert "files" not in result
    changed = call(server, "schematic_apply", name="test", expected=revision,
                   upsert=[{"ref": "R1", "pins": {"2": "VCC"}}], remove=[])
    assert changed["design"]["components"] == [{"ref": "R1", "pins": {"2": "VCC"}}]
    assert "VCC" in call(server, "project_diff", name="test", before=revision, after=changed["revision"])
    with pytest.raises(Exception, match="conflict"):
        call(server, "pcb_route", name="test", expected=revision)
    restored = call(server, "project_restore", name="test", revision=revision, expected=changed["revision"])
    assert restored["design"] == design


def test_diagnostic_suite_tools_preserve_revision_sources(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("amplifier"), None)["revision"]
    server = create_server(store)
    head = store._project("amplifier") / "head.json"
    design = store.source("amplifier", revision) / "design.json"
    before = (head.read_bytes(), design.read_bytes())
    args = {"name": "amplifier", "revision": revision}
    assert call(server, "diagnostic_suite_read", **args)["digest"] is None
    saved = call(server, "diagnostic_suite_apply", **args,
                 spec={"testbenches": [{"id": "diagnostic", "analysis": "op"}]})
    assert call(server, "diagnostic_suite_history", **args)[0]["digest"] == saved["digest"]
    restored = call(server, "diagnostic_suite_restore", **args, target_digest=saved["digest"],
                    expected_digest=saved["digest"])
    copied = call(server, "diagnostic_suite_copy", **args, from_revision=revision,
                  expected_digest=restored["digest"])
    assert copied["digest"]
    assert (head.read_bytes(), design.read_bytes()) == before


def test_diagnostic_suite_missing_snapshot_does_not_expose_path(tmp_path):
    store = Store(tmp_path)
    revision = store.save(example("amplifier"), None)["revision"]
    with pytest.raises(Exception, match="diagnostic suite snapshot not found") as error:
        call(create_server(store), "diagnostic_suite_restore", name="amplifier", revision=revision,
             target_digest="f" * 64)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize("location", ["project", "snapshot"])
def test_diagnostic_suite_storage_error_does_not_expose_path(tmp_path, monkeypatch, caplog, location):
    from tracecad.sim import diagnostic_suite

    store = Store(tmp_path)
    revision = store.save(example("amplifier"), None)["revision"]

    def denied(*args, **kwargs):
        raise PermissionError(13, "Permission denied", str(tmp_path / "secret-path"))

    if location == "project":
        monkeypatch.setattr(store, "inspect", denied)
    else:
        monkeypatch.setattr(diagnostic_suite, "current", denied)
    with pytest.raises(Exception, match="diagnostic suite storage error") as error:
        call(create_server(store), "diagnostic_suite_read", name="amplifier", revision=revision)
    assert str(tmp_path) not in str(error.value)
    assert "Diagnostic suite error: PermissionError" in caplog.text
    assert str(tmp_path) not in caplog.text


@pytest.mark.parametrize(("tool", "inputs"), [
    ("diagnostic_suite_read", {}),
    ("diagnostic_suite_history", {}),
    ("diagnostic_suite_apply", {"spec": {}}),
    ("diagnostic_suite_copy", {"from_revision": "a" * 32}),
    ("diagnostic_suite_restore", {"target_digest": "f" * 64}),
])
def test_diagnostic_suite_missing_project_does_not_expose_path(tmp_path, tool, inputs):
    with pytest.raises(Exception, match="project or revision not found") as error:
        call(create_server(Store(tmp_path)), tool, name="missing", revision="a" * 32, **inputs)
    assert str(tmp_path) not in str(error.value)


@pytest.mark.parametrize(("tool", "inputs"), [
    ("diagnostic_suite_read", {}),
    ("diagnostic_suite_history", {}),
    ("diagnostic_suite_copy", {"from_revision": None}),
])
def test_diagnostic_suite_missing_current_blob_does_not_expose_path(tmp_path, tool, inputs):
    from tracecad.sim import diagnostic_suite

    store = Store(tmp_path)
    revision = store.save(example("amplifier"), None)["revision"]
    saved = diagnostic_suite.apply(store, "amplifier", revision,
                                   {"testbenches": [{"id": "diagnostic", "analysis": "op"}]})
    (store.diagnostic_suites_dir("amplifier") / "snapshots" / f'{saved["digest"]}.json').unlink()
    if tool == "diagnostic_suite_copy":
        inputs = {"from_revision": revision}
    with pytest.raises(Exception, match="diagnostic suite snapshot not found") as error:
        call(create_server(store), tool, name="amplifier", revision=revision, **inputs)
    assert str(tmp_path) not in str(error.value)


def test_job_status_keeps_routed_paths(tmp_path):
    from tracecad.jobs import Jobs

    store = Store(tmp_path)
    revision = store.save(example("led-circuit"), None)["revision"]
    job = Jobs(store).submit("led-circuit", revision, "checks")
    routed = {"revision": revision, "rules": [{"rule_id": "path", "status": "pass"}]}
    job["routed_paths"] = routed
    (store.job_dir("led-circuit", job["id"]) / "job.json").write_text(json.dumps(job))
    server = create_server(store)
    assert call(server, "job_status", name="led-circuit", id=job["id"])["routed_paths"] == routed
    assert call(server, "project_inspect", name="led-circuit")["jobs"][0]["routed_paths"] == routed


def test_project_evidence_saves_a_batch_and_rejects_invalid_batches(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    created = call(server, "project_create", design=example("led-circuit"))
    rows = [{"id": f"task-{number}", "category": "task", "text": "Review", "status": "open"}
            for number in range(3)]
    rows[0]["disposition"] = {"needs": "review", "responsible": "Alice", "action": "Check"}
    saved = call(server, "project_evidence", name="led-circuit", expected=created["revision"], entry=rows)
    assert [row["id"] for row in saved["design"]["evidence"]][-3:] == [row["id"] for row in rows]
    assert store.inspect("led-circuit")["design"]["evidence"][-3]["disposition"] == rows[0]["disposition"]
    assert saved["reopened"] == []
    assert len(saved["history"]) == len(created["history"]) + 1
    for entries, message in (([], "pass at least one entry"), ([rows[0], rows[0]], "duplicate evidence ID")):
        with pytest.raises(Exception, match=message):
            call(server, "project_evidence", name="led-circuit", expected=saved["revision"], entry=entries)
        assert store.inspect("led-circuit")["revision"] == saved["revision"]
    with pytest.raises(Exception, match="conflict"):
        call(server, "project_evidence", name="led-circuit", expected=created["revision"], entry=rows[0])
    assert "disposition" in call(server, "design_schema")["$defs"]["Evidence"]["properties"]


def test_inspection_and_record_refresh_superseded_package(tmp_path):
    store = Store(tmp_path)
    server = create_server(store)
    created = call(server, "project_create", design=example("led-circuit"))
    identifier = "a" * 32
    folder = store.job_dir("led-circuit", identifier)
    folder.mkdir(parents=True)
    job = {"id": identifier, "kind": "manufacturing", "revision": created["revision"],
           "created_at": "2020-01-01", "status": "ready", "files": ["manufacturing-submission.zip"],
           "gate": {"status": "eligible", "submission_files": ["manufacturing-submission.zip"]}}
    (folder / "job.json").write_text(json.dumps(job))
    saved = call(server, "project_record", name="led-circuit", expected=created["revision"], note="A fact")
    inspected = call(server, "project_inspect", name="led-circuit")
    for project in (saved, inspected):
        package = next(row for row in project["jobs"] if row["id"] == identifier)
        assert package["gate"]["status"] == "blocked"
        assert package["gate"]["submission_files"] == []
        assert "manufacturing-submission.zip" not in package["files"]


def test_project_evidence_reports_reviews_reopened_by_generated_changes(tmp_path, monkeypatch):
    from tracecad import engine

    store = Store(tmp_path)
    server = create_server(store)
    design = example("led-circuit")
    design["evidence"] = [{"id": "pin-review", "category": "decision", "text": "Checked",
                           "status": "resolved", "source": "report"}]
    created = call(server, "project_create", design=design)
    generate = engine.generate_schematic

    def changed_schematic(data, destination):
        generate(data, destination)
        with destination.open("a") as stream:
            stream.write("\n")

    monkeypatch.setattr(engine, "generate_schematic", changed_schematic)
    saved = call(server, "project_evidence", name="led-circuit", expected=created["revision"],
                 entry={"id": "other", "category": "task", "text": "Check", "status": "open"})
    assert saved["reopened"] == ["pin-review"]


def test_route_check_keeps_model_rules_on_its_candidate(tmp_path, monkeypatch):
    from tracecad import engine, engineering

    store = Store(tmp_path)
    server = create_server(store)
    created = call(server, "project_create", design=example("led-circuit"))
    candidates = []
    monkeypatch.setattr(engineering, "keep_model_rules", lambda design, previous: {**design, "rules": {"evidence": []}})
    monkeypatch.setattr(engine, "generate_route_candidate",
                        lambda design, routing, source: candidates.append(design) or [{"severity": "error"}])
    call(server, "pcb_route_check", name="led-circuit", expected=created["revision"],
         upsert=[], remove=[], routing={})
    assert candidates[0]["rules"] == {"evidence": []}


def test_project_rules_replaces_and_removes_the_rules_of_a_design(tmp_path):
    server = create_server(Store(tmp_path))
    created = call(server, "project_create", design=example("led-circuit"))

    def broken(saved):
        return [finding["ref"] for finding in saved["findings"] if finding["code"] == "wiring_rule"]

    ruled = call(server, "project_rules", name="led-circuit", expected=created["revision"],
                 rules={"values": {"R1": "47k"}, "pads": {"D1.1": "VCC"}})
    assert broken(ruled) == ["D1", "R1"]
    replaced = call(server, "project_rules", name="led-circuit", expected=ruled["revision"],
                    rules={"pads": {"D1.1": "VCC"}})
    assert replaced["design"]["rules"] == {"nets": {}, "pads": {"D1.1": "VCC"}, "values": {}, "evidence": []}
    assert broken(replaced) == ["D1"]
    removed = call(server, "project_rules", name="led-circuit", expected=replaced["revision"], rules=None)
    assert "rules" not in removed["design"]
    assert broken(removed) == []


def test_project_rules_refuses_invalid_rules_and_stale_revisions(tmp_path):
    server = create_server(Store(tmp_path))
    first = call(server, "project_create", design=example("led-circuit"))["revision"]
    for rules, message in (({}, "at least one"), ({"pads": {"R1": "GND"}}, "pattern"), ({"nots": {}}, "Extra inputs")):
        with pytest.raises(Exception, match=message):
            call(server, "project_rules", name="led-circuit", expected=first, rules=rules)
    assert call(server, "project_git_snapshot", name="led-circuit", revision=first)["manifest"]["revision"] == first
    assert call(server, "project_snapshot", name="led-circuit") == first
    call(server, "project_record", name="led-circuit", expected=first, note="A later change")
    with pytest.raises(Exception, match="conflict"):
        call(server, "project_rules", name="led-circuit", expected=first, rules={"values": {"R1": "47k"}})


def test_tools_jobs_and_catalog(server, monkeypatch):
    monkeypatch.delenv("TRACE_URL", raising=False)
    result = call(server, "project_create", design={"name": "demo", "components": []})
    job = call(server, "schematic_validate", name="demo", revision=result["revision"])
    assert job["kind"] == "checks"
    assert call(server, "job_status", name="demo", id=job["id"])["status"] == "queued"
    assert call(server, "component_inspect", mpn="TEST123")["name"] == "TEST123"
    assert call(server, "preview_open", name="demo") == "http://127.0.0.1:8300/#/projects/demo"


def test_failed_layout_job_guides_agent_without_modifying_evidence(server, monkeypatch):
    from tracecad.jobs import Jobs

    report = {"kind": "checks", "revision": "original", "status": "failed",
              "findings": [{"severity": "error", "code": "unconnected_items",
                            "message": "Missing connection between items"}]}
    monkeypatch.setattr(Jobs, "get", lambda *_: report)
    result = call(server, "job_status", name="demo", id="job")
    assert "pcb_validate" in result["next_step"]
    assert "job_status" in result["next_step"]
    assert "next_step" not in report
    assert result["findings"] == report["findings"]
    report.update(status="ready", findings=[])
    assert call(server, "job_status", name="demo", id="job") == report


def test_edit_trace_and_notes(server, monkeypatch):
    initial = call(server, "project_create", design={
        "name": "demo", "components": [
            {"ref": "R1", "pins": {"1": "GND", "2": "VCC"}},
            {"ref": "R2", "pins": {"1": "GND", "2": ""}},
        ],
    })
    revision = initial["revision"]
    assert call(server, "project_list")[0]["revision"] == revision
    assert call(server, "project_inspect", name="demo")["revision"] == revision
    assert call(server, "schematic_read", name="demo")["name"] == "demo"
    assert call(server, "pcb_read", name="demo")["name"] == "demo"
    assert call(server, "schematic_trace_net", name="demo", net="") == []
    assert call(server, "schematic_trace_net", name="demo", net="GND") == [
        {"ref": "R1", "pin": "1"}, {"ref": "R2", "pin": "1"},
    ]
    changed = call(server, "schematic_apply", name="demo", expected=revision, upsert=[], remove=["R2"])
    placed = call(server, "pcb_place", name="demo", expected=changed["revision"], ref="R1", x=1, y=2, rotation=90)
    assert placed["design"]["components"][0]["rotation"] == 90
    routed = call(server, "pcb_route", name="demo", expected=placed["revision"])
    assert routed["design"]["autoroute"] is True
    recorded = call(server, "project_record", name="demo", expected=routed["revision"], note="Selected R1")
    assert recorded["design"]["notes"] == ["Selected R1"]
    with pytest.raises(Exception, match="unknown reference"):
        call(server, "schematic_apply", name="demo", expected=recorded["revision"], upsert=[], remove=["R2"])
    with pytest.raises(Exception, match="unknown component"):
        call(server, "pcb_place", name="demo", expected=recorded["revision"], ref="R2", x=1, y=2, rotation=0)
    monkeypatch.setenv("TRACE_URL", "https://example.test/trace/")
    assert call(server, "preview_open", name="demo") == "https://example.test/trace/#/projects/demo"


def test_jobs_and_component_evidence(server):
    project = call(server, "project_create", design={"name": "demo", "components": []})
    revision = project["revision"]
    for tool, kind in (("pcb_validate", "checks"), ("preview_generate", "preview"), ("manufacturing_export", "manufacturing")):
        assert call(server, tool, name="demo", revision=revision)["kind"] == kind
    assert call(server, "component_search", query="TEST123")[0]["name"] == "TEST123"
    assert call(server, "component_verify", mpn="TEST123")["verified"] is False
    with pytest.raises(Exception, match="not found"):
        call(server, "component_inspect", mpn="not-a-part")
    assert isinstance(call(server, "simulation_run", name="demo"), dict)


def test_lookup_and_legacy_wrappers(server, monkeypatch):
    result = call(server, "component_lookup", part="TEST123", limit=1)
    assert result["status"] == "found"
    match = result["matches"][0]
    assert match["source"] == "kicad" and match["match"] == "exact"
    assert {"mpn", "manufacturer", "source", "description", "name", "datasheet", "source_url"} <= match.keys()
    assert match["citable"] == ["https://example.test/datasheet"]
    assert call(server, "component_inspect", mpn="TEST123") == match
    for limit in (0, 11):
        with pytest.raises(Exception, match="Limit"):
            call(server, "component_lookup", part="TEST123", limit=limit)
    with pytest.raises(Exception, match="component not found"):
        call(server, "component_verify", mpn="missing")
    monkeypatch.delenv("KICAD10_SYMBOL_DIR")
    with pytest.raises(Exception, match="lookup was incomplete"):
        call(server, "component_inspect", mpn="missing")


def test_layout_tools_say_what_they_do(server):
    from tracecad import multilayer, routed

    descriptions = {tool.name: " ".join((tool.description or "").split())
                    for tool in anyio.run(server.list_tools)}
    assert "pcb_route_export" in descriptions["pcb_route"]
    assert "pcb_route_check" in descriptions["pcb_route"]
    assert f"{multilayer.MAX_BOARD_MM:g} x {multilayer.MAX_BOARD_MM:g} mm" in descriptions["pcb_route"]
    assert f"{multilayer.MAX_PADS} pads" in descriptions["pcb_route"]
    assert "on a two-layer board a simple router still tries the nets with exactly two front pads" in descriptions["pcb_route"]
    assert "route_limit" in descriptions["pcb_route"]
    assert "pcb_capabilities" in descriptions["pcb_route_check"]
    assert f"up to {routed.MAX_REPORTED} problems" in descriptions["pcb_route_check"]
    assert "does not place by connection" in descriptions["pcb_arrange"]
    assert "a footprint's own keepouts" in descriptions["pcb_arrange"]
    assert "are not considered" in descriptions["pcb_arrange"]
    assert "footprint_geometry" in descriptions["project_create"]
    assert "pcb_capabilities" in descriptions["pcb_read"]


def test_agents_are_told_to_keep_one_scratch_project(tmp_path):
    server = create_server(Store(tmp_path))
    instructions = " ".join(server.instructions.split())
    assert "use one scratch project" in instructions
    assert "project_archive" in instructions
    assert "a project of their own" not in instructions


def test_agents_are_told_where_the_copper_rules_are(server, monkeypatch):
    from tracecad.jobs import Jobs
    from tracecad.mcp_server import SERVER_INSTRUCTIONS

    assert "pcb_capabilities" in SERVER_INSTRUCTIONS
    report = {"kind": "checks", "revision": "original", "status": "failed",
              "findings": [{"severity": "error", "code": "route_open", "message": "Net is open."}]}
    monkeypatch.setattr(Jobs, "get", lambda *_: report)
    assert "pcb_capabilities" in call(server, "job_status", name="demo", id="job")["next_step"]
