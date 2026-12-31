"""Check that the independently loaded judge and the driver agree."""

import json
import sys
import types
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from driver import entities, observe, script, timing
from netsim import context

SUITE = Path(__file__).resolve().parents[2] / "network"
DATA = Path(__file__).resolve().parents[1] / "data"


def load_judge(monkeypatch):
    try:
        from tracecad.esp32.suite import Check  # noqa: F401
    except ImportError:
        stub = types.ModuleType("tracecad.esp32.suite")
        stub.Check = namedtuple("Check", "name status detail")
        for name in ("tracecad", "tracecad.esp32"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        monkeypatch.setitem(sys.modules, "tracecad.esp32.suite", stub)
    module = types.ModuleType("judge_under_test")
    path = SUITE / "judge.py"
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)  # noqa: S102
    return module


def data_step_names() -> set[str]:
    names = set()
    for path in DATA.glob("*-observations.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["kind"] == "step":
                names.add(row["name"])
    return names


def test_the_judge_discovery_topics_are_the_driver_entities(monkeypatch):
    assert load_judge(monkeypatch).DISCOVERY == set(entities.ENTITIES)


def test_the_judge_press_topic_is_the_driver_press_topic(monkeypatch):
    assert load_judge(monkeypatch).PRESS_TOPIC == entities.PRESS


def test_the_judge_outage_requirement_is_the_driver_broker_hold(monkeypatch):
    assert load_judge(monkeypatch).BROKER_HOLD_S == timing.value("broker_hold")


def test_the_judge_negative_requests_are_the_driver_negative_provisioning(monkeypatch):
    driver_pairs = tuple((case, code) for case, _, code, _ in script.NEGATIVE_PROVISION)
    assert load_judge(monkeypatch).NEGATIVE_REQUESTS == driver_pairs


def test_the_judge_refusals_are_the_driver_cases_and_body_classes(monkeypatch):
    for case, (_, _, _, body) in load_judge(monkeypatch).REFUSALS.items():
        assert case in observe.HTTP_CASES
        assert body in observe.BODY_CLASSES.values()


def test_the_judge_reads_only_step_names_the_driver_writes(monkeypatch):
    judge = load_judge(monkeypatch)
    names = set()
    original = judge.step

    def record_step(rows, name):
        names.add(name)
        return original(rows, name)

    monkeypatch.setattr(judge, "step", record_step)
    for path in DATA.glob("*-observations.jsonl"):
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        scenario = path.name.removesuffix("-observations.jsonl")
        run = SimpleNamespace(rows=rows, ntp_silent=True, actions=(), firmware_version="1.0")
        judge.judge(scenario, run)
    assert names
    assert names <= data_step_names()


def test_the_judge_reset_marker_is_the_core_reset_banner(monkeypatch):
    judge = load_judge(monkeypatch)
    assert judge.reset({"kind": "uart", "class": "boot", "fields": {"marker": context.RESET_BANNER}})
    assert not judge.reset({"kind": "uart", "class": "boot", "fields": {"marker": "other"}})
