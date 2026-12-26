"""Pure-Python unit tests for the per-corner exact deck store in garage.py (zero ngspice launches)."""

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Barrier, Lock

import pytest

from tracecad import lab_garage
from tracecad.cli import example
from tracecad.lab_garage import GarageSettings
from tracecad.sim.firmware import garage
from tracecad.sim.firmware.history import ENABLE, GuestRun, PadChange
from tracecad.sim.firmware.locate import SolverFailure
from tracecad.sim.firmware.variants import NOMINAL, REFINED
from tracecad.sim.firmware.verify import Verification

RELAYS = frozenset({25, 27, 32})
SETTINGS = {"scenario": "door"}
_PWL_NUMBERS = re.compile(r"PWL\(([^)]+)\)")
_TRAN_STEP = re.compile(r"(?m)^tran\s+\S+\s+\S+\s+0\s+(\S+)\s+uic$")


@dataclass
class _FakeStat:
    st_dev: int = 17
    st_ino: int = 4242
    st_size: int = 987654
    st_mtime_ns: int = 1_700_000_000_000_000_000
    st_ctime_ns: int = 1_700_000_000_000_000_000


@dataclass
class _StandInFirmware:
    """Deterministic firmware stand-in for pure-Python couple_garage verification."""

    behave: object
    inputs: frozenset[int] = frozenset()
    outputs: frozenset[int] = RELAYS
    boot_ns: int = 35_000_000
    target: str = "esp32-mini-1-n4"
    image_sha256: str = "c" * 64

    def guest(self, coupling: dict, horizon_s: float) -> "_StandInFirmware":
        self.horizon_ns = round(horizon_s * 1e9)
        self.idle = GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(self.inputs | self.outputs)))
        return self

    def run(self, inputs: tuple) -> GuestRun:
        pads = list(self.idle.pads)
        enables = [event for event in inputs if event.channel == ENABLE]
        ends = [event.at_ns for event in enables[1:]] + [self.horizon_ns]
        for event, end_ns in zip(enables, ends, strict=True):
            if not event.value:
                if event.at_ns:
                    pads += [PadChange(event.at_ns, gpio, "Z", "N") for gpio in sorted(self.outputs)]
                continue
            boot_ns = event.at_ns + self.boot_ns
            changes = [PadChange(boot_ns, gpio, "0", "N") for gpio in sorted(self.outputs)]
            changes += self.behave([item for item in inputs if item.at_ns <= end_ns], boot_ns)
            pads += [change for change in changes if change.at_ns < end_ns]
        return GuestRun(tuple(sorted(pads, key=lambda change: change.at_ns)))

    def doubts(self, inputs: tuple, observation: object) -> list:
        return []


def _primary_solution(values: dict[str, list[float]], method: str | None = None) -> lab_garage._Solution:
    solution = lab_garage._Solution(values)
    solution.method = lab_garage._INTEGRATION[0] if method is None else method
    return solution


