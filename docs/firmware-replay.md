# Replay real firmware with Lab circuits

Use these recipes to rerun the [closed-loop](firmware-coupling.md) oscillator, pump
and garage experiments from a clean checkout. They define the inputs and budgets to
rerun; read each new report for its verdict rather than assuming an earlier outcome.

## Build the guests

Run everything below from the checkout root with `uv`, PlatformIO 6.1.18, Docker and
native ngspice, after building the [pinned emulator image](esp32-lab.md#the-emulator-image)
for your platform. To match the Linux amd64 campaign settings, put ngspice 45.2 on
`PATH` for the clocks and the first four pump corners, and switch to ngspice 47 for
`weak-early-reset` and the garage recipes.

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
pio run -d firmware/esp32_guest/lab_oscillator -e lab-oscillator
pio run -d firmware/esp32_guest/lab_oscillator -e lab-pump
pio run -d firmware/esp32_guest/lab_diagnostic -e lab-diagnostic
pio run -d firmware/esp32_guest/lab_controller -e lab-controller
mkdir -m 700 -p replay-work
```

The [PlatformIO projects](../firmware/esp32_guest/README.md) pin Espressif32 6.12.0,
and the [request-pin controller build](../firmware/esp32_guest/lab_controller/README.md)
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
`native-rmt` application from the [pulse and fault acceptance guide](esp32-lab.md#the-fixture-build)
is a separate build.

Neither [`oscillator.json`](../examples/coupling/oscillator.json) nor
[`pump.json`](../examples/coupling/pump.json) (nor the generated inputs below) sets
`image_sha256`, so they do not reject a rebuilt guest binary. `Esp32Guest` enforces
the optional [`image_sha256` field](firmware-coupling.md#fields) only when a coupling
declaration includes it. Because rebuilding pinned sources on another host or
platform does not guarantee byte-identical binaries, compare your assembled 4 MiB
flash images (also recorded at `corners[i].guest.image_sha256` in every report)
against the recorded Linux amd64 fixtures before claiming an exact binary replay:

```sh
uv run --frozen python - <<'PY'
import hashlib
from pathlib import Path
from tracecad.sim.firmware.esp32 import assemble_flash

RECORDED = {
    ("lab_oscillator", "lab-oscillator", "esp32-mini-1-n4"):
        "38095babbe2ff7bd96221adb191f81c8853ef5063549631f4fbd372c3d8f6458",
    ("lab_oscillator", "lab-pump", "esp32-wroom-32e-n4"):
        "903739b871fe92894d670237ec0de97fce62ccd1bc33c6b3e1b393efa3ebc0db",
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

If a digest prints `local-rebuild` (or if your ngspice version or emulator image ID
differs), record your tool versions, image ID and `guest.image_sha256` and report the
run as a local experiment rather than an exact replay of the recorded fixture.

## Run the oscillator and routed feed

Run all four plain corners directly from the checked-in [oscillator](../examples/coupling/oscillator.json).
For the two feed comparisons, combine it with the [plane-feed](../examples/interconnect/plane-feed/design.json)
design as shown below. Both inherit the oscillator's `solver.reltol` of `1e-4`
(`1e-5` in the finer loop). The earlier `1e-3` results are historical.
Both feed benches keep the 1 A pulsed
neighbour at J2, the 20 mΩ mated contact and the AP2112 regulator, while the ideal bench
removes the extracted interconnect and drops pad-specific load and probe locations so the
`V5` net collapses to one node.

<details>
<summary>Generate the extracted and ideal feed inputs</summary>

```sh
uv run --frozen python - <<'PY'
import json
from pathlib import Path

board = json.loads(Path("examples/coupling/oscillator.json").read_text())
feed = json.loads(Path("examples/interconnect/plane-feed/design.json").read_text())
spec = board["simulation_spec"]
feed_spec = feed["simulation_spec"]
parts = [part for part in board["components"] if part["ref"] != "J1"]
next(part for part in parts if part["ref"] == "C1")["ref"] = "C21"
parts.extend(feed["components"])
parts.extend([
    {"ref": "P2", "value": "20m", "footprint": "Connector_PinSocket_2.54mm:PinSocket_1x02_P2.54mm_Vertical",
     "pins": {"1": "V5", "2": "VIN"}},
    {"ref": "U3", "value": "AP2112K-3.3", "mpn": "AP2112K-3.3TRG1",
     "footprint": "Package_TO_SOT_SMD:SOT-23-5", "pins": {"1": "VIN", "2": "GND", "3": "VIN", "5": "3V3"}},
    {"ref": "C22", "value": "10uF", "footprint": "Capacitor_SMD:C_0805_2012Metric", "pins": {"1": "VIN", "2": "GND"}},
])
for index, part in enumerate(parts):
    part.update(x=5 + 4 * (index % 10), y=5 + 5 * (index // 10))
board.update(name="oscillator-behind-extracted-feed", components=parts)
bindings = spec["bindings"]
del bindings["J1"]
bindings["C21"] = bindings.pop("C1")
bindings.update(feed_spec["bindings"])
bindings.update({
    "P2": {"model": "resistor", "pin_map": {"p": "1", "n": "2"}},
    "U3": {"model": "ap2112", "pin_map": {"vin": "1", "gnd": "2", "en": "3", "out": "5"}},
    "C22": {"model": "capacitor", "pin_map": {"p": "1", "n": "2"}},
})
spec["interconnect"] = feed_spec["interconnect"]
spec["interconnect"][0]["terminals"].append({"node": "J2-1", "ref": "P2", "pad": "1"})
bench = spec["testbenches"][0]
bench.update(step_s=25 * 1e-6, corners=[{"id": "nominal"}])
bench["sources"] = [{"id": "supply", "net": "V5", "kind": "pwl", "value": 0, "resistance_ohm": 0.02,
                     "points": [[0, 0], [0.002, 5.0], [0.5, 5.0]]}]
bench["loads"] = [{"id": "neighbour", "net": "V5", "at": {"ref": "J2", "pad": "1"},
                   "current": {"kind": "pulse", "value": 1.0, "low": 0.0, "delay_s": 0.38,
                               "rise_s": 1e-6, "fall_s": 1e-6, "width_s": 5e-3, "period_s": 1e-2, "knee_v": 1.0}}]
bench["probes"].extend([
    {"id": "feed-in", "kind": "voltage", "net": "V5"},
    {"id": "feed-out", "kind": "voltage", "net": "V5", "at": {"ref": "J2", "pad": "1"}},
])
Path("feed-extracted.json").write_text(json.dumps(board))
del spec["interconnect"]
bench["step_s"] = 50 * 1e-6
for item in (*bench["probes"], *bench["loads"]):
    item.pop("at", None)
Path("feed-ideal.json").write_text(json.dumps(board))
PY
```

</details>

Run the plain oscillator at `nominal`, `slow`, `fast` and `wide`, and each feed at
`nominal`. All six runs use GPIO18 out, GPIO34 in, a 0.5 s window, a 1.5 s prior run
(which formats flash before the timed window) and a 5 µs allowance. The plain and
ideal feed benches step at 50 → 12.5 µs, whereas the extracted feed starts at 25 µs
and hits the 60,000-step cap at 8.333… µs instead of the requested 4× refinement.

```sh
osc_build=firmware/esp32_guest/lab_oscillator/.pio/build/lab-oscillator
for corner in nominal slow fast wide; do
  uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/oscillator.json \
    --build "$osc_build" --image trace-emulator:local --work "$PWD/replay-work" \
    --solvers 2 --corner "$corner" --report "clock-$corner-report.json"
done
for mode in ideal extracted; do
  uv run --frozen python -m tracecad.sim.firmware.couple "feed-$mode.json" \
    --build "$osc_build" --image trace-emulator:local --work "$PWD/replay-work" \
    --solvers 2 --corner nominal --report "feed-$mode-report.json"
done
```

In each corner report, non-zero comparator edges in `inputs` (`channel == "gpio34"`,
`at_ns > 0`) record `at_ns`, `refined_shift_s` (the finer solve with nominal outputs
held fixed) and `loop_shift_s` (the signed shift in seconds when the finer solver
closes its own loop), while `refinement.effective_ratio` gives the credited step ratio
`r` (`4.0` for `50 → 12.5 µs` and `3.0` for `25 → 8.333… µs`). By contrast, `outputs`
records only the nominal loop's `gpio`, `drive`, `pull` and `at_ns`; the public report
does not retain a per-output finer timeline or output shifts, so do not compute
corrected output times from report fields. For each `gpio34` edge, take
`t_raw = at_ns / 1e9` as the raw shown input time and
`t_corr = t_raw + loop_shift_s * r / (r - 1)` as the
[corrected input time](firmware-coupling.md#times-are-not-exact) (factor `4/3` at
`r = 4`, `3/2` at `r = 3`). To compare post-boot drift against the
[two-state RC reference](firmware-coupling.md#when-each-edge-causes-the-next), start
at the first high `gpio == 18` drive after boot in `outputs`, take `C4`'s voltage at
that instant from a `tran` solve of the bench (the coupling report records
`waveform_sha256` rather than raw voltage samples), step forward across each nominal
reaction delay (`next_gpio18_drive_s - t_raw`), and retain both `t_raw - t_rc` and
`t_corr - t_rc` from that first drive as well as relative to the first `gpio34` edge
(subtracting edge 1's error so a shared boot shift cancels).

## Run the pump

Use the checked-in [pump bench](../examples/coupling/pump.json) as-is with ngspice 45.2, either
from the Trace release image or on `PATH`. The bench uses GPIO26 out, GPIO35 and GPIO39 in,
a 1.5 s prior run, a 2.6 s window, a 2 µs allowance and `reltol` of `1e-4` → `1e-5`;
its 100 µs maximum step refines only to 43.333… µs (ratio 30/13) because the
60,000-step budget caps the finer solve.

With real `lab-pump` firmware, `nominal` closed at `b0fbe60` on Linux x86-64 with ngspice 45.2:
all three checks passed in 15 loops, 465 solves and 378 margin solves. With ngspice 47 the same
corner was `inconclusive` at `b0fbe60` on Linux x86-64 and at `7dd3f5a` on macOS arm64. All three
checks were `unknown`, with this reason:

> times can be 4.24e+06 µs off, and the run looks only 2.6e+04 µs past its end

Before the supply rises, the input voltage and its thresholds are all close to 0 V. Rounding can
change which is higher, so the coarse and finer loops can count different numbers of threshold
crossings and compare crossings that do not belong together. This estimate pairs changes in order and
includes the noise before power-on. See [which events are the
same](firmware-coupling.md#which-events-are-the-same).

```sh
pump_build=firmware/esp32_guest/lab_oscillator/.pio/build/lab-pump
for corner in nominal cold weak unplugged; do
  uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/pump.json \
    --build "$pump_build" --image trace-emulator:local --work "$PWD/replay-work" \
    --solvers 2 --corner "$corner" --report "pump-$corner-report.json"
done
```

Switch the ngspice on `PATH` to 47 for the remaining corner:

```sh
uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/pump.json \
  --build "$pump_build" --image trace-emulator:local --work "$PWD/replay-work" \
  --solvers 2 --corner weak-early-reset --report pump-weak-early-reset-report.json
```

The CLI writes the report before returning a nonzero exit status when a check fails or
a corner is inconclusive, so do not wrap the loop in `set -e`.

## Run the built-in garage circuit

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
`0.70–0.71` s) and production supply loss (the [`mini` production image](esp32-lab.md#build-the-production-firmware)
with `prior_run_s=3.0`, `horizon_s=6.0`, `inputs={}`, `outputs={25, 27, 32}` and a
cut at `2.5–2.9` s).

## Compare the built-in and packaged garage inputs

Use the same request-pin guest for both halves of this nominal 3.2 s pair, which sends
one request at 2.8 to 2.9 s on accessory power alone. That single pulse differs from
the packaged [lock-command example](../examples/garage-controller/simulation/README.md)
(an open-loop GPIO32 drive) and from the [native controller test](../tests/test_coupling_native.py),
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

## Check the reports

Read each corner's `status`, `reasons`, `checks` and, when present, `coverage` (the
Python calls exit zero even when a report is `inconclusive` or a check fails). Inspect
`refinement.effective_ratio` and `estimates.known_to_s` rather than treating the
requested `step_ratio` or `tolerance_s` as a timing guarantee. Unless overridden above,
these recipes use two repeats, 128 rounds, 2,048 events, a 3,600 s emulated-time
budget, 1,024 variants (`4,096` for `loss`) and eight sampled chips; `solvers` only
sets worker concurrency.

The built-in garage adapter sets `margin_s` to `math.inf` when a timed contact check
has no `lengths`, so Python's default JSON writer emits `Infinity` on idle light and
lock checks, which strict JSON parsers reject. Keep the raw file intact for digest
checks; if a tool requires strict JSON, replace `Infinity` with `null` only on checks
where both `lengths` and `closures_s` are empty, serialize with `allow_nan=False`, and
read the check's `status` separately because empty lists mean there was no closure to
time.
