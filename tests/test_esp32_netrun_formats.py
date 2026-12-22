"""The launcher's parsing of Docker's real `compose ps -a -q` and `inspect` output (tests/data/esp32_netrun/README.md).

The data files were captured from the Docker client and engine named in the README; the launcher's own stand-in
(test_esp32_netrun.py) produces the same shapes, and these tests hold the parsing to the real ones.
"""

import re
from pathlib import Path

import pytest

from tracecad.esp32 import netrun

DATA = Path(__file__).resolve().parent / "data" / "esp32_netrun"


def real(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("service", ["running", "zero", "nonzero"])
def test_the_real_listing_of_a_service_is_its_one_identifier(service):
    listing = real(f"ps-{service}.txt")
    identifier = netrun.container_identifier(listing)
    assert identifier is not None and re.fullmatch(r"[0-9a-f]{64}", identifier)
    assert listing == identifier + "\n"


def test_the_real_listing_of_a_service_without_a_container_is_no_identifier():
    assert real("ps-absent.txt") == ""
    assert netrun.container_identifier(real("ps-absent.txt")) is None


def test_a_listing_that_failed_is_no_identifier():
    assert netrun.container_identifier(None) is None


def test_two_identifiers_in_one_listing_are_no_identifier():
    listing = real("ps-running.txt") + real("ps-zero.txt")
    assert netrun.container_identifier(listing) is None


@pytest.mark.parametrize(("name", "expected"), [
    ("inspect-running.txt", ("running", 0)),
    ("inspect-zero.txt", ("exited", 0)),
    ("inspect-nonzero.txt", ("exited", 3)),
])
def test_the_real_inspect_output_is_the_status_and_exit_code(name, expected):
    assert netrun.parse_state(real(name)) == expected


def test_no_inspect_output_is_no_state():
    # A missing identifier makes `inspect` exit 1 with nothing on standard output (its error is on standard error).
    assert netrun.parse_state("") is None
    assert "no such object" in real("inspect-missing.stderr.txt")


def test_the_real_outputs_are_the_shapes_the_stand_in_writes():
    # The stand-in prints an identifier with a newline and `status code` with a newline; the real output has the same
    # shape, so the stand-in's answers are the real ones in form.
    assert re.fullmatch(r"[0-9a-f]{64}\n", real("ps-running.txt"))
    assert re.fullmatch(r"(running|exited) -?[0-9]+\n", real("inspect-nonzero.txt"))


def test_the_real_identity_line_is_the_image_id_and_the_command():
    image, command = netrun.parse_identity(real("inspect-identity.txt"))
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image)
    assert command == ["sleep", "600"]


@pytest.mark.parametrize("text", ["", "sha256:" + "a" * 64, "sha256:" + "a" * 64 + ' ["x"', "a1 []",
                                  "sha256:" + "A" * 64 + " []", "sha256:" + "a" * 64 + ' [1]'])
def test_a_malformed_identity_line_is_none(text):
    assert netrun.parse_identity(text) is None
