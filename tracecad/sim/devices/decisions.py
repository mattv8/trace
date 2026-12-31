"""Decisions that the solver cannot step over, and the states that depend on them.

ngspice chooses its steps by the error of charges and by the settings of a bench. A condition in a behavioural source is
no charge. If it changes within a step, everything that depends on it counts the whole step as one side, however long the
step is. `decision` makes the solver repeat such a step until it is short.
"""

_OPEN_CUT = 0.1
_YES_V = 10
_LONGEST_DOUBT = 2.0
_FIRST_STEPS = 100  # The first step of a run is a hundredth of the time to the first corner of a source.
_BEYOND_V = 0.5
_LAGS = 4  # What lasts for three lags is seen, at the latest 2.3 lags after it happened. The fourth is a margin.
# From 1e7 V on, the last digit exceeds the tightest `vntol` of a bench, and the solver iterates up to a third more.
_REFERENCE_V = -1e5
_REFERENCE_LOAD_A = 1000
_FARAD = 1e-15


def _not(condition: str) -> str:
    return f"!({condition})"


def _yes(node: str) -> str:
    return f"({yes(node)})"


def _all(*conditions: str) -> str:
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? {expression} : 0)"
    return expression


def _any(*conditions: str) -> str:
    expression = conditions[-1]
    for condition in reversed(conditions[:-1]):
        expression = f"({condition} ? 1 : {expression})"
    return expression


def _hysteresis(signal: str, low: float, high: float, between: str) -> str:
    return f"({signal}>={high:.17g} ? 1 : ({signal}<={low:.17g} ? 0 : {between}))"


def _smooth_gate(done: str) -> str:
    offset = f"({done}-{_OPEN_CUT})"
    travel = f"({offset}/{1 - 2 * _OPEN_CUT:g})"
    return f"({offset}<=0 ? 0 : ({travel}>=1 ? 1 : {travel}^2*(3-2*{travel})))"


def reference(node: str, within_s: float) -> list[str]:
    """What the decisions and states of one part share. `within_s` is the shortest time that any of them is given.

    The solver allows a charge an error in proportion to its size. Against this voltage every state is a tiny change of a
    large charge, so tight tolerances add no steps. The accuracy comes from short steps around decisions instead, and
    from rates that are constant between them.
    """
    return [
        # The solver never checks the first step of a run. The corner of this source caps it at `within_s`, as short as a
        # decision needs. It must not be shorter: the solver also takes the order of its equations from this step, and in a
        # much shorter one every capacitor of the circuit outweighs everything else.
        f"v{node} {node} 0 pwl(0 {_REFERENCE_V:.17g} {_FIRST_STEPS * within_s:.17g} {_REFERENCE_V:.17g})",
        # The solver holds the current of every voltage source to its tolerance. Without this load, most of the time only the
        # rounding of the capacitors flows here. In a very short step it exceeds `abstol`, 1 pA by default, and the run can
        # stand still. Of 1 kA at least 0.1 mA is allowed, at a `reltol` of 1e-7. By estimate a hundred capacitors round less
        # in steps above 3e-20 s. That is no guaranteed bound, because the solver has no shortest step.
        f"i{node} {node} 0 {_REFERENCE_LOAD_A}",
        f".model {node}up sw(ron=1e12 roff=1e12 vt={_YES_V + _BEYOND_V:.17g} vh=0)",
        f".model {node}down sw(ron=1e12 roff=1e12 vt=-{_BEYOND_V:.17g} vh=0)",
    ]


def shortest_decision(lines: list[str]) -> float | None:
    """The shortest `within_s` among the references in these lines, or None if there is no decision in them."""
    corners = [float(line.split()[5]) for line in lines if f" 0 pwl(0 {_REFERENCE_V:.17g} " in line]
    return min(corners) / _FIRST_STEPS if corners else None


def state(node: str, shared: str, rate: str, at_start: str) -> list[str]:
    """A voltage that changes by `rate` volts per second. An operating point finds it at `at_start`."""
    return [f"c{node} {node} {shared} {_FARAD:.17g}",
            f"b{node} 0 {node} i=time>0 ? {_FARAD:.17g}*({rate}) : 1m*(({at_start})-v({node}))"]


