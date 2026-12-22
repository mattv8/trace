import pytest
from driver import script
from driver.updater import Fault
from netsim.context import Context


def test_scenario_ids_are_the_four_words():
    assert sorted(script.SCENARIOS) == ["broker-restart", "provisioning", "silent-time-server", "update-refusals"]


@pytest.mark.parametrize(("version", "successor"), [
    ("1.2.3", "1.2.4"), ("1.2.9999", "1.3.0"), ("1.9999.9999", "2.0.0"), ("0.0.0", "0.0.1"),
])
def test_next_version_carries_into_the_next_part(version, successor):
    assert script.next_version(version) == successor


def test_next_version_has_no_successor_at_the_top():
    with pytest.raises(script.NoNewerVersion):
        script.next_version("9999.9999.9999")


def test_production_refusals_are_the_three_the_image_shows():
    refusals = script.production_negatives("2.0.0")
    assert [case for case, _, _ in refusals] == ["wrong-token", "missing-headers", "foreign-signature"]
    assert refusals[0][1] == Fault.WRONG_TOKEN and refusals[2][1] is None


def test_the_synthetic_image_is_deterministic_and_sized():
    assert script.synthetic_image(100) == script.synthetic_image(100)
    assert len(script.synthetic_image(65536)) == 65536


def test_a_scenario_that_needs_a_value_the_launcher_did_not_supply_refuses(tmp_path):
    from types import SimpleNamespace

    context = Context.__new__(Context)
    context.scenario = SimpleNamespace(firmware_version=None, manifest_target=None)
    with pytest.raises(script.NeededField):
        script._need(context, "firmware_version")


def test_the_settled_predicate_needs_joined_running_and_healthy():
    running = {"connected": True, "ip_assigned": True, "mqtt": True, "version": "1.1.0",
               "ota_pending": False, "ota_healthy": True}
    assert script._settled(running, "1.1.0")
    assert not script._settled({**running, "ota_healthy": False}, "1.1.0")
    assert not script._settled({**running, "version": "1.0.0"}, "1.1.0")
    assert not script._settled({**running, "mqtt": False}, "1.1.0")
