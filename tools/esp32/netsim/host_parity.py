"""Parity checks requiring both the host and simulator dependencies."""

from pathlib import Path

from netsim import observations as simulator_observations
from netsim import suite as simulator_suite

from tracecad.esp32 import observations as host_observations
from tracecad.esp32 import suite as host_suite

FIXTURE = Path(__file__).resolve().parent / "tests" / "suite"


def test_fixture_digest_matches_host_reader(tmp_path):
    simulator_digest = simulator_suite.tree_digest(simulator_suite.read_tree(FIXTURE))
    assert host_suite.load(FIXTURE, tmp_path).sha256 == simulator_digest


def test_observation_limits_match_host_reader():
    assert (simulator_observations.MAX_BYTES, simulator_observations.MAX_LINES, simulator_observations.MAX_LINE_BYTES) == (
        host_observations.MAX_BYTES, host_observations.MAX_LINES, host_observations.MAX_LINE_BYTES)
