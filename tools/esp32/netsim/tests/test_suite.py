import os
import sys
from pathlib import Path

import pytest
from netsim import suite

FIXTURE = Path(__file__).resolve().parent / "suite"
# The digest of the fixture suite: the sorted relative paths and contents, each part length-prefixed. The host reads the
# same bytes (tracecad/esp32/suite.py) and must compute the same value; the test below checks that when it can.
FIXTURE_DIGEST = "073e4dcb62fd17c45d4d56ce8fc672e5e6e09cda8f1f7844dc0ee8522c4de197"


def test_fixture_digest_is_pinned():
    assert suite.tree_digest(suite.read_tree(FIXTURE)) == FIXTURE_DIGEST


def test_fixture_digest_matches_host_reader(tmp_path):
    # The host package is compared when it can be imported; the simulator's own tests do not need it.
    try:
        from tracecad.esp32 import suite as host_suite
    except ImportError:
        return
    assert host_suite.load(FIXTURE, tmp_path).sha256 == FIXTURE_DIGEST


def test_tree_digest_is_length_prefixed():
    one = suite.tree_digest({"ab": b"c"})
    two = suite.tree_digest({"a": b"bc"})
    assert one != two


def test_read_tree_ignores_pycache_and_nothing_else(tmp_path):
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"x")
    (tmp_path / "driver").mkdir()
    (tmp_path / "driver" / "script.py").write_text("SCENARIOS = {}\n")
    assert sorted(suite.read_tree(tmp_path)) == ["driver/script.py"]


def test_read_tree_refuses_links(tmp_path):
    (tmp_path / "real").write_text("x")
    os.symlink(tmp_path / "real", tmp_path / "link")
    with pytest.raises(suite.SuiteError):
        suite.read_tree(tmp_path)


def test_read_tree_refuses_too_many_files(tmp_path):
    for index in range(suite.MAX_FILES + 1):
        (tmp_path / f"f{index}").write_text("x")
    with pytest.raises(suite.SuiteError):
        suite.read_tree(tmp_path)


def test_read_tree_refuses_more_than_one_mebibyte(tmp_path):
    (tmp_path / "big").write_bytes(b"x" * (suite.MAX_BYTES + 1))
    with pytest.raises(suite.SuiteError):
        suite.read_tree(tmp_path)


def test_driver_digest_covers_only_the_driver_package():
    files = {"driver/script.py": b"a", "acl.conf": b"b", "suite.json": b"c"}
    assert suite.driver_digest(files) == suite.tree_digest({"driver/script.py": b"a"})


def test_load_driver_writes_no_bytecode(tmp_path, monkeypatch):
    package = tmp_path / "driver"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "probe.py").write_text("VALUE = 7\n")
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in [name for name in sys.modules if name == "driver" or name.startswith("driver.")]:
        del sys.modules[name]  # another suite's package may be loaded; the fixture restores it after the test
    module = suite.load_driver(tmp_path, "probe")
    assert module.VALUE == 7
    assert sys.dont_write_bytecode is True
    assert not (package / "__pycache__").exists()