@pytest.fixture(autouse=True)
def _forbid_ngspice_subprocess(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("real ngspice subprocesses must never launch in pure-Python tests")

    monkeypatch.setattr(lab_garage.subprocess, "run", forbidden)


def _parse_hi_segments(deck: str, channel: str, stop: float) -> list[tuple[float, float, int]]:
    """Extract piecewise-constant high-drive intervals (start_s, end_s, level) from Vhi_<channel>."""
    match = re.search(rf"(?m)^Vhi_{channel}\s+hi_{channel}\s+0\s+(.+)$", deck)
    if not match:
        return [(0.0, stop, 0)]
    spec = match.group(1).strip()
    if spec in ("0", "1"):
        return [(0.0, stop, int(spec))]
    pwl = _PWL_NUMBERS.search(spec)
    assert pwl is not None
    tokens = [float(token) for token in pwl.group(1).split()]
    points = list(zip(tokens[0::2], tokens[1::2], strict=True))
    transitions: list[tuple[float, int]] = [(0.0, round(points[0][1]))]
    for moment, raw_level in points[1:]:
        level = round(raw_level)
        if level != transitions[-1][1]:
            transitions.append((moment, level))
    ends = [moment for moment, _ in transitions[1:]] + [stop]
    return [
        (max(0.0, start), min(stop, end), level)
        for (start, level), end in zip(transitions, ends, strict=True)
        if start < stop and end > 0.0
    ]


def _contact_current(times: list[float], segments: list[tuple[float, float, int]], full_a: float) -> list[float]:
    """Closed-form 1-pole optomos phase response sampled at `times`."""
    on_tau_s, off_tau_s = 1.8e-3, 3e-4
    checkpoints: list[tuple[float, float, float, int]] = []
    phase = 0.0
    for start_s, end_s, level in segments:
        active = 1 if level == 1 and end_s > 0.002 else 0
        if active and start_s < 0.002:
            checkpoints.append((start_s, 0.002, phase, 0))
            phase *= math.exp(-(0.002 - start_s) / off_tau_s)
            start_s = 0.002
        checkpoints.append((start_s, end_s, phase, active))
        dt = end_s - start_s
        phase = 1.0 - (1.0 - phase) * math.exp(-dt / on_tau_s) if active else phase * math.exp(-dt / off_tau_s)

    currents: list[float] = []
    cursor = 0
    for moment in times:
        while cursor + 1 < len(checkpoints) and moment > checkpoints[cursor][1]:
            cursor += 1
        start_s, _, phase_0, active = checkpoints[cursor]
        dt = max(0.0, moment - start_s)
        ph = 1.0 - (1.0 - phase_0) * math.exp(-dt / on_tau_s) if active else phase_0 * math.exp(-dt / off_tau_s)
        currents.append(full_a * 0.5 * (1.0 + math.tanh(20.0 * (ph - 0.5))))
    return currents


def _synthetic_deck_solve(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
    """Deterministic pure-Python stand-in for lab_garage.solve without spawning ngspice."""
    assert timeout > 0
    tran = _TRAN_STEP.search(deck)
    assert tran is not None
    max_step = float(tran.group(1))
    steps = math.ceil(stop / max_step)
    points = {0.0, stop, *(min(index * max_step, stop) for index in range(1, steps + 1))}
    for pwl in _PWL_NUMBERS.finditer(deck):
        tokens = [float(token) for token in pwl.group(1).split()]
        for moment in tokens[0::2]:
            if 0.0 <= moment <= stop:
                points.add(moment)
    times = sorted(points)
    rail = [0.0 if t <= 0.0 else min(3.3, 3.3 * (t / 0.002)) for t in times]
    # Spend ~5.7 ms crossing EN [0.6 V, 2.475 V] so ChipBoundary opens Switching("enable", "rising").
    enable = [0.0 if t <= 0.02 else min(3.3, 3.3 * ((t - 0.02) / 0.01)) for t in times]
    # Nominal/corner closed threshold is ~0.005 A; 0.01 A represents a closed fixture loop.
    full_a = 0.01
    data: dict[str, list[float]] = {"time": times, "v(3V3)": rail, "v(EN)": enable}
    for channel in ("door", "light", "lock"):
        segments = _parse_hi_segments(deck, channel, stop)
        data[f"i(Vloop_{channel})"] = _contact_current(times, segments, full_a)
    return data


def test_decks_preserves_signed_zero_and_defensive_copies():
    store = garage._Decks()
    identity = ("solver", 1)
    source = _primary_solution(
        {
            "time": [0.0, 0.5, 1.0],
            "v(3V3)": [-0.0, 0.0, math.pi],
            "v(EN)": [5e-324, -1e-300, 1e300],
        }
    )
    store.remember(identity, "deck-a", source)
    source["v(3V3)"][0] = 99.0

    first = store.find(identity, "deck-a")
    assert first is not None
    assert list(first) == ["time", "v(3V3)", "v(EN)"]
    assert math.copysign(1.0, first["v(3V3)"][0]) == -1.0
    assert math.copysign(1.0, first["v(3V3)"][1]) == 1.0
    assert first["v(3V3)"][2] == math.pi
    assert first["v(EN)"] == [5e-324, -1e-300, 1e300]

    first["v(3V3)"].append(123.0)
    first["v(3V3)"][0] = 42.0
    second = store.find(identity, "deck-a")
    assert second is not None
    assert len(second["v(3V3)"]) == 3
    assert math.copysign(1.0, second["v(3V3)"][0]) == -1.0


def test_decks_enforces_lru_eviction_and_oversized_bypass(monkeypatch):
    # Each entry below is 6 bytes of UTF-8 deck + 8 * 4 floats = 38 bytes; budget holds at most 2 entries (76 bytes).
    monkeypatch.setattr(garage, "_CACHE_BYTES", 80)
    store = garage._Decks()
    identity = ("solver", 1)

    def payload(tag: float) -> lab_garage._Solution:
        return _primary_solution({"time": [0.0, 1.0], "v(3V3)": [tag, -0.0]})

    store.remember(identity, "deck-a", payload(1.0))
    store.remember(identity, "deck-b", payload(2.0))
    assert store._bytes == 76

    # Duplicate remember must not double-count or evict.
    store.remember(identity, "deck-a", payload(1.0))
    assert store._bytes == 76

    # Touch deck-a so deck-b becomes least-recently-used.
    assert store.find(identity, "deck-a") is not None
    store.remember(identity, "deck-c", payload(3.0))
    assert store._bytes == 76
    assert store.find(identity, "deck-b") is None
    assert store.find(identity, "deck-a") is not None
    assert store.find(identity, "deck-c") is not None

    # Oversized entry (> 80 bytes) bypasses cleanly without evicting deck-a or deck-c.
    oversized = _primary_solution({"time": [float(i) for i in range(12)]})
    store.remember(identity, "deck-huge", oversized)
    assert store._bytes == 76
    assert store.find(identity, "deck-huge") is None
    assert store.find(identity, "deck-a") is not None
    assert store.find(identity, "deck-c") is not None


def test_decks_handles_contended_concurrent_reads_and_writes(monkeypatch):
    monkeypatch.setattr(garage, "_CACHE_BYTES", 4096)
    store = garage._Decks()
    identity = ("solver", 7)
    workers = 8
    ops_per_worker = 150
    barrier = Barrier(workers, timeout=5.0)

    def expected_vector(slot: int) -> list[float]:
        return [-0.0, 0.0, float(slot), float(slot) + 0.25, -float(slot) - 0.5]

    def worker(thread_id: int) -> int:
        barrier.wait()
        hits = 0
        for step in range(ops_per_worker):
            slot = (thread_id * 7 + step) % 48
            deck = f"deck-{slot:03d}-" + ("x" * 64)
            want = expected_vector(slot)
            if (step + thread_id) % 2 == 0:
                store.remember(identity, deck, _primary_solution({"time": [0.0, 1.0, 2.0, 3.0, 4.0], "v(3V3)": want}))
            found = store.find(identity, deck)
            if found is not None:
                hits += 1
                assert found["v(3V3)"] == want
                assert math.copysign(1.0, found["v(3V3)"][0]) == -1.0
                assert math.copysign(1.0, found["v(3V3)"][1]) == 1.0
                found["v(3V3)"][0] = 777.0
            assert 0 <= store._bytes <= 4096
        return hits

    with ThreadPoolExecutor(workers) as pool:
        totals = [*pool.map(worker, range(workers))]
    assert sum(totals) > 0
    assert 0 < store._bytes <= 4096
    assert store._bytes == sum(size for size, _ in store._known.values())


def test_fallback_integration_method_is_tagged_and_never_cached(monkeypatch):
    calls = 0

    def fallback_only(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        nonlocal calls
        calls += 1
        if lab_garage._INTEGRATION[1] not in deck:
            raise lab_garage.LabUnavailable("primary gear stalled")
        return _synthetic_deck_solve(deck, stop, timeout)

    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: None)
    monkeypatch.setattr(lab_garage, "solve", fallback_only)

    raw = garage._solved(f".options {lab_garage._INTEGRATION[0]}\ntran 1e-5 0.04 0 5e-4 uic\nPWL(0 0 0.04 0)\n", 0.04)
    assert isinstance(raw, lab_garage._Solution)
    assert raw.method == lab_garage._INTEGRATION[1]

    design, firmware = example("garage-controller"), _StandInFirmware(lambda inputs, boot_ns: [])
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.04, step_s=5e-4)
    coupling = garage.declaration(firmware, lab_garage._parameters(design, fixture.settings, "nominal"), tolerance_s=1e-4)
    run = GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(RELAYS)))

    base = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    base.solve(run, ())
    assert base._decks is not None
    assert base._decks._bytes == 0

    calls_before_follower = calls
    follower = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    follower.follow(base)
    assert follower._can_read_decks is True
    follower.solve(run, ())
    assert calls > calls_before_follower
    assert base._decks._bytes == 0

    def always_fail(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        raise lab_garage.LabUnavailable("all methods failed")

    monkeypatch.setattr(lab_garage, "solve", always_fail)
    with pytest.raises(SolverFailure, match="all methods failed"):
        garage._solved(f".options {lab_garage._INTEGRATION[0]}\n", 0.04)


def test_solver_identity_pins_executable_stat_monkeypatches_and_mid_solve_drift(monkeypatch):
    # Unpatched + missing ngspice -> None.
    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: None)
    assert garage._solver_identity() is None

    # Monkeypatched garage._solved alone (with default lab_garage.solve) -> (id(_solved), id(solve), None).
    def custom_garage_solved(deck: str, end_s: float) -> dict[str, list[float]]:
        return _primary_solution(_synthetic_deck_solve(deck, end_s))

    with monkeypatch.context() as subpatch:
        subpatch.setattr(garage, "_solved", custom_garage_solved)
        assert garage._solver_identity() == (id(custom_garage_solved), id(lab_garage.solve), None)

    # Monkeypatched lab_garage.solve without ngspice installed -> (id(_solved), id(solve), None).
    def custom_solve_one(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        return _synthetic_deck_solve(deck, stop, timeout)

    def custom_solve_two(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        return _synthetic_deck_solve(deck, stop, timeout)

    monkeypatch.setattr(lab_garage, "solve", custom_solve_one)
    patched_id = garage._solver_identity()
    assert patched_id == (id(garage._solved), id(custom_solve_one), None)

    monkeypatch.setattr(lab_garage, "solve", custom_solve_two)
    assert garage._solver_identity() == (id(garage._solved), id(custom_solve_two), None)
    assert garage._solver_identity() != patched_id

    # Executable present + os.stat succeeds -> full 8-tuple; stat mutation invalidates lookup; OSError -> None.
    real_stat = os.stat
    ngspice_path = "/opt/ngspice/bin/ngspice"
    stat_box: list[_FakeStat | None] = [_FakeStat()]

    def fake_stat(path, *args, **kwargs):
        if path == ngspice_path:
            current = stat_box[0]
            if current is None:
                raise OSError("binary vanished")
            return current
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: ngspice_path)
    monkeypatch.setattr(os, "stat", fake_stat)
    id_before = garage._solver_identity()
    assert id_before == (
        id(garage._solved),
        id(custom_solve_two),
        ngspice_path,
        17,
        4242,
        987654,
        1_700_000_000_000_000_000,
        1_700_000_000_000_000_000,
    )

    store = garage._Decks()
    store.remember(id_before, "deck-stat", _primary_solution({"time": [0.0, 1.0]}))
    assert store.find(garage._solver_identity(), "deck-stat") == {"time": [0.0, 1.0]}

    stat_box[0] = _FakeStat(st_mtime_ns=1_700_000_000_000_000_001)
    assert store.find(garage._solver_identity(), "deck-stat") is None

    stat_box[0] = _FakeStat(st_size=987655)
    assert store.find(garage._solver_identity(), "deck-stat") is None

    stat_box[0] = None
    assert garage._solver_identity() is None

    # Mid-solve binary replacement refuses to publish into _decks.
    stat_box[0] = _FakeStat(st_mtime_ns=100)

    def drift_during_solve(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        stat_box[0] = _FakeStat(st_mtime_ns=200)
        return _synthetic_deck_solve(deck, stop, timeout)

    monkeypatch.setattr(lab_garage, "solve", drift_during_solve)
    design, firmware = example("garage-controller"), _StandInFirmware(lambda inputs, boot_ns: [])
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.04, step_s=5e-4)
    coupling = garage.declaration(firmware, lab_garage._parameters(design, fixture.settings, "nominal"), tolerance_s=1e-4)
    circuit = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    circuit.solve(GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(RELAYS))), ())
    assert circuit._decks is not None
    assert circuit._decks._bytes == 0