def decision(node: str, shared: str, expression: str, within_s: float, at_start: str | None = None) -> list[str]:
    """A node that shows a decision: `yes(node)` is true for a decision of 1 and false for 0.

    `expression` is a solver expression with these two values. `held(node)` in it keeps what was decided before; then
    `at_start` has to say what holds at time zero.

    Whatever lasts for `within_s` is seen, no later than `within_s` after the accepted steps show the crossing, and a
    shorter visit may be seen or not. This holds for every method, tolerance and step that a bench may choose, if the
    input settles between its changes. Add `doubt` and its guard for an input from outside, which may not. Each change
    costs about 15 accepted steps.

    Never integrate a decision: many short visits add up to nothing in it. A state that adds up integrates the condition
    itself, and the decision beside it only keeps the steps around a change short. The solver counts such a step as one
    side or as something in between, so every change adds an error to the sum. The largest one in 295,000 crossings was
    0.37 of `within_s`, which is a measurement and no proof. The first step of a run is an exception: it is `within_s` long,
    and a change within it can count for all of it.

    The node follows the decision with a lag. If the decision changes within a long step, the node gets to the other end
    of its range in that one step. The two switches connect nothing. Their thresholds lie just beyond this range, and
    ngspice repeats a step that runs towards the threshold of a switch too fast. A step with a change therefore ends up
    shorter than two lags, or than `within_s` if short visits have left the node in the middle.
    """
    target = f"{_YES_V}*({expression})"
    settled = target if at_start is None else f"{_YES_V}*({at_start})"
    return [
        *state(node, shared, f"({target}-v({node}))/{within_s / _LAGS:.17g}", settled),
        # The trapezoidal rule can carry the node across a threshold in a long step. The switches must not see that.
        f"b{node}seen {node}seen 0 v=min(max(v({node}),0),{_YES_V})",
        f"s{node}up 0 0 {node}seen 0 {shared}up",
        f"s{node}down 0 0 {node}seen 0 {shared}down",
    ]


def doubt(node: str, shared: str, within_s: float, expression: str | None = None) -> list[str]:
    """How long a decision has been neither yes nor no, in units of `within_s`. See `doubt_guard`.

    A decision with `held` may rest where a short visit left it. Give its expression as well, then only the time counts in
    which it is asked for the other side.

    With the trapezoidal rule, an input that changes with every step can keep the node of a decision in the middle, where
    its switches do not see it. As long as it is there, this count keeps the steps short in the same way.
    """
    middle = f"v({node})>{0.25 * _YES_V:.17g} && v({node})<{0.75 * _YES_V:.17g}"
    if expression is not None:
        # ngspice evaluates both sides of &&. Only check for disagreement inside the middle band.
        middle = f"({middle}) ? (abs(({expression})-{held(node)})>0.01) : 0"
    count = f"{node}doubt"
    return [
        *state(count, shared, f"({middle}) ? {1 / within_s:.17g} : -v({count})/{within_s / 10:.17g}", "0"),
        f"b{count}seen {count}seen 0 v=min(max(v({count}),0),{_LONGEST_DOUBT:.17g})*{_YES_V / _LONGEST_DOUBT:.17g}",
        f"s{count} 0 0 {count}seen 0 {shared}up",
    ]


def doubt_guard(ref: str, node: str, what: str) -> dict:
    """Refuse a run in which a decision hangs between yes and no.

    Either the quantity itself crosses its threshold faster than the decision follows. Or the trapezoidal rule makes it
    jump to the other side and back with every step, and then no reading of the accepted steps is right.
    """
    return {"quantity": f"v({node}doubt)", "limit": _LONGEST_DOUBT, "message": (
        f"UNDECIDED: {ref}: {what} keeps crossing its threshold faster than this part is followed, so this run does not show "
        "what the part does. If only the solver makes it jump, the method gear or a smaller max_step_s helps")}


def timer(node: str, shared: str, rate: str, at_start: str) -> list[str]:
    """A state on a scale of 100 V that rises from 0 V and is emptied with a short lag.

    Like a decision it cannot be emptied within one long step. Otherwise the trapezoidal rule would carry the speed of
    that jump into the next rise. What the timer has reached is again a matter for a decision.
    """
    return [
        *state(node, shared, rate, at_start),
        f"b{node}seen {node}seen 0 v=max(v({node}),0)",
        f".model {node}empty sw(ron=1e12 roff=1e12 vt=-0.05 vh=0)",
        f"s{node}empty 0 0 {node}seen 0 {node}empty",
    ]


def margin(node: str, quantity: str, threshold: float) -> str:
    """How far a quantity is above a threshold, 1 V for 0.1 %.

    The solver knows a node within its tolerance only. Applied to this difference instead of to the quantity itself, that
    tolerance leaves no doubt about the side.
    """
    return f"b{node} {node} 0 v=1000*({quantity}/{threshold:.17g}-1)"


def yes(node: str) -> str:
    return f"v({node})>{_YES_V / 2:.17g}"


def held(node: str) -> str:
    # The clipped value: a node that is held beyond its range would need longer for the next change.
    return f"v({node}seen)/{_YES_V}"
