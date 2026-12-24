"""What a study observed, written so that every statement points at a recorded case."""

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Literal

from ..matrix import CaseResult
from .space import Position, Vector
from .statistics import Fraction, Moments

SCHEMA = "trace-study/1"


@dataclass(frozen=True)
class Objective:
    """One bound of an assertion; its margin is negative where the bound is broken."""

    assertion: str
    bound: Literal["minimum", "maximum"]
    limit: float
    unit: str = ""

    @property
    def id(self) -> str:
        return f"{self.assertion}.{self.bound}"

    def margin(self, metrics: Mapping[str, float]) -> float | None:
        if self.assertion not in metrics:
            return None
        value = metrics[self.assertion]
        return value - self.limit if self.bound == "minimum" else self.limit - value


@dataclass(frozen=True)
class Record:
    """One evaluated vector of inputs. Sampled vectors have no position on the axes."""

    id: str
    stage: str
    position: Position | None
    vector: Vector
    result: CaseResult

    @property
    def observed(self) -> bool:
        return self.result.status in ("pass", "fail")


@dataclass(frozen=True)
class Worst:
    case: str
    value: float
    margin: float


@dataclass(frozen=True)
class Sensitivity:
    """How one axis alone changes a margin; `monotone` is false when an inner level is an extreme."""

    axis: str
    swing: float
    monotone: bool
    levels: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Effect:
    """The change of a margin that a number of runs attributes to one axis."""

    axis: str
    change: float


@dataclass(frozen=True)
class Finding:
    """Everything a study found out about one bound."""

    objective: Objective
    nominal_margin: float | None
    worst: Worst | None
    worst_by_stage: dict[str, Worst]
    sensitivities: tuple[Sensitivity, ...]
    main_effects: tuple[Effect, ...]
    restored: tuple[Effect, ...]
    interior: tuple[str, ...]
    improvements: tuple[tuple[int, float], ...]
    refined_margin: float | None


@dataclass(frozen=True)
class Combination:
    """How the bounds were combined, and what that design cannot tell apart."""

    kind: Literal["vertices", "screening"]
    runs: int
    moved: int
    statement: str


@dataclass(frozen=True)
class SampleSummary:
    """Probabilities appear only when every parameter declares its distribution."""

    kind: str
    samples: int
    rejected: int
    seed: int
    interpretation: Literal["coverage", "probability"]
    statement: str
    failing: Fraction | None
    failing_by_assertion: dict[str, Fraction]
    metrics: dict[str, Moments]


@dataclass(frozen=True)
class SearchSummary:
    runs: int
    budget: int
    descents: int
    converged: int
    statement: str


@dataclass(frozen=True)
class StudyReport:
    """The outcome of a study. Missing evidence keeps it from passing."""

    name: str
    study: dict
    identity: dict[str, str]
    axes: tuple[str, ...]
    records: tuple[Record, ...]
    findings: tuple[Finding, ...]
    combination: Combination | None
    sampling: SampleSummary | None
    search: SearchSummary | None
    problems: tuple[str, ...]
    limitations: tuple[str, ...]

    @property
    def status(self) -> Literal["pass", "fail", "incomplete"]:
        if any(finding.worst is not None and finding.worst.margin < 0 for finding in self.findings):
            return "fail"
        return "incomplete" if self.problems else "pass"

    def record(self, case: str) -> Record:
        return next(record for record in self.records if record.id == case)

    def finding(self, objective: str) -> Finding:
        return next(finding for finding in self.findings if finding.objective.id == objective)

    def to_json(self) -> str:
        cases = [{"id": record.id, "stage": record.stage, "inputs": record.result.case.axes,
                  "position": None if record.position is None else dict(zip(self.axes, record.position, strict=True)),
                  **{key: value for key, value in asdict(record.result).items() if key != "case"}}
                 for record in self.records]
        findings = [{"id": finding.objective.id, **asdict(finding)} for finding in self.findings]
        summaries = {name: value and asdict(value) for name, value in (
            ("combination", self.combination), ("sampling", self.sampling), ("search", self.search))}
        return json.dumps({
            "schema": SCHEMA, "name": self.name, "status": self.status, "problems": self.problems, "identity": self.identity,
            "study": self.study, "axes": self.axes, "findings": findings, **summaries,
            "limitations": self.limitations, "cases": cases,
        }, indent=1, allow_nan=False) + "\n"

    def summary(self) -> str:
        lines = [f"{self.status.upper()}: {self.name}, {len(self.axes)} independent axes, {len(self.records)} runs"]
        lines += [f"  {problem}" for problem in self.problems]
        for finding in self.findings:
            lines += _describe(finding)
        for part in (self.combination, self.sampling, self.search):
            if part is not None:
                lines.append(f"  {part.statement}")
        return "\n".join(lines)


def _describe(finding: Finding) -> list[str]:
    objective, unit = finding.objective, finding.objective.unit
    if finding.worst is None:
        return [f"  {objective.id}: never observed"]
    verdict = "FAIL" if finding.worst.margin < 0 else "ok"
    lines = [(f"  {verdict:<4} {objective.id} {objective.limit:g} {unit}: worst {finding.worst.value:.6g} {unit}, "
              f"margin {finding.worst.margin:+.4g} {unit} in {finding.worst.case}")]
    if finding.nominal_margin is not None:
        stages = ", ".join(f"{stage} {worst.margin:+.4g}" for stage, worst in finding.worst_by_stage.items())
        lines.append(f"       margins: nominal {finding.nominal_margin:+.4g}, {stages}")
    if finding.restored:
        effects = ", ".join(f"{effect.axis} {effect.change:+.3g}" for effect in finding.restored[:5])
        lines.append(f"       margin regained by one input back at nominal: {effects}")
    if finding.interior:
        lines.append(f"       worst between the bounds of: {', '.join(finding.interior)}")
    if finding.refined_margin is not None:
        lines.append(f"       with finer solver steps the margin changes by "
                     f"{finding.refined_margin - finding.worst.margin:+.2g} {unit}")
    return lines
