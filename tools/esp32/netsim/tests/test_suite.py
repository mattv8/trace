import os
import sys

import pytest
from netsim import suite


def test_tree_digest_is_stable_and_sorted():
    files = {"a": b"hello", "b": b"world"}
    expected = "e2372d5ab04119f1aeb61dd7586a4e48f37c54f826c7036f1218766bb0d6425d"
    assert suite.tree_digest(files) == expected
    assert suite.tree_digest(dict(reversed(list(files.items())))) == expected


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