def test_finer_garage_deck_respects_the_tolerance_floor():
    design, firmware = example("garage-controller"), _StandInFirmware(lambda inputs, boot_ns: [])
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.04, step_s=5e-4)
    settings = garage.declaration(firmware, lab_garage._parameters(design, fixture.settings, "nominal"), tolerance_s=1e-4)
    settings["reltol_ratio"] = 1000
    first = garage.GarageCircuit(design, fixture, settings, "nominal", NOMINAL)
    finer = garage.GarageCircuit(design, fixture, settings, "nominal", REFINED)
    pads, _ = first._pads(GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(RELAYS))))
    assert ".options reltol=1e-05 " in first._deck(first._stimulus, pads)
    assert ".options reltol=1e-07 " in finer._deck(finer._stimulus, pads)


def test_garage_circuit_follow_guards_self_refined_and_mismatched_end(monkeypatch):
    calls = 0

    def counted_solve(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
        nonlocal calls
        calls += 1
        return _synthetic_deck_solve(deck, stop, timeout)

    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: None)
    monkeypatch.setattr(lab_garage, "solve", counted_solve)

    design, firmware = example("garage-controller"), _StandInFirmware(lambda inputs, boot_ns: [])
    fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.04, step_s=5e-4)
    coupling = garage.declaration(
        firmware,
        lab_garage._parameters(design, fixture.settings, "nominal"),
        tolerance_s=1e-4,
        step_ratio=2.0,
    )
    run = GuestRun(tuple(PadChange(0, gpio, "Z", "N") for gpio in sorted(RELAYS)))

    # Nominal self-follow keeps _can_read_decks False and resets _decks on each solve() round.
    nominal = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    nominal.solve(run, ())
    first_round_calls = calls
    first_decks = nominal._decks
    assert first_round_calls >= 1
    assert first_decks is not None
    nominal.follow(nominal)
    assert nominal._can_read_decks is False
    nominal.solve(run, ())
    assert calls == 2 * first_round_calls
    assert nominal._decks is not None and nominal._decks is not first_decks

    # Refined follower never inherits or creates _decks.
    finer = garage.GarageCircuit(design, fixture, coupling, "nominal", REFINED)
    finer.follow(nominal)
    assert finer._decks is None
    assert finer._can_read_decks is False
    before_finer = calls
    finer.solve(run, ())
    assert calls > before_finer
    assert finer._decks is None

    # Mismatched _end_s or unsolved follower clears _decks and _can_read_decks even after a valid follow.
    follower = garage.GarageCircuit(design, fixture, coupling, "nominal", NOMINAL)
    follower.follow(nominal)
    assert follower._decks is nominal._decks
    assert follower._can_read_decks is True

    longer_fixture = garage.Fixture(GarageSettings(**SETTINGS).model_dump(), 0.06, step_s=5e-4)
    other_end = garage.GarageCircuit(design, longer_fixture, coupling, "nominal", NOMINAL)
    other_end.follow(nominal)
    assert other_end._decks is None
    assert other_end._can_read_decks is False

    follower.follow(other_end)
    assert follower._decks is None
    assert follower._can_read_decks is False


