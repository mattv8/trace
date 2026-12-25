"""Run one recorded case again and compare it with its record."""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from reprlib import repr as shortened
from typing import Annotated, Any

from pydantic import PlainValidator, TypeAdapter, ValidationError

from ..matrix import Case, CaseResult, run_matrix
from . import planned
from .engine import OBSERVED, REFINED_BY, REFINED_STAGE, REFINEMENT, Execution, Problem
from .report import SCHEMA
from .space import Space
from .verdict import is_exact

_PROVENANCE = {"solver": "solver", "circuit": "compiled_sha256", "waveform": "waveform_sha256"}


def _number(value: object) -> float:
    if not is_exact(value):
        raise ValueError(f"{shortened(value)} is not a number that a float holds exactly")
    return float(value)


Numbers = dict[str, Annotated[Any, PlainValidator(_number)]]


@dataclass(frozen=True)
class RecordedCase:
    """A case with everything that its report says about it, except for the time that it took."""

    id: str
    stage: str
    inputs: Numbers
    derived: Numbers
    position: Numbers | None
    status: str
    metrics: Numbers
    findings: list[str]
    provenance: dict[str, str]


@dataclass(frozen=True)
class Recorded:
    """One case of a study report, with what identifies the study that it belongs to."""

    name: str
    study: dict
    identity: dict[str, str]
    bounds: list
    unbounded: list
    refinement: Any
    case: RecordedCase


@dataclass(frozen=True)
class Replay:
    """`same` tells for everything that makes a case what it is whether record and repetition share it.

    It does not vouch for what the report concludes from all its cases. If `choice` is `possible`, it vouches for the
    evaluation only: whether the study ran this case depends on the results of others.
    """

    recorded: Recorded
    result: CaseResult
    choice: planned.Choice
    same: Mapping[str, bool]

    @property
    def differences(self) -> tuple[str, ...]:
        return tuple(name for name, same in self.same.items() if not same)

    @property
    def identical(self) -> bool:
        return not self.differences

    def summary(self) -> str:
        case = self.recorded.case
        now, before = (item.get("solver", "an unknown solver") for item in (self.result.provenance, case.provenance))
        lines = [f"{case.id} replayed with {now}, recorded with {before}: {self.result.status}",
                 *(f"  {name} {'identical' if same else 'DIFFERENT'}" for name, same in self.same.items())]
        if self.choice == "possible":
            lines.append("  that the study chose this case was not checked, because it depends on the results of others")
        lines += [f"  {name} {value:.9g}, recorded {case.metrics.get(name, float('nan')):.9g}"
                  for name, value in self.result.metrics.items()]
        return "\n".join([*lines, *(f"  {finding}" for finding in self.result.findings)])


def recorded_case(report: str, case: str) -> Recorded:
    """Read one case from the JSON text of a study report. A damaged report is refused by the place of the damage."""
    data = json.loads(report)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"not a {SCHEMA} report")
    try:
        found = [item for item in data["cases"] if item.get("id") == case]
        if len(found) != 1:
            raise ValueError(f"the report has {f'{len(found)} cases' if found else 'no case'} {case}")
        return TypeAdapter(Recorded).validate_python({**data, "case": found[0]})
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("the report has no list of cases") from error
    except ValidationError as error:
        first = error.errors()[0]
        raise ValueError(f"the report is damaged at {'.'.join(map(str, first['loc']))}: {first['msg']}") from error


def replay(problem: Problem, recorded: Recorded, execution: Execution | None = None) -> Replay:
    """Evaluate the recorded inputs with the present design, models and solver."""
    case, execution, names = recorded.case, execution or Execution(), [parameter.id for parameter in problem.plan.parameters]
    if case.inputs.keys() - {REFINEMENT} != set(names) or (REFINEMENT in case.inputs and not problem.refinable):
        raise ValueError(f"the case sets other inputs than the study {problem.name}")
    # In the order and with the types of the study, which JSON does not keep.
    inputs = {name: case.inputs[name] for name in names}
    if REFINEMENT in case.inputs:
        inputs[REFINEMENT] = REFINED_BY if case.inputs[REFINEMENT] == REFINED_BY else case.inputs[REFINEMENT]
    [result] = run_matrix([Case(case.id, inputs)], problem.evaluate, workers=execution.workers, timeout_s=execution.timeout_s).results
    choice = _choice(problem, case)
    stated = {name: text for name, text in recorded.identity.items() if name not in OBSERVED}
    same = {name: bool(result.provenance.get(key)) and result.provenance[key] == case.provenance.get(key)
            for name, key in _PROVENANCE.items()}
    return Replay(recorded, result, choice, {
        "design": bool(problem.identity) and problem.identity == stated,
        "study": _same([recorded.name, recorded.study], [problem.name, problem.plan.model_dump(mode="json", exclude_none=True)]),
        "bounds": _same([recorded.bounds, recorded.unbounded], [[*map(asdict, problem.objectives)], [*problem.unbounded]]),
        "refinement": _same(recorded.refinement, REFINED_BY if problem.refinable else None),
        "inputs": choice != "impossible",
        **same, "solver": same["solver"] and case.provenance["solver"] == recorded.identity.get("solver"),
        "outcome": (case.status, case.metrics, case.findings, _other(case.provenance))
                   == (result.status, result.metrics, [*result.findings], _other(result.provenance))})


def _other(provenance: Mapping[str, str]) -> dict[str, str]:
    """What an evaluator recorded besides, such as the number of samples. The machine may be another one."""
    return {key: text for key, text in provenance.items() if key not in (*_PROVENANCE.values(), "environment")}


def _same(first: object, second: object) -> bool:
    """Whether two values of JSON are equal. Python alone would take false for 0."""
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(_same(first[key], second[key]) for key in first)
    if isinstance(first, list) and isinstance(second, list):
        return len(first) == len(second) and all(map(_same, first, second))
    return isinstance(first, bool) == isinstance(second, bool) and first == second


def _choice(problem: Problem, case: RecordedCase) -> planned.Choice:
    """Whether the study runs this very case: its name, stage, inputs, position and derived values belong together."""
    space, vector = Space(problem.plan), {name: value for name, value in case.inputs.items() if name != REFINEMENT}
    name = case.id.removeprefix(f"{REFINED_STAGE}-")
    is_finer, axes = name != case.id, [axis.id for axis in space.axes]
    if (case.stage != (REFINED_STAGE if is_finer else name.rpartition("-")[0])
            or case.inputs.get(REFINEMENT) != (REFINED_BY if is_finer else None)
            or case.position is not None and case.position.keys() != set(axes)):
        return "impossible"
    drawn = (vector, case.position and tuple(case.position[axis] for axis in axes))
    choice = planned.choice(space, name, drawn, bounds=len(problem.objectives))
    if choice == "impossible" or case.derived != space.derived(vector):
        return "impossible"
    return "possible" if is_finer else choice  # Only the worst cases are solved again.
