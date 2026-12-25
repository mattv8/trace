"""What a study observed, written so that every statement follows from its runs and points at a recorded case."""

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Literal

from .statistics import Fraction, Moments
from .verdict import MOST_SHARING, Objective, Record, Verdict

SCHEMA = "trace-study/4"
Ending = Literal["budget used", "nothing worse nearby", "a neighbour could not be measured", "no measured point",
                 "no new admissible point", "nothing to follow"]
_PLANNED = {"one-at-a-time": "single changes", "vertices": "combinations of the bounds",
            "screening": "rows of a screening design"}
_CAUTION = "Worst case found, not a limit on how bad it can get."
_SHOWN_REASONS = 8
_SHOWN_EFFECTS = 5


@dataclass(frozen=True)
class Worst:
    case: str
    value: float
    margin: float


@dataclass(frozen=True)
class Refined(Worst):
    """The lowest margin with finer solver settings; `change` is how far these moved the margin of `case`."""

    change: float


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
    """Everything a study found out about one bound.

    `worst` is the lowest margin with normal solver settings, `lowest` that of all runs, and `sharing` counts the
    cases that have exactly the margin of `worst`. The verdict and the estimates take `numerical_change`, the
    largest one that finer settings showed, for the error of every margin.
    `restored` and `interior` describe the case `explained`. That is the worst one, unless explaining
    it led to a worse case that nothing explains.
    """

    objective: Objective
    nominal_margin: float | None
    lowest: Worst | None
    worst: Worst | None
    sharing: int
    refined: Refined | None
    numerical_change: float | None
    worst_by_stage: dict[str, Worst]
    sensitivities: tuple[Sensitivity, ...]
    main_effects: tuple[Effect, ...]
    explained: str | None
    restored: tuple[Effect, ...]
    interior: tuple[str, ...]
    improvements: tuple[tuple[int, float], ...]


@dataclass(frozen=True)
class Design:
    """The inputs that a method planned, and what the orderings and its budget left of them.

    Of the inputs that the orderings forbid, `moved` have allowed ones nearby and `forbidden` have none.
    Several can share a replacement, and `max_runs` can keep some of the replacements from being run.
    """

    kind: Literal["one-at-a-time", "vertices", "screening"]
    planned: int
    as_planned: int
    moved: int
    forbidden: int
    replacements_found: int
    replacements_run: int
    runs: int

    @property
    def statement(self) -> str:
        if self.as_planned == self.planned > 1:
            return f"All {self.planned} {_PLANNED[self.kind]} were run."
        text = f"{self.as_planned} of {self.planned} {_PLANNED[self.kind]} were run as planned."
        if self.moved:
            text += (f" The orderings forbid {self.moved}. The study found {self.replacements_found} allowed inputs near them "
                     f"and ran {self.replacements_run}.")
        if self.replacements_run < self.replacements_found:
            text += " max_runs left no room for the others."
        if self.forbidden:
            text += f" The orderings forbid {self.forbidden}, and the study found no allowed inputs near them."
        return text


@dataclass(frozen=True)
class Screening(Design):
    """A two-level design in place of all combinations. It tells effects apart only while every row is in place."""

    replaced: int
    balanced: bool
    predicted: tuple[str, ...]
    unpredicted: tuple[str, ...]

    @property
    def statement(self) -> str:
        text = f"{super().statement} The design stands for {self.replaced} combinations of the bounds."
        if not self.balanced:
            return f"{text} Some of its rows were moved or not measured, so no effect of a single input is given."
        text += " Main effects are clear of two-axis interactions, which are confounded with each other."
        if self.predicted:
            text += f" The corner that the main effects predict was run for {', '.join(self.predicted)}."
        if self.unpredicted:
            text += f" It was not run for {', '.join(self.unpredicted)}, because of max_runs or an ordering."
        return text


