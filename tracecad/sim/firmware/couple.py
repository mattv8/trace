"""Couple an emulated chip and a declared bench, and state how far each result can be trusted.

The report holds every event of the closed loop, the evidence from verifying it, and a verdict. A
result is closed only if nothing in it is in doubt and it holds in every run that verifies it. What
it takes from the declaration without any proof stands beside the verdict, under `assumes`.
"""

from collections.abc import Callable, Sequence

from ..service import enrich_checks
from .circuit import BenchCircuit, select
from .corner import (
    BenchSetup,
    Comparison,
    IncompleteObservation,
    Loops,
    Setup,
    checks,
    digest,
)
from .coupling_contracts import Coupling
from .history import NS, Event
from .loop import Closure, Guest
from .validity import unknown_states
from .variants import Variant
from .verify import Verification

SCHEMA = "trace.coupling/2"
LIMITATIONS = (
    "Emulated firmware against a simulated circuit. It is not a hardware measurement and qualifies nothing.",
    "Instruction timing is the emulator's fixed rate, not the chip's. Only peripheral timing follows the chip's clocks.",
    "Pads have no clamp diodes: a pin driven above its supply does not feed the chip.",
    "An input switches once each time it passes its undefined range. Noise can make a real one switch several times.",
    "Only a sample of chips between the extremes was tried. Firmware that reacts to a narrow range of times can still differ.",
    "An unknown pad was tried in each state that it can have, one for as long as it is unknown. A real one may change in that time.",
    "Unseen timing errors are taken to repeat for each output, direction and odd or even pulse.",
    ("Timing estimates, including known_to_s, assume the error shrinks with the solver step. They are not proven bounds. "
     "When each edge causes the next, errors can add up and the finer loop can miss part of the drift."),
)
_WORST_FIRST = ("failed", "unfinished", "inconclusive", "closed")


def _row(event: Event, **state) -> dict:
    return {"at_ns": event.at_ns, **state}


def _history(closure: Closure) -> dict:
    solution, run = closure.solution, closure.shown
    return {
        "events_sha256": digest(closure),
        "inputs": [_row(event, channel=event.channel, value=event.value) for event in closure.shown_inputs],
        "outputs": [_row(change, gpio=change.gpio, drive=change.drive, pull=change.pull) for change in run.pads],
        "resets": [_row(reset, origin=reset.origin, cause=reset.cause, scope=reset.scope) for reset in run.resets],
        "compiled_sha256": solution.compiled_sha256, "waveform_sha256": solution.waveform_sha256,
        "guest": closure.run.evidence,
    }


def _supply_history(loops: Loops, closure: Closure) -> dict:
    view, horizon_s = closure.observation.view, loops.horizon_s
    return {
        "chip_on": [{"start_s": start, "end_s": min(end, horizon_s)} for start, end in view.on if start < horizon_s],
        "outside_range": [{"start_s": item.start_s, "end_s": item.end_s, "extreme_v": item.extreme_v, "ends_off": item.ends_off}
                          for item in view.outside(*loops.coupling["supply"]["operating_v"]) if item.start_s < horizon_s]}


def _assumes(loops: Loops) -> list[dict]:
    """What the verdict takes from the declaration, for the worst case in all loops that it rests on."""
    if not loops.assumed:
        return []
    supply, spells = loops.coupling["supply"], [item.spell for item in loops.assumed]
    return [{
        "text": f"the chip keeps working below {supply['operating_v'][0]:g} V until it is switched off",
        "from_s": min(spell.start_s for spell in spells), "longest_s": max(spell.end_s - spell.start_s for spell in spells),
        "lowest_v": min(spell.extreme_v for spell in spells), "reason": supply["below_range"]["reason"],
        "answers": sorted({text for item in loops.assumed for text in item.answers})}]


def _effort(loops: Loops) -> dict:
    runs = loops.guest.runs
    return {"loops": loops.count, "solver_runs": loops.solves, "margin_runs": loops.moved, "guest_runs": runs,
            "emulated_s": runs * loops.limits.ends_ns / NS}


def _variant(item: Comparison) -> dict:
    return {"name": item.variant.name, "finished": item.finished, "same_events": item.same_events,
            "same_checks": item.same_checks, "same_resets": item.same_resets, "largest_shift_s": item.largest_shift_s,
            "problem": item.problem}