def test_couple_garage_isolates_evidence_reuses_outcomes_and_matches_across_solvers(monkeypatch):
    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: None)
    design = example("garage-controller")

    def behave(inputs: list, boot_ns: int) -> list[PadChange]:
        # Pre-boot unknown drive on GPIO25, mid-run unknown pull on GPIO27, and a valid door command pulse.
        return [
            PadChange(boot_ns - 100_000, 25, "X", "N"),
            PadChange(90_000_000, 25, "1", "N"),
            PadChange(150_000_000, 27, "Z", "X"),
            PadChange(160_000_000, 25, "0", "N"),
        ]

    def run_campaign(*, solvers: int, cache_bytes: int) -> tuple[dict, dict[str, int], int]:
        phase = ["nominal"]
        phase_calls = {"nominal": 0, "repeat": 0, "fresh": 0, "finer": 0, "refined": 0, "outcomes": 0}
        lock = Lock()
        fresh_seeded = [0]

        orig_repeat = Verification._repeat
        orig_fresh = Verification._fresh
        orig_finer = Verification._finer
        orig_judge_refinement = Verification._judge_refinement

        def tracked_repeat(self: Verification) -> None:
            phase[0] = "repeat"
            orig_repeat(self)

        def tracked_fresh(self: Verification):
            phase[0] = "fresh"
            result = orig_fresh(self)
            decks = self.loops.nominal.circuit.adapter._decks
            fresh_seeded[0] = len(decks._known) if decks is not None else 0
            return result

        def tracked_finer(self: Verification):
            phase[0] = "finer"
            try:
                return orig_finer(self)
            finally:
                phase[0] = "refined"

        def tracked_judge_refinement(self: Verification, finer, fixed_step_s, refined) -> None:
            phase[0] = "outcomes"
            orig_judge_refinement(self, finer, fixed_step_s, refined)

        def tracked_solve(deck: str, stop: float, timeout: float = 120.0) -> dict[str, list[float]]:
            with lock:
                phase_calls[phase[0]] += 1
            return _synthetic_deck_solve(deck, stop, timeout)

        with monkeypatch.context() as patch:
            patch.setattr(garage, "_CACHE_BYTES", cache_bytes)
            patch.setattr(lab_garage, "solve", tracked_solve)
            patch.setattr(Verification, "_repeat", tracked_repeat)
            patch.setattr(Verification, "_fresh", tracked_fresh)
            patch.setattr(Verification, "_finer", tracked_finer)
            patch.setattr(Verification, "_judge_refinement", tracked_judge_refinement)
            report = garage.couple_garage(
                design,
                SETTINGS,
                _StandInFirmware(behave, inputs=frozenset({34})),
                horizon_s=0.22,
                corners=["nominal"],
                inputs={34: [(0.0, 0), (0.12, 1), (0.15, 0)]},
                step_s=5e-4,
                tolerance_s=1e-4,
                step_ratio=2.0,
                shortest_pulse_s=5e-4,
                repeats=2,
                budget={"chips": 4, "solvers": solvers},
            )
        return report, phase_calls, fresh_seeded[0]

    baseline_report, baseline_calls, baseline_seeded = run_campaign(solvers=1, cache_bytes=0)
    (corner,) = baseline_report["corners"]
    assert corner["status"] == "closed", corner["reasons"]
    assert corner["reasons"] == []
    assert corner["checks"][0]["status"] == "pass"
    assert {(row["gpio"], row["what"], row["verified"]) for row in corner["unknown_states"]} == {
        (25, "drive", True),
        (27, "pull", True),
    }
    assert baseline_seeded == 0
    for evidence_phase in ("nominal", "repeat", "fresh", "finer", "refined"):
        assert baseline_calls[evidence_phase] > 0
    assert baseline_calls["outcomes"] > 0

    baseline_json = json.dumps(baseline_report, sort_keys=True)

    for solvers in (1, 2, 4, 8):
        report, calls, seeded = run_campaign(solvers=solvers, cache_bytes=16 * 1024 * 1024)
        # Every evidence & refinement phase performs zero cache reads.
        for evidence_phase in ("nominal", "repeat", "fresh", "finer", "refined"):
            assert calls[evidence_phase] == baseline_calls[evidence_phase], (solvers, evidence_phase)
        # fresh seeds _Decks and outcome phase reuses identical decks.
        assert seeded == calls["fresh"] >= 1
        assert 0 < calls["outcomes"] < baseline_calls["outcomes"]
        # Full report JSON (verdicts, digests, coverage, effort counters, shifts, reasons) is 0-ULP identical.
        assert json.dumps(report, sort_keys=True) == baseline_json


