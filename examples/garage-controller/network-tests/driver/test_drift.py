"""The judge repeats some of the driver's values, because it cannot import the driver. These tests fail when the two
copies drift apart. The judge's constants are read from its source, so this file needs no host package."""

import ast
import json
from pathlib import Path

from driver import entities, observe, script, timing
from netsim import context

SUITE = Path(__file__).resolve().parents[2] / "network"
DATA = Path(__file__).resolve().parents[1] / "data"


def judge_constants() -> dict:
    tree = ast.parse((SUITE / "judge.py").read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "frozenset":
                value = value.args[0]
            values[node.targets[0].id] = ast.literal_eval(value)
    return values


def judge_step_names() -> set[str]:
    """The step names the judge reads: the arguments of its step() calls, its refusal table, the tuple it loops over,
    and the names it compares with."""
    tree = ast.parse((SUITE / "judge.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "step" and len(node.args) == 2 \
                and isinstance(node.args[1], ast.Constant):
            names.add(node.args[1].value)
        if (isinstance(node, ast.GeneratorExp) and isinstance(node.elt, ast.Call)
                and getattr(node.elt.func, "id", "") == "step" and isinstance(node.generators[0].iter, ast.Tuple)):
            names.update(item.value for item in node.generators[0].iter.elts)
        if (isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "name"):
            names.update(item.value for item in node.comparators)
    for first, last, _, _ in judge_constants()["REFUSALS"].values():
        names.update((first, last))
    return names


def data_step_names() -> set[str]:
    names = set()
    for path in DATA.glob("*-observations.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["kind"] == "step":
                names.add(row["name"])
    return names


def test_the_judge_discovery_topics_are_the_driver_entities():
    assert judge_constants()["DISCOVERY"] == set(entities.ENTITIES)


def test_the_judge_press_topic_is_the_driver_press_topic():
    assert judge_constants()["PRESS_TOPIC"] == entities.PRESS


def test_the_judge_outage_requirement_is_the_driver_broker_hold():
    assert judge_constants()["BROKER_HOLD_S"] == timing.value("broker_hold")


def test_the_judge_negative_requests_are_the_driver_negative_provisioning():
    driver_pairs = tuple((case, code) for case, _, code, _ in script.NEGATIVE_PROVISION)
    assert judge_constants()["NEGATIVE_REQUESTS"] == driver_pairs


def test_the_judge_refusals_are_the_driver_cases_and_body_classes():
    for case, (_, _, _, body) in judge_constants()["REFUSALS"].items():
        assert case in observe.HTTP_CASES
        assert body in observe.BODY_CLASSES.values()


def test_the_judge_reads_only_step_names_the_driver_writes():
    assert judge_step_names() <= data_step_names()


def test_the_judge_reset_marker_is_the_core_reset_banner():
    assert context.RESET_BANNER in ast_strings(SUITE / "judge.py")


def ast_strings(path: Path) -> set[str]:
    return {node.value for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)}
