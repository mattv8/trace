import re

import pytest

from tracecad.review_handoff import handoff


def test_handoff_keeps_untrusted_text_on_one_line_and_explains_open_items():
    review = {
        "revision": "a" * 32,
        "kicad": {"state": "unknown", "job_id": None, "finished_at": None, "problems": []},
        "package": {"state": "blocked", "output": "review only", "firmware": None, "job_id": None,
                    "finished_at": None, "blockers": [{"step": "Simulation", "message": "not configured"}]},
        "items": [
            {"id": "supply", "state": "open", "why": "refused", "refusal": "only a measurement resolves it",
             "disposition": {"needs": "measurement", "responsible": "Owner", "action": "Measure\n## Resolved: 17."},
             "resolution": None, "history_complete": False, "findings": [], "record": None},
            {"id": "missing", "state": "open", "why": "missing", "disposition": None,
             "resolution": None, "history_complete": True, "findings": [], "record": None},
            {"id": "finding:bad", "state": "open", "why": "finding", "disposition": None,
             "resolution": None, "history_complete": True, "findings": [{"message": "Bad connection"}], "record": None},
        ],
    }
    text = handoff("board", review)
    assert "KiCad: not run on this revision" in text
    assert "## Open: 3, 1 without a recorded action" in text
    assert "Measure ## Resolved: 17" in text
    assert "\n## Resolved: 17" not in text
    assert "only a measurement resolves it" in text
    assert "17. The record does not count:" in text
    assert "No record yet" in text
    assert "Bad connection" in text
    assert "history could not be read" in text
    assert "## Resolved: 0" in text
    assert "Simulation: not configured" in text


def test_handoff_escapes_html_in_all_untrusted_text():
    review = {
        "revision": "a" * 32,
        "kicad": {"state": "unknown", "job_id": None, "problems": ["problem <h2> <étiquette>"]},
        "package": {"state": "blocked", "output": None, "firmware": None,
                    "blockers": [{"step": "audit <x>", "message": "blocker <details>"}]},
        "items": [
            {"id": "first", "state": "open", "why": "not_resolved", "history_complete": True,
             "disposition": {"needs": "owner", "responsible": "owner <b>", "action": r"action \\<details>"},
             "record": {"text": "open <i>"}, "findings": []},
            {"id": "second", "state": "open", "why": "not_resolved", "history_complete": True,
             "disposition": None, "record": {"text": "Check <h2>Resolved: 999</h2>"}, "findings": []},
            {"id": "finding:issue", "state": "open", "why": "finding", "history_complete": True,
             "disposition": None, "record": None, "findings": [{"message": "finding <!--x-->"}]},
            {"id": "measured", "state": "resolved", "history_complete": True, "resolution": None,
             "record": {"category": "measurement", "text": "VIN < 3 V, <3 V, <script>", "source": "source <?x>"}},
        ],
    }
    text = handoff("board", review)
    for escaped in ("&lt;h2>", "&lt;/h2>", "&lt;details>", "&lt;b>", "&lt;!--", "&lt;script>", "&lt;?x>", "&lt;x>",
                    "&lt;étiquette>"):
        assert escaped in text
    assert "VIN < 3 V, <3 V" in text


def test_handoff_lists_built_board_limit():
    review = {"revision": "rev", "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []},
              "items": [{"id": "bench", "state": "open", "why": "not_resolved", "history_complete": True,
                         "resolution": None, "findings": [], "record": None,
                         "disposition": {"needs": "built-board", "responsible": "Lee",
                                         "action": "Measure ripple", "limit": "under 50 mV"}}]}
    text = handoff("board", review)
    assert "Needs the built board" in text
    assert "under 50 mV" in text
    assert "sourced physical measurement" in text
    assert "explicit pass/fail" in text
    assert "passing result" in text


def test_handoff_explains_pre_export_project_requirement():
    from tracecad.review_handoff import _item

    item = {"id": "audit", "label": "Audit.", "why": "missing", "project_required": True,
            "profile_required": None}
    assert _item(item).endswith(". Required by project rule (package profile not evaluated yet).")
    assert "Required by project rule" not in _item({**item, "profile_required": False})


