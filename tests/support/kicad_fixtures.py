"""Small KiCad fixtures shared by integration tests."""


def write_single_pad_library(root, monkeypatch):
    library = root / "X.pretty"
    library.mkdir(parents=True)
    (library / "Y.kicad_mod").write_text(
        '(footprint "Y" (layer "F.Cu") '
        '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'
    )
    monkeypatch.setenv("KICAD10_FOOTPRINT_DIR", str(root))
