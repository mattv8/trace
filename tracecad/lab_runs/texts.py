"""What an ended run says, and how durations and places on the axis are written. The page has the same rules; one table in
tests/lab_run_texts.json holds both to them."""

import math
from datetime import UTC, datetime
from typing import Protocol

MINUTE, HOUR, DAY = 60, 3600, 86400
LIMIT_STEPS = tuple(MINUTE * minutes for minutes in (1, 2, 5, 10, 15, 20, 30, 45, 60, 90, 120, 180, 240, 360, 480, 720, 1440))
HEADROOM = 1.2  # Of a limit that is offered, over the time that a run is expected to need.
SETTLED_SECONDS, SETTLED_SHARE = 5.0, 0.02  # Before both, an estimate says nothing.
PREFIXES = ((1.0, "s"), (1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns"), (1e-12, "ps"))
MAX_INVALID = 500
HELPS = "What helps, in the testbench: fewer probes, a later start of the recording, or a larger step."
STOPPED_BEFORE = "Stopped before it started."
CRASHED = "The simulation stopped with an internal error. Start it again to retry."
SERVER_GONE = "The server restarted while it ran. There is no result."
PROGRAM_GONE = "The program that ran it has ended. There is no result."
TOO_LARGE = "Its report is larger than the 8 MiB that a stored result may have."
DATABASE_BUSY = "The database was busy for a minute, so the result was not stored."
DISK_FULL = "The disk of the server is full, so the result was not stored."
NOT_STORED = "Its result could not be stored."
PRIVATE = "It uses a private model, so its result is not stored."


class Place(Protocol):
    """A place on the axis of a run, such as tracecad.sim.allowance.Reached. That module loads the solver, this one must not."""

    axis: str
    value: float
    end: float
    share: float


def _up(value: float, step: float) -> float:
    return math.ceil(value / step - 1e-9) * step


def _amount(value: float, unit: str) -> str:
    return f"{value:g} {unit}{'' if value == 1 else 's'}"


def iso_text(moment: float | None) -> str | None:
    return moment and datetime.fromtimestamp(moment, UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def clock_text(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole // MINUTE}:{whole % MINUTE:02d}"


def about_text(seconds: float) -> str:
    """A duration that is only estimated, always rounded up."""
    if seconds <= MINUTE - 10:
        return f"about {_amount(max(10, _up(seconds, 10)), 'second')}"
    if seconds <= 20 * MINUTE:
        return f"about {_amount(_up(seconds, MINUTE) / MINUTE, 'minute')}"
    if (rounded := _up(seconds, 5 * MINUTE)) < 2 * HOUR:
        return f"about {_amount(rounded / MINUTE, 'minute')}"
    return f"about {_amount(_up(seconds, HOUR / 2) / HOUR, 'hour')}"


def _minutes(seconds: float) -> float:
    return round(seconds / MINUTE, 1)


def minutes_text(seconds: float) -> str:
    return _amount(_minutes(seconds), "minute")


def limit_name(seconds: float) -> str:
    return f"{_minutes(seconds):g} minute limit"


def next_limit(needed: float | None, present: float) -> float:
    """A sensible limit for a run that needs so many seconds, or that needs more than it had."""
    least = 2 * present if needed is None else HEADROOM * needed
    return next((step for step in LIMIT_STEPS if step >= least - 1e-6), None) or _up(least, DAY)


def needs_seconds(reached: Place | None, seconds: float) -> int | None:
    """An estimate of the whole run, once there is enough to go by."""
    if reached is None or seconds < SETTLED_SECONDS or reached.share < SETTLED_SHARE:
        return None
    done = reached.value / reached.end if reached.axis == "s" and reached.share < 1 else reached.share
    return math.ceil(seconds / done) if done > 0 else None


def _down(value: float, decimals: int) -> str:
    """Rounded down, so that the end shows only at the end."""
    return f"{math.floor(value * 10**decimals * (1 + 1e-9)) / 10**decimals:.{decimals}f}"


def part_text(value: float, end: float, unit: str) -> str:
    """'4.0 of 10 ms', always to a hundredth of the end."""
    decimals = max(0, -math.floor(math.log10(end / 100) + 1e-9))
    whole = f"{end:.{decimals}f}"
    return f"{_down(value, decimals)} of {whole.rstrip('0').rstrip('.') if decimals else whole} {unit}"


def reached_text(reached: Place) -> str:
    """How far a run is on its axis. A sweep need not start at zero, so it says its share."""
    if reached.axis != "s":
        return f"{_down(100 * reached.share, 0)} %"
    scale, unit = next(((scale, unit) for scale, unit in PREFIXES if reached.end >= scale * (1 - 1e-9)), PREFIXES[-1])
    return part_text(reached.value / scale, reached.end / scale, unit)


def _millions(samples: int) -> str:
    return f"{samples / 1e6:.1f} million" if samples >= 1e6 else f"{samples:,}"


def limit_text(at: str, needed: int | None, max_seconds: float) -> str:
    whole = "How long the whole run takes is unknown." if needed is None else f"The whole run needs {about_text(needed)}."
    return f"The {limit_name(max_seconds)} ended it{at}. {whole}"


def invalid_text(error: ValueError) -> str:
    """What is wrong with settings, each time with the name of the field."""
    if not hasattr(error, "errors"):  # Only pydantic's error lists several.
        return str(error)[:MAX_INVALID] or "The settings are invalid."
    found = []
    for item in error.errors()[:3]:
        name = ".".join(str(part) for part in item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        found.append(message if not name or message.startswith(f"{name}:") else f"{name}: {message}")
    return "; ".join(found)[:MAX_INVALID]


def ended_text(code: str, reached: Place | None, seconds: float, max_seconds: float | None = None, *,
               needed_samples: int | None = None, room_samples: int | None = None) -> str:
    """Why a run has no result, for the codes of tracecad.sim.allowance.Ended: STOPPED, LIMIT, MEMORY and DISK."""
    at = f" at {reached_text(reached)}" if reached else ""
    match code:
        case "STOPPED":
            return f"Stopped{at}{',' if at else ''} after {clock_text(seconds)}. There is no result."
        case "LIMIT":
            return limit_text(at, needs_seconds(reached, seconds), max_seconds)
        case "DISK":
            return f"The disk of the server is nearly full, so it was ended{at}."
        case "MEMORY" if needed_samples is not None and room_samples is not None:
            return (f"It would record at least {_millions(needed_samples)} samples, and there is memory for "
                    f"{_millions(room_samples)}. {HELPS}")
        case "MEMORY":
            return f"Its samples filled the memory{at}. {HELPS}"
    raise ValueError(f"unknown end {code}")


def progress_text(run: dict) -> str:
    """One line about an open run, as `answers.described` gives it."""
    if run["state"] == "waiting":
        first = {0: "starts next", 1: "1 run goes first"}.get(run["ahead"], f"{run['ahead']} runs go first")
        return f"{'Paused' if run['started'] else 'Waiting for its turn'}, {first}"
    parts = [f"{'Checking the result' if run['progress'] == 1 else 'Simulating'} {clock_text(run['seconds'])}"]
    if run["progress"] is not None:
        parts.append(f"{run['progress']:.0%}")
    if run["needs_seconds"] is not None:
        parts.append(f"{about_text(run['needs_seconds'])} in all")
    if run["max_seconds"] is not None:
        parts.append(f"limit {minutes_text(run['max_seconds'])}")
    return ", ".join(parts)
