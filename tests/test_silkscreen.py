import json
import re

import pytest
import sexpdata
from pydantic import ValidationError
from pypdf import PdfReader

from tracecad.cli import example
from tracecad.engine import Design, SilkscreenText, generate
from tracecad.worker import run_job


def label(**changes):
    return {"id": "supply", "text": "3.3 V", "x": 10, "y": 12, **changes}


def generated(design, dest):
    """Write a design's files and return its findings."""
    dest.mkdir()
    return generate(design, dest)


def nodes(directory, *kinds):
    root = sexpdata.loads((directory / "board.kicad_pcb").read_text())
    return [node for node in root if isinstance(node, list) and str(node[0]) in kinds]


@pytest.mark.parametrize(("height", "line_width"), [(0.8, 0.15), (1, 0.15), (2, 0.3), (20, 3)])
def test_line_width_follows_the_height(height, line_width):
    assert SilkscreenText.model_validate(label(height=height)).line_width == line_width


@pytest.mark.parametrize("changes", [
    {"height": 0.79}, {"height": 20.1}, {"line_width": 0.14}, {"height": 1, "line_width": 0.26},
    {"rotation": 45}, {"side": "left"}, {"x": -1}, {"id": "Upper"}, {"text": "  "}, {"text": "x" * 65},
])
def test_a_label_outside_the_limits_is_refused(changes):
    with pytest.raises(ValidationError):
        SilkscreenText.model_validate(label(**changes))


@pytest.mark.parametrize("text", ["${REFERENCE}", "~{RESET}", "two\nlines", "a\tb", "\u2600", "a\u00adb", "a\u2028b", "漢", "℃", "№ 5", "x\u0301"])
def test_text_that_kicad_would_not_print_as_written_is_refused_in_plain_words(text):
    with pytest.raises(ValidationError, match="without braces") as refusal:
        SilkscreenText.model_validate(label(text=text))
    assert "pattern" not in str(refusal.value)


@pytest.mark.parametrize("text", ["+5 V", "10 kΩ ±1 %", "µA → °C", "Größe 5 × 7", "Питание", "a|b~c\\n\"d\""])
def test_printable_text_is_kept_as_written(text):
    assert SilkscreenText.model_validate(label(text=f" {text} ")).text == text


@pytest.mark.parametrize(("pasted", "stored"), [
    ("10 k\u2126", "10 k\u03a9"), ("5 \u212b", "5 \u00c5"), ("Gro\u0308\u00dfe", "Gr\u00f6\u00dfe"), ("e\u0301" * 64, "\u00e9" * 64),
])
def test_pasted_text_is_stored_in_composed_characters(pasted, stored):
    assert SilkscreenText.model_validate(label(text=pasted)).text == stored


def test_a_design_refuses_duplicate_and_too_many_labels():
    with pytest.raises(ValidationError, match="duplicate silkscreen ID"):
        Design.model_validate({**example("led-circuit"), "silkscreen": [label(), label(text="GND")]})
    with pytest.raises(ValidationError):
        Design.model_validate({**example("led-circuit"), "silkscreen": [label(id=f"l{i}") for i in range(65)]})


def test_no_labels_leave_every_file_as_it_was(tmp_path):
    design = example("led-circuit")
    for name, content in (("absent", design), ("empty", {**design, "silkscreen": []})):
        generated(content, tmp_path / name)
    for path in (tmp_path / "absent").iterdir():
        assert path.read_bytes() == (tmp_path / "empty" / path.name).read_bytes()
    assert "silkscreen" not in json.loads((tmp_path / "empty/design.json").read_text())
    assert "min_text" not in (tmp_path / "empty/board.kicad_pro").read_text()


def test_labels_add_only_the_text_limits_to_the_project_file(tmp_path):
    def project(name, design):
        generated(design, tmp_path / name)
        return json.loads((tmp_path / name / "board.kicad_pro").read_text())

    plain = project("plain", example("led-circuit"))
    labelled = project("labelled", {**example("led-circuit"), "silkscreen": [label()]})
    rules = labelled["board"]["design_settings"]["rules"]
    assert (rules.pop("min_text_height"), rules.pop("min_text_thickness")) == (0.8, 0.15)
    assert labelled == plain