@dataclass(frozen=True)
class SampleSummary:
    """Probabilities appear only when every parameter declares its distribution and the verdict misses nothing.

    `gap` is the first thing that it does miss.
    """

    kind: Literal["latin_hypercube", "monte_carlo"]
    seed: int
    samples: int
    rejected: int
    ordered: bool
    unmeasured: int
    undistributed: tuple[str, ...]
    gap: str | None = None
    failing: Fraction | None = None
    failing_by_assertion: dict[str, Fraction] | None = None
    metrics: dict[str, Moments] | None = None

    @property
    def interpretation(self) -> Literal["coverage", "probability"]:
        return "coverage" if self.failing is None else "probability"

    @property
    def statement(self) -> str:
        if not self.samples:
            return f"The orderings forbid all {self.rejected} draws, so there is no sample."
        drawn = f"{self.samples} of {self.samples + self.rejected} draws"
        samples = f"The {drawn} that the orderings allow" if self.ordered else f"{self.samples} samples"
        undistributed = f"{len(self.undistributed)} parameters declare no distribution: {', '.join(self.undistributed)}"
        if self.gap:
            also = f" Also, {undistributed}." if self.undistributed else ""
            return f"{samples} were run, but no probability is estimated, because evidence is missing: {self.gap}.{also}"
        if self.undistributed:
            return f"{samples} cover the ranges. They give no probability or yield, because {undistributed}."
        if self.failing is None:
            return f"{samples} are too few to estimate a probability."
        circuits = f"the circuits that the orderings allow ({drawn})" if self.ordered else "all circuits"
        least, most = self.failing.estimate
        text = f"Under the declared distributions an estimated {least:.3g} of {circuits} break a bound."
        if most > least:
            text = (f"Under the declared distributions an estimated {least:.3g} to {most:.3g} of {circuits} break a bound. "
                    f"{self.failing.most - self.failing.least} of these samples can count either way, because finer solver "
                    "settings changed a margin by at least as much as they have.")
        if self.failing.low is None:
            return f"{text} There is no interval, because the samples of a Latin hypercube depend on each other."
        return (f"{text} The exact {self.failing.confidence:.0%} interval for these is "
                f"{self.failing.low:.3g} to {self.failing.high:.3g}.")


@dataclass(frozen=True)
class SearchSummary:
    """`endings` says for each bound why the search went no further.

    A descent reaches a local minimum where no step of `finest_step` lowers the margin by more than `resolution`, a
    share of its whole spread. `draws` counts the seeded points of the last round, in which a search without a
    direction looks for new ones.
    """

    runs: int
    budget: int
    descents: int
    converged: int
    finest_step: float
    resolution: float
    draws: int
    endings: dict[str, Ending]

    @property
    def statement(self) -> str:
        endings = "; ".join(f"{objective}: {self._reason(ending)}" for objective, ending in self.endings.items())
        text = (f"The search spent {self.runs} of {self.budget} runs. {self.converged} of {self.descents} descents reached a "
                "local minimum")
        if self.converged:
            text += (f", where no step of {self.finest_step:g} lowers the margin by more than {100 * self.resolution:g}% of "
                     "its spread")
        text += f". Why it ended: {endings}."
        if "nothing to follow" in self.endings.values():
            text += " Where every measured margin was the same, it looked at seeded points spread over the box."
        return f"{text} A worse point may still exist."

    def _reason(self, ending: Ending) -> str:
        return f"{ending} in {self.draws} draws" if ending == "no new admissible point" else ending


