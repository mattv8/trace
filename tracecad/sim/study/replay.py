"""Run one recorded case again and compare it with its record."""

import json
from dataclasses import dataclass

from ..matrix import Case, CaseResult, run_matrix
from .engine import Execution, Problem
from .report import SCHEMA

_CIRCUIT, _WAVEFORM = "compiled_sha256", "waveform_sha256"


@dataclass(frozen=True)
class Replay:
    recorded: dict
    result: CaseResult

    @property
    def same_circuit(self) -> bool:
        """Whether the compiled deck and models are byte-identical to the recorded ones."""
        return self._same(_CIRCUIT)

    @property
    def same_waveform(self) -> bool:
        return self._same(_WAVEFORM)

    def summary(self) -> str:
        solver, before = (item.get("solver", "unknown") for item in (self.result.provenance, self.recorded["provenance"]))
        lines = [f"{self.recorded['id']} replayed with {solver}, recorded with {before}: {self.result.status}",
                 f"  circuit {'identical' if self.same_circuit else 'DIFFERENT'}",
                 f"  waveform {'identical' if self.same_waveform else 'DIFFERENT'}"]
        lines += [f"  {name} {value:.9g}, recorded {self.recorded['metrics'].get(name, float('nan')):.9g}"
                  for name, value in self.result.metrics.items()]
        return "\n".join([*lines, *(f"  {finding}" for finding in self.result.findings)])

    def _same(self, key: str) -> bool:
        digest = self.result.provenance.get(key)
        return digest is not None and digest == self.recorded["provenance"].get(key)


def recorded_case(report: str, case: str) -> dict:
    """Read one case from the JSON text of a study report."""
    data = json.loads(report)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"not a {SCHEMA} report")
    found = next((item for item in data["cases"] if item["id"] == case), None)
    if found is None:
        raise ValueError(f"the report has no case {case}")
    return found


def replay(problem: Problem, recorded: dict, execution: Execution | None = None) -> Replay:
    """Evaluate the recorded inputs with the present design, models and solver."""
    limit = (execution or Execution()).timeout_s
    [result] = run_matrix([Case(recorded["id"], recorded["inputs"])], problem.evaluate, workers=1, timeout_s=limit).results
    return Replay(recorded, result)