def test_board_text_reads_as_stated_on_both_sides(tmp_path):
    turns = (0, 90, 180, 270)
    labels = [label(id=f"{side}-{turn}", side=side, rotation=turn, height=2)
              for side in ("top", "bottom") for turn in turns]
    design = {**example("led-circuit"), "silkscreen": labels}
    generated(design, tmp_path / "first")
    generated(design, tmp_path / "second")
    assert (tmp_path / "first/board.kicad_pcb").read_bytes() == (tmp_path / "second/board.kicad_pcb").read_bytes()

    texts = nodes(tmp_path / "first", "gr_text")
    parts = [{str(part[0]): part[1:] for part in text[2:]} for text in texts]
    assert {text[1] for text in texts} == {"3.3 V"}
    assert [part["at"] for part in parts] == [[10, 12, angle] for angle in (0, 270, 180, 90, 0, 90, 180, 270)]
    assert [part["layer"] for part in parts] == [["F.SilkS"]] * 4 + [["B.SilkS"]] * 4
    effects = [{str(item[0]): item[1:] for item in part["effects"]} for part in parts]
    assert [any(str(item) == "mirror" for item in effect.get("justify", [])) for effect in effects] == [False] * 4 + [True] * 4
    fonts = [{str(item[0]): item[1:] for item in effect["font"]} for effect in effects]
    assert all(font["size"] == [2, 2] and font["thickness"] == [0.3] for font in fonts)
    assert len({part["uuid"][0] for part in parts}) == len(labels)


def test_a_label_off_the_board_is_reported_by_name(tmp_path):
    design = {**example("led-circuit"), "silkscreen": [label(), label(id="right", x=21), label(id="below", y=15.5)]}
    findings = [f for f in generated(design, tmp_path / "source") if f["code"] == "silk_off_board"]
    assert [f["severity"] for f in findings] == ["warning", "warning"]
    assert "right" in findings[0]["message"] and "below" in findings[1]["message"]


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
@pytest.mark.parametrize("name", ["led-circuit", "garage-controller"])
def test_labels_leave_the_copper_alone(tmp_path, name):
    design = example(name)
    labels = [label(id=f"{side}-{x}", x=x, y=6, height=3, side=side) for side in ("top", "bottom") for x in (5, 9, 15)]
    plain = generated(design, tmp_path / "plain")
    labelled = generated({**design, "silkscreen": labels}, tmp_path / "labelled")
    copper = nodes(tmp_path / "plain", "segment", "via", "zone")
    assert any(str(node[0]) == "segment" for node in copper)
    assert nodes(tmp_path / "labelled", "segment", "via", "zone") == copper
    assert labelled == plain
    stored = [json.loads((tmp_path / part / "design.json").read_text()) for part in ("plain", "labelled")]
    assert stored[1].pop("silkscreen")
    assert stored[0] == stored[1]


def _drawn_near(gerber, x, y):
    """Whether a Gerber file draws within 1 mm of a place on the board."""
    points = re.findall(r"^X(-?\d+)Y(-?\d+)D01\*", gerber.read_text(), re.MULTILINE)
    return any(abs(int(px) / 1e6 - x) < 1 and abs(int(py) / 1e6 + y) < 1 for px, py in points)


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
def test_kicad_prints_and_checks_the_labels(tmp_path):
    source, output = tmp_path / "source", tmp_path / "out"
    findings = generated({**example("led-circuit"), "silkscreen": [
        label(id="clean", text="CLEAN", x=10, y=12),
        label(id="pad", text="PAD", x=9, y=6),
        label(id="edge", text="EDGE", x=19.5, y=10),
        label(id="below", text="BELOW", x=5, y=12, side="bottom"),
    ]}, source)
    result = run_job(source, output, "manufacturing", findings)

    front, back = output / "board-F_Silkscreen.gto", output / "board-B_Silkscreen.gbo"
    assert _drawn_near(front, 10, 12) and not _drawn_near(back, 10, 12)
    assert _drawn_near(back, 5, 12) and not _drawn_near(front, 5, 12)
    silk = {code: " ".join(f["message"] for f in result["findings"] if f["code"] == code)
            for code in ("silk_over_copper", "silk_edge_clearance")}
    assert "'PAD'" in silk["silk_over_copper"] and "'EDGE'" in silk["silk_edge_clearance"]
    assert not any(name in f["message"] for name in ("'CLEAN'", "'BELOW'") for f in result["findings"])


@pytest.mark.kicad("KICAD10_FOOTPRINT_DIR")
@pytest.mark.parametrize(("sides", "pages"), [((), 1), (("top",), 1), (("top", "bottom"), 2)])
def test_the_assembly_drawing_shows_the_labels_of_each_side(tmp_path, sides, pages):
    source, output = tmp_path / "source", tmp_path / "out"
    findings = generated({**example("led-circuit"),
                          "silkscreen": [label(id=side, text=f"ON-{side}", side=side) for side in sides]}, source)
    result = run_job(source, output, "manufacturing", findings)
    assert result["status"] != "failed"
    drawing = PdfReader(output / "assembly.pdf")
    assert len(drawing.pages) == pages
    for page, side in zip(drawing.pages, sides):
        assert f"ON-{side}" in page.extract_text()
        assert not any(f"ON-{other}" in page.extract_text() for other in sides if other != side)
    assert not (output / "assembly-bottom.pdf").exists()
    # Only the drawing's copy of the board moves the labels.
    assert "Fab" not in sexpdata.dumps(nodes(output, "gr_text"))