@dataclass(frozen=True)
class StudyReport:
    """The outcome of a study. Its verdict comes from `judge` alone.

    `unbounded` names the assertions without a bound, and `refinement` is the divisor of the finer solver
    settings, or None if nothing was solved with them.
    """

    name: str
    study: dict
    identity: dict[str, str]
    unbounded: tuple[str, ...]
    refinement: int | None
    axes: tuple[str, ...]
    records: tuple[Record, ...]
    findings: tuple[Finding, ...]
    one_at_a_time: Design | None
    combination: Design | None
    sampling: SampleSummary | None
    search: SearchSummary | None
    verdict: Verdict
    limitations: tuple[str, ...]

    @property
    def status(self) -> Literal["pass", "fail", "incomplete"]:
        return self.verdict.status

    @property
    def failures(self) -> tuple[str, ...]:
        return self.verdict.failures

    @property
    def problems(self) -> tuple[str, ...]:
        """What the study did not show, although a pass would need it."""
        return self.verdict.gaps

    @property
    def without_effect(self) -> tuple[str, ...]:
        """The axes that changed no margin on their own, neither from the nominal case nor in an explained one."""
        alone = {item.axis for finding in self.findings for item in finding.sensitivities}
        acting = {item.axis for finding in self.findings for item in finding.sensitivities if item.swing}
        acting |= {effect.axis for finding in self.findings for effect in finding.restored if effect.change}
        return tuple(axis for axis in self.axes if axis in alone - acting)

    def record(self, case: str) -> Record:
        return next(record for record in self.records if record.id == case)

    def finding(self, objective: str) -> Finding:
        return next(finding for finding in self.findings if finding.objective.id == objective)

    def to_json(self) -> str:
        cases = [{"id": record.id, "stage": record.stage, "inputs": record.result.case.axes, "derived": record.derived,
                  "position": None if record.position is None else dict(zip(self.axes, record.position, strict=True)),
                  **{key: value for key, value in asdict(record.result).items() if key != "case"}}
                 for record in self.records]
        findings = [{"id": finding.objective.id, **{key: value for key, value in asdict(finding).items() if key != "objective"}}
                    for finding in self.findings]
        methods = {name: part and {**asdict(part), "statement": part.statement} for name, part in self._methods.items()}
        if self.sampling:
            methods["sampling"]["interpretation"] = self.sampling.interpretation
        return json.dumps({
            "schema": SCHEMA, "name": self.name, "status": self.status, "failures": self.failures, "problems": self.problems,
            "identity": self.identity, "study": self.study, "bounds": [asdict(finding.objective) for finding in self.findings],
            "unbounded": self.unbounded, "refinement": self.refinement, "axes": self.axes, "findings": findings, **methods,
            "limitations": self.limitations, "cases": cases,
        }, indent=1, allow_nan=False) + "\n"

    def summary(self) -> str:
        lines = [f"{self.status.upper()}: {self.name}, {len(self.axes)} independent axes, {len(self.records)} runs",
                 *_listed("failed", self.failures), *_listed("missing", self.problems)]
        for finding in self.findings:
            lines += _describe(finding, complete=not self.problems)
        if self.without_effect:
            lines.append(f"  Inputs that changed no margin on their own: {', '.join(self.without_effect)}. "
                         "They can still act together.")
        lines += [f"  {part.statement}" for part in self._methods.values() if part]
        return "\n".join([*lines, *(f"  {limitation}" for limitation in self.limitations)])

    @property
    def _methods(self) -> dict[str, Design | SampleSummary | SearchSummary | None]:
        return {"one_at_a_time": self.one_at_a_time, "combination": self.combination,
                "sampling": self.sampling, "search": self.search}


def limitations(refinable: bool, search_has_company: bool) -> tuple[str, ...]:
    """What no study shows, and what this one does not."""
    general = f"{_CAUTION} Nothing outside the declared ranges, inputs and models was examined."
    unrefined = "Nothing was solved again with finer solver settings, so the numerical error of the margins is not known."
    guided = ("The search also started from what the other methods found. That mostly helps, but alone it takes another way and can "
              "find a case that this one missed. A larger max_runs makes that less likely, leaving out methods does not.")
    return (general, *([] if refinable else [unrefined]), *([guided] if search_has_company else []))


def _listed(label: str, reasons: Sequence[str]) -> list[str]:
    hidden = len(reasons) - _SHOWN_REASONS
    more = [f"  {label}: {hidden} more reasons, listed in the JSON report"] if hidden > 0 else []
    return [f"  {label}: {reason}" for reason in reasons[:_SHOWN_REASONS]] + more


def _describe(finding: Finding, complete: bool) -> list[str]:
    """The lines about one bound. It is `ok` only in a study that misses nothing, and otherwise still open."""
    objective, unit = finding.objective, finding.objective.unit
    shown = finding.lowest
    if shown is None:
        return [f"  open {objective.id} {objective.limit:g} {unit}: never measured"]
    label = "FAIL" if shown.margin < 0 else "ok" if complete else "open"
    lines = [(f"  {label:<4} {objective.id} {objective.limit:g} {unit}: margin {shown.margin:+.4g} {unit}, "
              f"at {shown.value:.6g} {unit} in {shown.case}")]
    if finding.sharing > 1:
        lines.append(f"       {finding.sharing} cases share the worst margin exactly, and {min(finding.sharing, MOST_SHARING)} of them were looked at")
    if finding.numerical_change is not None:
        lines.append(f"       finer solver settings changed a margin by up to {finding.numerical_change:.3g} {unit}")
    if finding.nominal_margin is not None:
        stages = "".join(f", {stage} {worst.margin:+.4g}" for stage, worst in finding.worst_by_stage.items()
                         if stage != "attribution")
        lines.append(f"       margins by method: nominal {finding.nominal_margin:+.4g}{stages}")
    if finding.restored:
        effects = ", ".join(f"{effect.axis} {effect.change:+.3g}" for effect in finding.restored[:_SHOWN_EFFECTS])
        lines.append(f"       margin regained in {finding.explained} by one input back at nominal: {effects}")
    if finding.interior:
        lines.append(f"       worst between the bounds in {finding.explained}: {', '.join(finding.interior)}")
    return lines
