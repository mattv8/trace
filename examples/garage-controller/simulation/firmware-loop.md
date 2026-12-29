# Firmware in closed loop with the board

This page runs real ESP32 firmware against the garage controller's circuit until both agree on every event. It uses the
[closed loop of firmware and circuit](../../../docs/firmware-coupling.md), and that guide explains how to read a verdict.

`tracecad.circuits.garage.coupling` closes the same loop with the deck of the garage example. `couple_garage` verifies it at every
corner. `run_coupled` closes it once and reports it on a grid of times, as `trace.garage-coupling/2`. Reports from before had
no `schema` and came from a loop with one step of delay. These fields differ:

| Field | Before | Now |
|---|---|---|
| `events` | A pad's change, seen by the circuit up to one step later | The exact time of each change. A state that the emulator cannot give is listed as `X`, `Z0` or `Z1`, no longer as released. |
| `samples` | At most 16 steps. A dip between two of them made the result inconclusive. | At most 10,000 times, each with the state at that time. The grid has no influence on the events. |
| `limitations` | The error of the sampling | What nobody can vouch for, with its time, and when the chip is assumed to keep working below its range |

`power`, `reset`, the command on GPIO27 and the contact on GPIO32 mean what they did: they show the circuit and the fixture,
also while the chip is off.

A run of `couple_garage` that lasts longer than 4.5 s gets longer solver steps, so that a solution stays short.
`estimates.shortest_seen_s` says how short a pulse still shows.