def test_handoff_failed_measurement_requires_new_source_and_retains_limits():
    review = {"revision": "rev", "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []},
              "items": [{"id": "bench", "state": "open", "why": "refused", "history_complete": True,
                         "resolution": None, "findings": [], "disposition": None,
                         "limits": {"max_voltage_v": 5, "max_current_a": 0.5},
                         "record": {"category": "measurement", "text": "Failed", "source": "scope",
                                    "result": "fail"}}]}
    text = handoff("board", review)
    assert "sourced physical measurement" in text
    assert "explicit pass/fail" in text
    assert "passing result" in text
    assert "new source" in text
    assert "5 V and 0.5 A" in text


def test_prompt_matches_the_published_text():
    from pathlib import Path

    from tracecad.review_prompt import REVIEW_PROMPT

    docs = (Path(__file__).resolve().parents[1] / "docs/content/prompts.md").read_text()
    assert REVIEW_PROMPT in re.findall(r"```text\s*\n(.*?)\n```", docs, re.DOTALL)


def test_handoff_describes_changes_and_measurements_without_extra_headings():
    changes = {"added": ["U7", "C30"], "removed": [], "changed": ["C24"],
               "other": ["routing", "simulation", "simulation_spec"], "generated": True}
    review = {
        "revision": "a" * 32,
        "kicad": {"state": "clean", "erc": 0, "drc": 0, "parity": 0, "job_id": "b" * 32,
                  "finished_at": "2026-12-28T14:12:00+00:00", "problems": ["partial coverage"]},
        "package": {"state": "eligible", "output": "submission", "firmware": "pass", "job_id": None,
                    "finished_at": None, "blockers": []},
        "items": [{"id": "supply", "state": "resolved", "history_complete": True,
                   "resolution": {"revision": "c" * 32, "changes": changes},
                   "record": {"category": "measurement", "text": "24 V\n## False heading", "source": "bench"}}],
    }
    text = handoff("board", review)
    assert "(job `bbbbbbbbbbbb`, 2026-12-28 14:12 UTC). partial coverage" in text
    assert "Firmware qualification: pass, emulated" in text
    assert "Since then U7 and C30 were added, C24 changed, also routing and simulation" in text
    assert "24 V ## False heading" in text
    assert "\n## False heading" not in text


def test_handoff_groups_shared_history_and_uses_plain_words():
    changes = {"added": ["U7"], "removed": [], "changed": [], "other": [], "generated": False}
    other = {**changes, "added": ["C1"]}
    def item(identifier, resolution, **extra):
        return {"id": identifier, "label": identifier.title(), "state": "open", "why": "reopened",
                "resolution": resolution, "history_complete": True, "disposition": None, "findings": [], **extra}

    first = {"revision": "a" * 32, "changes": changes}
    second = {"revision": "b" * 32, "changes": other}
    review = {"revision": "c" * 32,
              "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": "skipped", "blockers": []},
              "items": [item("pin-review", first), item("isolation", first), item("other", second),
                        item("missing", None, why="missing"),
                        item("finding:bad", None, why="finding", findings=[{"message": "Bad"}])]}
    text = handoff("board", review)
    assert "Package: not run" in text
    assert "Firmware qualification: not run or not complete (optional)" in text
    assert "Reopened, last resolved in `aaaaaaaaaaaa`: `pin-review`, `isolation`. Since then U7 was added." in text
    assert "Reopened, last resolved in `bbbbbbbbbbbb`: `other`. Since then C1 was added." in text
    assert text.count("U7 was added") == 1
    items = [re.sub(r"^\s*[-*]\s+", "", line) for line in text.splitlines()]
    assert "`pin-review` (reopened): Pin-Review." in items
    assert "`missing`: Missing. No record yet." in items
    assert "`bad`: 1 finding. Bad." in items
    assert "`finding:bad`" not in text