def _unknown_states(loops: Loops) -> list[dict]:
    """Every unknown state of the nominal loop, and whether the result is the same for all its outcomes."""
    tests = [item for item in loops.compared if item.variant.pads and not item.variant.settled]
    disproved = {period for item in tests if item.problem for period in item.variant.pads}
    tried = {period for item in tests for period in item.variant.pads}
    return [{"gpio": item.period.gpio, "what": item.what, "start_s": item.start_s, "end_s": item.end_s,
             "verified": item.accepted and item.period in tried - disproved}
            for item in unknown_states(loops.coupling["pins"], loops.nominal.closure.run, loops.horizon_s)]


def _corner_report(setup: Setup, horizon_s: float) -> dict:
    verification = Verification(setup, horizon_s)
    loops, nominal = verification.loops, verification.nominal
    if nominal.unfinished:
        agreed_s = nominal.agreed_ns / NS
        return {"status": "unfinished", "agreed_until_s": agreed_s, "reasons": [{"time_s": agreed_s, "text": nominal.unfinished}],
                **_history(nominal), **_supply_history(loops, nominal), "checks": [], "effort": _effort(loops)}
    verification.verify()
    for doubt in loops.additional_distances:
        loops.add(doubt.start_s, doubt.text)
    if not loops.reasons:
        for doubt in loops.unmatched_events:
            loops.add(doubt.start_s, doubt.text)
    reasons = loops.reasons
    found = checks(nominal)
    if reasons:
        found = [{**check, "status": "unknown"} if check["status"] == "pass" else check for check in found]
    return {
        "status": "inconclusive" if reasons else "closed", "assumes": _assumes(loops), "reasons": reasons,
        **({"inconclusive_from_s": reasons[0]["time_s"]} if reasons else {}),
        **_history(nominal), **_supply_history(loops, nominal),
        **({"inputs": verification.events} if verification.events else {}),
        **({"refinement": verification.refinement} if verification.refinement else {}),
        **({"coverage": verification.coverage} if verification.coverage and not reasons else {}),
        "estimates": verification.estimates, "checks": found, "repeats": loops.coupling["repeats"],
        "unknown_states": _unknown_states(loops), "variants": [_variant(item) for item in loops.compared],
        "effort": _effort(loops),
    }


def couple_corners(setups: dict[str, Setup], horizon_s: float) -> dict:
    """Close and verify the loop at every corner, each on its own. A corner that fails does not hide the others."""
    corners = []
    for corner, setup in setups.items():
        try:
            report = _corner_report(setup, horizon_s)
        except IncompleteObservation as error:
            # No trustworthy nominal history. Even asking this solution for checks or digests is unsafe.
            report = {"status": "inconclusive", "inconclusive_from_s": 0.0, "reasons": [{"time_s": 0.0, "text": str(error)}],
                      "checks": [], "estimates": {}}
        except ValueError as error:
            report = {"status": "failed", "reasons": [{"time_s": 0.0, "text": str(error)}], "checks": []}
        corners.append({"corner": corner, **report})
    coupling = next(iter(setups.values())).coupling
    ignored = [f"GPIO{item['gpio']} is left out: {item['reason']}" for item in coupling.get("ignored", [])]
    return {
        "schema": SCHEMA, "coupling": coupling["id"], "bench": coupling["bench"], "ref": coupling["ref"],
        "target": coupling["target"], "horizon_s": horizon_s, "qualifying": False,
        "status": min((corner["status"] for corner in corners), key=_WORST_FIRST.index),
        "corners": corners, "limitations": [*LIMITATIONS, *ignored],
    }


def corner_names(design: dict, coupling: dict) -> list[str]:
    bench = next((item for item in design["simulation_spec"]["testbenches"] if item["id"] == coupling["bench"]), {})
    return [corner["id"] for corner in bench.get("corners") or [{"id": "nominal"}]]


def couple(design: dict, guest: Guest, *, coupling_id: str | None = None, corners: Sequence[str] | None = None) -> dict:
    """Run one declared coupling at the named bench corners, or at all of them.

    From Python, call this from a script file guarded by `if __name__ == "__main__"` so
    the native solver's workers can start. Benches using imported models stay in threads.
    """
    coupling = Coupling.model_validate(select(design, coupling_id)).model_dump(exclude_none=True)
    names = corners or corner_names(design, coupling)
    horizons = {BenchCircuit(design, coupling, name).horizon_s for name in names}

    def circuit_for(corner: str) -> Callable[[Variant], BenchCircuit]:
        return lambda variant: BenchCircuit(design, coupling, corner, variant)

    report = couple_corners({name: BenchSetup(coupling, guest, circuit_for(name), name) for name in names}, horizons.pop())
    for corner in report["corners"]:
        corner["checks"] = enrich_checks(design["simulation_spec"], corner["checks"])
    return report


if __name__ == "__main__":
    from .command import main

    raise SystemExit(main())
