"""Run one recorded case again and compare it with its record."""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from math import isfinite
from typing import Annotated, Any

from pydantic import PlainValidator, TypeAdapter, ValidationError

from ..matrix import Case, CaseResult, run_matrix
from . import planned
from .engine import OBSERVED, REFINED_BY, REFINED_STAGE, REFINEMENT, Execution, Problem
from .report import SCHEMA
from .space import Space

_PROVENANCE = {"solver": "solver", "circuit": "compiled_sha256", "waveform": "waveform_sha256"}


def _number(value: object) -> object:
    if isinstance(value, bool) or not isinstance(value, int | float) or not isfinite(value):
        raise ValueError(f"{value!r} is not a number")
    return value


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

    It does not vouch for what the report concludes from all its cases.
    """

    recorded: Recorded
    result: CaseResult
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
    case = recorded.case
    if case.inputs.keys() - {REFINEMENT} != {parameter.id for parameter in problem.plan.parameters} or (
            REFINEMENT in case.inputs and not problem.refinable):
        raise ValueError(f"the case sets other inputs than the study {problem.name}")
    limit = (execution or Execution()).timeout_s
    [result] = run_matrix([Case(case.id, case.inputs)], problem.evaluate, workers=1, timeout_s=limit).results
    stated = {name: text for name, text in recorded.identity.items() if name not in OBSERVED}
    same = {name: bool(result.provenance.get(key)) and result.provenance[key] == case.provenance.get(key)
            for name, key in _PROVENANCE.items()}
    return Replay(recorded, result, {
        "design": bool(problem.identity) and problem.identity == stated,
        "study": (recorded.name, recorded.study) == (problem.name, json.loads(problem.plan.model_dump_json(exclude_none=True))),
        "bounds": (recorded.bounds, recorded.unbounded) == ([*map(asdict, problem.objectives)], [*problem.unbounded]),
        "refinement": recorded.refinement == (REFINED_BY if problem.refinable else None),
        "inputs": _is_chosen(problem, case),
        **same, "solver": same["solver"] and case.provenance["solver"] == recorded.identity.get("solver"),
        "outcome": (case.status, case.metrics, case.findings, _other(case.provenance))
                   == (result.status, result.metrics, [*result.findings], _other(result.provenance))})


def _other(provenance: Mapping[str, str]) -> dict[str, str]:
    """What an evaluator recorded besides, such as the number of samples. The machine may be another one."""
    return {key: text for key, text in provenance.items() if key not in (*_PROVENANCE.values(), "environment")}


def _is_chosen(problem: Problem, case: RecordedCase) -> bool:
    """Whether the study runs this very case: its name, inputs, position and derived values belong together."""
    space, vector = Space(problem.plan), {name: value for name, value in case.inputs.items() if name != REFINEMENT}
    is_finer = case.stage == REFINED_STAGE
    stage, _, number = case.id.removeprefix(f"{REFINED_STAGE}-" if is_finer else "").rpartition("-")
    position = case.position and tuple(case.position.values())
    return ((is_finer or stage == case.stage) and number.isdecimal()
            and case.inputs.get(REFINEMENT) == (REFINED_BY if is_finer else None)
            and (position is None or list(case.position) == [axis.id for axis in space.axes])
            and planned.is_chosen(space, stage, vector, position)
            and case.derived == space.derived(vector))