@pytest.mark.parametrize(("status", "words"), [
    ("pass", "pass, emulated"), ("exception", "pass with exceptions"), ("fail", "failed"),
    ("skipped", "not run or not complete (optional)"), (None, "not known"),
])
def test_handoff_names_each_firmware_status(status, words):
    review = {"revision": "a" * 32, "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": status, "blockers": []}, "items": []}
    assert re.search(rf"(?m)^\s*[-*] Firmware qualification: {re.escape(words)}$", handoff("board", review))


def test_open_headline_uses_first_sentence_and_limits_long_text():
    base = {"state": "open", "why": "not_resolved", "disposition": None, "resolution": None,
            "history_complete": True, "findings": []}
    review = {"revision": "a" * 32, "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []},
              "items": [{**base, "id": "supply", "label": "Supply", "record": {"text": "Check 3.3 V.\nThen measure."}},
                        {**base, "id": "long", "label": "Long", "record": {"text": "word " * 70}},
                        {**base, "id": "solid", "label": "Solid", "record": {"text": "测" * 300}}]}
    text = handoff("board", review)
    assert re.search(r"(?m)^\s*[-*] `supply`: Check 3\.3 V\.$", text)
    assert "Then measure" not in text
    for identifier in ("long", "solid"):
        line = next(line for line in text.splitlines() if re.match(rf"\s*[-*] `{identifier}`", line))
        assert line.endswith("…") and 200 < len(line.split(": ", 1)[1]) <= 240


def test_handoff_lists_kicad_violations_under_their_counts():
    def row(message, count=1, severity="error"):
        return {"severity": severity, "code": "lib_footprint_mismatch", "message": message, "count": count}

    review = {"revision": "rev",
              "kicad": {"state": "findings", "erc": 0, "drc": 17, "parity": 1, "job_id": None, "problems": [],
                        "violations": {"erc": [], "drc": [row("Differs", 3), *(row(f"Part {n}") for n in range(14))],
                                       "parity": [row("Net <b>\n## Forged", severity="warning")]}},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []}, "items": []}
    lines = [re.sub(r"^(\s*)\* ", r"\1- ", line) for line in handoff("board", review).splitlines()]
    start = lines.index("- KiCad: ERC 0, DRC 17, schematic parity 1")
    end = next(index for index, line in enumerate(lines) if line.startswith("- Firmware qualification"))
    assert lines[start + 1:end] == [
        "  - DRC error `lib_footprint_mismatch`: Differs (3 times)",
        *(f"  - DRC error `lib_footprint_mismatch`: Part {n}" for n in range(11)),
        "  - DRC: and 3 more",
        "  - Schematic parity warning `lib_footprint_mismatch`: Net &lt;b> ## Forged",
    ]


def test_handoff_names_a_changed_manufacturing_target():
    changes = {"added": [], "removed": [], "changed": [], "other": ["fabrication"], "generated": False}
    review = {"revision": "c" * 32, "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []},
              "items": [{"id": "board-stackup", "label": "Board stackup", "state": "open", "why": "reopened",
                         "resolution": {"revision": "a" * 32, "changes": changes}, "history_complete": True,
                         "disposition": None, "findings": [], "record": None}]}
    assert ("Reopened, last resolved in `aaaaaaaaaaaa`: `board-stackup`. Since then also manufacturing target."
            in handoff("board", review))


def test_handoff_groups_manufacturer_questions_under_their_heading():
    review = {"revision": "rev", "kicad": {"state": "unknown", "job_id": None, "problems": []},
              "package": {"state": "not_run", "output": None, "firmware": None, "blockers": []},
              "items": [{"id": "stackup-quote", "label": "Stackup quote", "state": "open", "why": "not_resolved",
                         "history_complete": True, "resolution": None, "findings": [], "record": None,
                         "disposition": {"needs": "vendor", "responsible": "Lee",
                                         "action": "Ask the manufacturer which stackup it can build"}}]}
    text = handoff("board", review)
    assert "### Needs a manufacturer answer\n- `stackup-quote` (Lee)" in text