The adapter's checks list all their `lengths`, as described for
[adapters with checks of their own](../../../docs/firmware-coupling.md#adapters-with-checks-of-their-own). The built-in garage circuit
sets its own [step maxima](../../../docs/firmware-coupling.md#how-much-finer-was-the-second-solve) directly and uses its deck's tolerance.
Its solver starts with uncharged storage and reports
[its first point](../../../docs/firmware-coupling.md#did-the-samples-cover-the-run) after the initial integration step.

## Build the guests

Run everything below from the checkout root with `uv`, PlatformIO 6.1.18, Docker and
native ngspice, after building the [pinned emulator image](../../../docs/esp32-lab.md#the-emulator-image)
for your platform. To match the Linux amd64 campaign settings, put ngspice 47 on
`PATH` for these recipes.

```sh
pio run -d firmware/esp32_guest/lab_diagnostic -e lab-diagnostic
pio run -d firmware/esp32_guest/lab_controller -e lab-controller
mkdir -m 700 -p replay-work
```

The [PlatformIO projects](../../../firmware/esp32_guest/README.md) pin Espressif32 6.12.0,
and the [request-pin controller build](../../../firmware/esp32_guest/lab_controller/README.md)
downloads and SHA-256-checks
[`src/boot_health.h`](https://github.com/mattv8/garage-door-opener/blob/25a914677e80ea7dbf87eb57dd820128aa368d0e/src/boot_health.h),
[`src/control/pulse_state.h`](https://github.com/mattv8/garage-door-opener/blob/25a914677e80ea7dbf87eb57dd820128aa368d0e/src/control/pulse_state.h),
[`src/control/relay_controller.cpp`](https://github.com/mattv8/garage-door-opener/blob/25a914677e80ea7dbf87eb57dd820128aa368d0e/src/control/relay_controller.cpp)
and [`src/control/relay_controller.h`](https://github.com/mattv8/garage-door-opener/blob/25a914677e80ea7dbf87eb57dd820128aa368d0e/src/control/relay_controller.h)
at `25a914677e80ea7dbf87eb57dd820128aa368d0e`. Setting `TRACE_CONTROLLER_SOURCE` to a
local checkout of that commit skips only that four-file download (PlatformIO still
fetches `espressif32@6.12.0` and its toolchain packages unless your PlatformIO cache
already holds them). Use `lab-diagnostic` for contact feedback because it waits on
GPIO32, and `lab-controller` for watchdog, supply loss and the garage pair; the
`native-rmt` application from the [pulse and fault acceptance guide](../firmware/README.md#the-fixture-build)
is a separate build.

Compare your assembled 4 MiB flash images against the recorded Linux amd64 fixtures before
claiming an exact binary replay. The [guests of the general recipes](../../../docs/firmware-replay.md#build-the-guests)
explain why a rebuild can differ and what to report if a digest prints `local-rebuild`.

```sh
uv run --frozen python - <<'PY'
import hashlib
from pathlib import Path
from tracecad.sim.firmware.esp32 import assemble_flash

RECORDED = {
    ("lab_diagnostic", "lab-diagnostic", "esp32-mini-1-n4"):
        "00c92b52a1c88a4ac395a1d354e58ed19bc177870615ccc57e41a67e231ccb2c",
    ("lab_controller", "lab-controller", "esp32-mini-1-n4"):
        "4edace2cc8ba9ad4830001cb3ab24a0350fef9ed12ceb4d5cb1ef12785575b98",
}
for (project, env, target), expected in RECORDED.items():
    build = Path("firmware/esp32_guest") / project / ".pio/build" / env
    actual = hashlib.sha256(assemble_flash(build, target)).hexdigest()
    kind = "exact-guest-match" if actual == expected else "local-rebuild"
    print(f"{env}: {actual} ({kind})")
PY
```

## Run the diagnostic guest from Python

This local Python example needs ngspice, the trusted local emulator image
and an assembled flash for the [diagnostic guest](../../../firmware/esp32_guest/lab_diagnostic/).
Supply `root` as a private working directory (`Path`) and `flash` as the
complete flash bytes for the target.

```python
from tracecad.circuits.garage.coupling import run_coupled
from tracecad.cli import example
from tracecad.sim.firmware.esp32 import qemu_adapter

guest = qemu_adapter(root, "trace-emulator:local", flash,
                     target="esp32-mini-1-n4", inputs={27, 32}, outputs={25})
report = run_coupled(example("garage-controller"), {"scenario": "door"}, guest,
                     duration_s=6, step_s=1, command_s=4)
print(report["events"], report["samples"], report["limitations"])
```

In this fixture, GPIO27 requests a pulse and GPIO32 reports whether the
simulated door contact conducts. Look for GPIO25 to rise after the command
and fall after feedback. **The garage board instead uses GPIO25, 27 and 32
as door, light and lock outputs.** For that mapping omit `command_s`, set
`inputs=set()` and `outputs={25, 27, 32}`, and use compatible firmware.

The guest and the nominal circuit run again with complete histories until both
agree on every event. The feedback has no sampling step and no added delay:
`step_s` only sets the times in `samples`. A run lasts at most 60 s.

For all three corners, supply interruptions and a verified error, use
`couple_garage` from the same module. For any other circuit, or to read such a
result, see [firmware in closed loop with a circuit](../../../docs/firmware-coupling.md).

## Run the built-in circuit

Save this block as `replay_garage.py` in the checkout root. The diagnostic waits for
GPIO27 to rise at 2.5 s and reads the door contact back on GPIO32 (so only GPIO25
drives a relay), whereas the request-pin controller reads GPIO34 and drives all three
relay pads. The `watchdog` case stalls the PRO core at 3.1 s so the hardware watchdog
chooses the reset time, and `loss` cuts the 20 V accessory supply from 3.1 to 3.6 s
with 1 µs ramps while USB stays off (`scenario: "door"`).

```python
import json
import sys
from pathlib import Path

from tracecad.circuits.garage.coupling import couple_garage
from tracecad.cli import example
from tracecad.sim.firmware.esp32 import assemble_flash, qemu_adapter

TARGET = "esp32-mini-1-n4"
IMAGE = "trace-emulator:local"
WORK = Path("replay-work").resolve()
SETTINGS = {"scenario": "door"}
RELAY_PINS = {25, 27, 32}
EDGE_S = 1e-6
REQUEST_WIDTH_S = 0.1
PAIR_INPUTS = {34: [(0.0, 0), (2.8, 1), (2.9, 0)]}


def flash(project: str, environment: str) -> bytes:
    build = Path("firmware/esp32_guest") / project / ".pio/build" / environment
    return assemble_flash(build, TARGET)


def save_report(name: str, report: dict) -> None:
    Path(f"{name}-report.json").write_text(json.dumps(report, indent=1) + "\n")


def request_steps(*starts: float) -> dict:
    steps = [(0.0, 0)]
    for start in starts:
        steps.extend([(start, 1), (start + REQUEST_WIDTH_S, 0)])
    return {34: steps}


def run_case(case: str, corner: str) -> None:
    design = example("garage-controller")
    if case == "feedback":
        guest = qemu_adapter(WORK, IMAGE, flash("lab_diagnostic", "lab-diagnostic"),
                             target=TARGET, inputs={27, 32}, outputs={25})
        report = couple_garage(
            design, SETTINGS, guest, horizon_s=3.0, corners=[corner],
            inputs={27: [(0.0, 0), (2.5, 1)]}, feedback={32: "door"}, budget={"solvers": 2},
        )
    else:
        fault = "t=3100000000:stall=pro" if case == "watchdog" else None
        guest = qemu_adapter(WORK, IMAGE, flash("lab_controller", "lab-controller"),
                             target=TARGET, inputs={34}, outputs=RELAY_PINS, prior_run_s=1.5, fault=fault)
        if case == "watchdog":
            report = couple_garage(
                design, SETTINGS, guest, horizon_s=12.0, corners=[corner],
                inputs=request_steps(3.0, 11.4), fault=fault, budget={"solvers": 2, "variants": 1024},
            )
        elif case == "loss":
            accessory = [(0.0, 0.0), (EDGE_S, 20.0), (3.1, 20.0), (3.1 + EDGE_S, 0.0),
                         (3.6, 0.0), (3.6 + EDGE_S, 20.0), (8.0, 20.0)]
            report = couple_garage(
                design, SETTINGS, guest, horizon_s=7.0, corners=[corner],
                inputs=request_steps(3.0, 6.6), sources={"accessory": accessory},
                budget={"solvers": 4, "variants": 4096},
            )
        elif case == "built-in":
            report = couple_garage(
                design, SETTINGS, guest, horizon_s=3.2, corners=[corner],
                inputs=PAIR_INPUTS, budget={"solvers": 2},
            )
        else:
            raise ValueError(f"Unknown garage case: {case}")
    save_report(f"{case}-{corner}", report)


if __name__ == "__main__":
    case, corner = sys.argv[1:]
    run_case(case, corner)
```

```sh
for corner in nominal low high; do
  uv run --frozen python replay_garage.py feedback "$corner"
  uv run --frozen python replay_garage.py loss "$corner"
done
uv run --frozen python replay_garage.py watchdog nominal
```

Feedback starts from a blank flash, while the controller runs for 1.5 s beforehand so
flash storage is already formatted when the bench powers on (its two-second boot
holdoff still runs inside the window, which is why requests start at 2.8 or 3.0 s).
All cases use a 10 µs allowance and `reltol` of `1e-5` → `1e-6`, with maximum steps of
250 → 62.5 µs for feedback, 400 → 200 µs for watchdog and 250 → 125 µs for loss.
Because the built-in declaration allows up to 1 ms below 3 V before reset, inspect
`outside_range` for the shown history and `assumes` for the bound across alternatives.
Two historical nominal controls use the same `couple_garage` call with a 1,024-variant
budget and 1 µs accessory ramps to `horizon_s + 1`: startup bounce (`lab-controller`,
`horizon_s=4.4`, `request_steps(3.8)` and cuts at `0.35–0.40`, `0.42–0.45` and
`0.70–0.71` s) and production supply loss (the [`mini` production image](../../../docs/esp32-lab.md#build-the-production-firmware)
with `prior_run_s=3.0`, `horizon_s=6.0`, `inputs={}`, `outputs={25, 27, 32}` and a
cut at `2.5–2.9` s).

## Compare the built-in and packaged circuits

Use the same request-pin guest for both halves of this nominal 3.2 s pair, which sends
one request at 2.8 to 2.9 s on accessory power alone. That single pulse differs from
the packaged [lock-command example](README.md)
(an open-loop GPIO32 drive) and from the [native controller test](../../../tests/test_coupling_native.py),
which also sends an ignored startup request at 1.0 s and sets `chips=0`.

```sh
uv run --frozen python replay_garage.py built-in nominal
```

<details>
<summary>Run the packaged half of the pair</summary>

Save the packaged replay as a script. Its guarded entry point lets Python start
the solver workers.

```sh
cat > replay_packaged.py <<'PY'
import os
from types import SimpleNamespace

from loader import load_design, power_bench
from replay_garage import EDGE_S, IMAGE, RELAY_PINS, TARGET, WORK, flash, save_report
from tracecad.circuits.garage.coupling import declaration
from tracecad.sim.firmware.couple import couple
from tracecad.sim.firmware.esp32 import Esp32Firmware, Esp32Guest, check_mapping


def main():
    horizon = 3.2
    step_s = float(os.environ.get("STEP", "2e-4"))
    step_ratio = 2.0 if step_s == 2e-4 else 2.5
    solvers = int(os.environ.get("SOLVERS", "4"))
    design = load_design()
    spec = design["simulation_spec"]
    module = next(part for part in design["components"] if part["ref"] == "U1")
    module["pins"]["9"] = "JIG_REQUEST"
    spec["bindings"]["U1"]["pin_map"]["pad9"] = "9"
    bench = power_bench("closed-loop", [[0.0, 0.0], [EDGE_S, 20.0], [horizon, 20.0]],
                        [[0.0, 0.0], [horizon, 0.0]])
    bench.update(duration_s=horizon, step_s=step_s, solver={"reltol": 1e-5})
    bench["sources"] = [source for source in bench["sources"] if not source["id"].startswith("gpio-")]
    bench["sources"].append({
        "id": "request", "net": "JIG_REQUEST", "kind": "pwl", "value": 0.0, "resistance_ohm": 1000.0,
        "points": [[0.0, 0.0], [2.8, 0.0], [2.8 + EDGE_S, 3.3], [2.9, 3.3], [2.9 + EDGE_S, 0.0], [horizon, 0.0]],
    })
    bench["loads"] = [load for load in bench["loads"] if load["net"] != "3V3"]
    bench["loads"].append({"net": "3V3", "current": {"kind": "dc", "value": 0.1 + 0.0095, "knee_v": 2.0}})
    variations = {**bench["corners"][0]["variations"], "C24": {"derating": 7e-7 / 1e-6}, "L1": {"esr_ohm": 0.165}}
    bench["corners"] = [{"id": "nominal", "variations": variations}]
    probes = {"door-contact", "light-contact", "lock-contact"}
    bench["probes"] = [probe for probe in bench["probes"] if probe["id"] in probes]
    bench["assertions"] = [
        {"id": "one-press", "requirement": "relay-contact", "probe": "door-contact", "metric": "pulse_count",
         "threshold": 0.005, "minimum": 1, "maximum": 1},
        {"id": "press-length", "requirement": "relay-contact", "probe": "door-contact", "metric": "longest_above",
         "threshold": 0.005, "minimum": 0.245, "maximum": 0.255},
        *({"id": f"{name}-idle", "requirement": "relay-idle", "probe": f"{name}-contact",
           "metric": "peak_abs", "maximum": 1e-6} for name in ("light", "lock")),
    ]
    spec["testbenches"] = [bench]
    directions = SimpleNamespace(target=TARGET, inputs={34}, outputs=RELAY_PINS)
    chip = declaration(directions, {"gpio_r": 25.0}, bench="closed-loop", prior_run_s=1.5,
                       step_ratio=step_ratio, budget={"solvers": solvers})
    chip["supply"]["ground_pad"] = "1"
    chip["ignored"] = [pin for pin in chip["ignored"] if pin["gpio"] != 0]
    chip["pins"].append({"gpio": 0, "pad": "21", "strap": "1", "pull_ohm": 45_000.0, "input": {
        "low": {"supply_fraction": 0.25}, "high": {"supply_fraction": 0.75},
        "rising": {"supply_fraction": 0.5}, "falling": {"supply_fraction": 0.5},
    }})
    spec["couplings"] = [chip]
    check_mapping(design, chip)
    firmware = Esp32Firmware(flash("lab_controller", "lab-controller"), TARGET,
                             image=IMAGE, work=WORK, prior_run_s=1.5)
    save_report("packaged-nominal", couple(design, Esp32Guest(firmware, chip, horizon)))


if __name__ == "__main__":
    main()
PY
STEP=2e-4 PYTHONPATH=.:examples/garage-controller/simulation uv run --frozen python replay_packaged.py
```

</details>

The packaged bench drives pad 9 through a 1 kΩ jig with 1 µs edges and declares the
board's GPIO0 boot strap on pad 21, whereas the built-in fixture applies the GPIO34
step directly. Both use `reltol` of `1e-5` → `1e-6` and a 10 µs allowance, with
250 → 62.5 µs steps on the built-in half. On the packaged half, `STEP=2e-4` selects
the `200 → 100 µs` override (`step_ratio=2.0`) that closed once on `5f2db63`
(ngspice 47, nominal corner, all four checks passing, 4.43 ms `press-length` margin)
after the per-solve limit was raised from 20 s to 120 s for coupled runs only; checks,
the 16 MiB raw limit and the 100,000-point limit are unchanged. The same run also
closed on the release solver, ngspice 45.2 on Linux x86-64, at `e83fb3b`, with the
same checks and margin. A later release run, with the multiplexer's ramp capacitor
grounded, closed in 2,497 solves; only the press length changed, by 9.9 ps. Under the
earlier 20 s limit on `0f8836b`, `STEP=1e-4` failed on the first solve (`5344b5`, ngspice 45.2) and
`STEP=2e-4` was inconclusive in the 100 µs finer loop (`6f4cd2`, ngspice 47). Setting
`STEP=1e-4` selects the declared `100 → 53.333… µs` pair (requested ratio 2.5, capped
by the 60,000-step limit), which has not been repeated under the 120 s limit: scaling
linearly from the measured 10.42 MiB (38,795 points) at 100 µs estimates about
19.5 MiB at 53.3 µs, above the unchanged 16 MiB limit. Compare the underlying histories
first: `guest` (`image_sha256`, `prior_run_s`, `flash_sha256` and `engine`), `inputs`
on `enable`, `detector` and `gpio34`, `outputs` (`drive` and `pull` at `at_ns`) on
GPIOs 25, 27 and 32, and `resets` (`origin`, `cause` and `at_ns`). Then evaluate each
report's `checks` under its own assertion rules, because the two halves do not run the
same check definitions (and matching guest requests do not guarantee matching circuit
responses): the packaged bench checks `door-contact` `pulse_count` (`one-press`, `1`
above `5 mA`) and `longest_above` (`press-length`, `0.245` to `0.255 s` above `5 mA`)
plus `peak_abs` `<= 1 µA` on `light-contact` and `lock-contact` (`light-idle`,
`lock-idle`), whereas the built-in adapter checks `door contact follows its pad`,
`light contact follows its pad` and `lock contact follows its pad` against the
AQY212S switching windows and records any closures in `closures_s`.

## Losing power during a door command

Cut the built-in garage circuit's 20 V supply from 3.1 to 3.6 s during a door command. The replay
uses release ngspice 45.2, a budget of 4,096 variants and the real
[request-pin controller](../../../firmware/esp32_guest/lab_controller/README.md) in the emulator.
It covers neither the production image nor a physical board.

| Corner | Timing code used | Verdict | Report SHA-256 prefix |
|---|---|---|---|
| Nominal | `a326964`, with the finer-loop and replay-order fixes only | `closed`; all three checks passed in 1,607 variants and 1,657 solver runs | `d8027477` |
| Low | `a326964`, with the finer-loop and replay-order fixes only | `inconclusive`; all three checks were `unknown`. The report warns that the detector may see other edges with the finer output timing. | `90a4650b` |
| High | `d8578db`, with both timing fixes | `closed`; all three checks passed in 1,033 variants | `4bcb0b27` |

Both passing verdicts [assume the chip keeps working below 3 V](../../../docs/firmware-coupling.md#what-a-verdict-assumes) until reset.
Across the alternatives, the nominal report assumes operation down to 2.763 V and for up to 366 µs;
the high report assumes operation down to 2.687 V and for up to 582 µs. The high report warns that
the emulator would not notice a flash command below the flash's 2.7 V operating limit.

Before the timing fixes, the earlier ngspice 45.2 replay was `inconclusive` at nominal. Trace
left the checks unknown because the detector and reset were 20.6 µs apart and the estimated
uncertainty was 21.1 µs. Trace only tries both orders
within 20 µs for this bench. The remaining shift in the finer loop was 281 ns; at the achieved
step ratio of 2 it added 1.124 µs to the two-event allowance. One more round with the fix
cleared that particular doubt.

At low, a third nearby transition used to make Trace lose the selected detector/reset order during
replay. The follow-up at `a326964` found that replaying the same waveform while retaining the
selected order removed the reported difference in detector edges. It did not settle the three
transitions: with the finer output times the raw detector crossings were 17.1 µs before switch-off
and 19.9 µs after. Each time was known to 10 µs, so both falls could reach the running chip.

**Earlier comparison with ngspice 47.** The nominal corner closed. The interruption cut the
first door contact closure short at 101 ms. After the reboot, a new request at 6.6 s closed it for 250 ms. The light and lock
contacts stayed open. All three checks passed. The low corner was inconclusive and the high corner closed on that build.

The earlier nominal verdict [assumes the chip keeps working below 3 V](../../../docs/firmware-coupling.md#what-a-verdict-assumes) until reset. In the history shown,
`outside_range` spans 316 µs, down to 2.796 V. Across the alternatives, `assumes` covers up to 366 µs and down to
2.763 V. Neither the simulation nor the emulator establishes how a physical chip behaves there.

The declared 10 µs tolerance allows for unseen error. The estimated error of an **absolute** time (`known_to_s`)
is 17.1 µs after including the finer loop's shift and the remaining differences. The checks ask whether each contact
follows its pad. Moving both together leaves that delay unchanged. The closest door timing limit in the history shown
was 323 µs away. All 1,607 variants agreed on the checks and resets, even when individual events differed.

Each boot leaves some relay pad states unknown. An earlier attempt had only six of the default
1,024 variants left when the next set needed 144. Its three checks were `unknown` and the run was
`inconclusive`. The archived
ngspice 47 comparison used 4,096 variants with the same 10 µs tolerance.

That comparison used the `lab-controller` application (`firmware.bin` SHA-256 prefix `ee54c72be241`,
Trace fixture `130dc6c`) and the [pinned controller source](#build-the-guests).
Its initial 4 MiB flash image was `4edace2cc8ba`;
the flash after the 1.5 s prior run was `eb1ee4e0d09f`.
The separate emulator tests used `native-rmt` (`e286ae185f92`, Trace fixture `6807ebf`) from the same controller
source. With the recorded pad history, the built-in circuit generated identical decks at both steps on the run's
frozen source (`1143299`) and on `5b98dcb`, before the solver added stops to locate events. The historical
report did not retain every time axis. Matching these decks cannot establish coverage; the verdict needs fresh verification.

Two other nominal scenarios were documented as `inconclusive` in `2228888` and were not repeated here: a loss of supply with
the production image, and a supply that bounces at the start. If all three relay pads were high in the last 0.3 ms
before the reset, the rail would fall faster, and the chip's own
brown-out detector would act 7 to 10 µs before the supervisor's reset. The tolerance of 10 µs cannot order these two, and the
[test with all outputs low and high](../../../docs/firmware-coupling.md#what-closed-covers) may leave nothing open.

## Read the reports

Start with [how to check a report](../../../docs/firmware-replay.md#check-the-reports). The Python calls exit
zero even when a report is `inconclusive` or a check fails. The budgets are those of the general
recipes, except for the 4,096 variants of `loss`.

The built-in garage adapter sets `margin_s` to `math.inf` when a timed contact check
has no `lengths`, so Python's default JSON writer emits `Infinity` on idle light and
lock checks, which strict JSON parsers reject. Keep the raw file intact for digest
checks; if a tool requires strict JSON, replace `Infinity` with `null` only on checks
where both `lengths` and `closures_s` are empty, serialize with `allow_nan=False`, and
read the check's `status` separately because empty lists mean there was no closure to
time.