def test_couple_garage_isolates_deck_stores_across_corners(monkeypatch):
    monkeypatch.setattr(lab_garage.shutil, "which", lambda name: None)
    monkeypatch.setattr(lab_garage, "solve", _synthetic_deck_solve)
    design = example("garage-controller")
    stores: dict[str, garage._Decks | None] = {}
    orig_fresh = Verification._fresh

    def capture_fresh(self: Verification):
        result = orig_fresh(self)
        adapter = self.loops.nominal.circuit.adapter
        stores[adapter._corner] = adapter._decks
        return result

    monkeypatch.setattr(Verification, "_fresh", capture_fresh)

    def behave(inputs: list, boot_ns: int) -> list[PadChange]:
        return [PadChange(90_000_000, 25, "1", "N"), PadChange(160_000_000, 25, "0", "N")]

    reports = []
    for solvers in (1, 2, 4):
        stores.clear()
        report = garage.couple_garage(
            design,
            SETTINGS,
            _StandInFirmware(behave),
            horizon_s=0.22,
            corners=["nominal", "low"],
            step_s=5e-4,
            tolerance_s=1e-4,
            step_ratio=2.0,
            shortest_pulse_s=5e-4,
            repeats=2,
            budget={"chips": 2, "solvers": solvers},
        )
        assert set(stores) == {"nominal", "low"}
        assert stores["nominal"] is not None and stores["low"] is not None
        assert stores["nominal"] is not stores["low"]
        assert [row["status"] for row in report["corners"]] == ["closed", "closed"]
        reports.append(json.dumps(report, sort_keys=True))

    assert reports[0] == reports[1] == reports[2]

