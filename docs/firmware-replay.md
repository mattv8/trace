# Replay real firmware with Lab circuits

Use these recipes to rerun the [closed-loop](firmware-coupling.md) oscillator and pump
experiments from a clean checkout. They define the inputs and budgets to
rerun; read each new report for its verdict rather than assuming an earlier outcome.
The [controller example](../examples/garage-controller/simulation/firmware-loop.md) has
recipes for a larger board.

## Build the guests

Run everything below from the checkout root with `uv`, PlatformIO 6.1.18, Docker and
native ngspice, after building the [pinned emulator image](esp32-lab.md#the-emulator-image)
for your platform. To match the Linux amd64 campaign settings, put ngspice 45.2 on
`PATH` for the clocks and the first four pump corners, and switch to ngspice 47 for
`weak-early-reset`.

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
pio run -d firmware/esp32_guest/lab_oscillator -e lab-oscillator
pio run -d firmware/esp32_guest/lab_oscillator -e lab-pump
mkdir -m 700 -p replay-work
```

The [PlatformIO project](../firmware/esp32_guest/lab_oscillator/README.md) of both guests
pins Espressif32 6.12.0.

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

The historical `cold` and `weak` runs had two failing checks and one unknown:
the chip left its specified supply range. In `cold`, an event order also remained
open. The historical `weak-early-reset` run additionally had an unresolved
event order and a 7.83 µs finer-solve input shift, larger than its 2 µs allowance.
These are results of the earlier campaign, not guarantees about a new run.

## Run the brown-out diagnostic

Build the diagnostic and run each checked-in bench from the checkout root, with
the emulator image and `replay-work` prepared above:

```sh
pio run -d firmware/esp32_guest/lab_brownout -e lab-brownout
brownout_build=firmware/esp32_guest/lab_brownout/.pio/build/lab-brownout
uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/brownout-level0.json \
  --build "$brownout_build" --image trace-emulator:local --work "$PWD/replay-work" \
  --solvers 2 --corner nominal --report brownout-level0-report.json
uv run --frozen python -m tracecad.sim.firmware.couple examples/coupling/brownout-level4.json \
  --build "$brownout_build" --image trace-emulator:local --work "$PWD/replay-work" \
  --solvers 2 --corner nominal --report brownout-level4-report.json
```

The guest enables GPIO21's internal pull-down, modelled here as 45 kΩ.
An external 10 kΩ resistor ties the pin to ground for detector level 0 or to
the supply for level 4. The other configuration inputs default low.
Both benches use a 1.5 s prior run and a one-second timed run. An ideal source
fades from 3.3 V to 2.35 V in 100 µs, stays there for 100 µs, and recovers
in 100 µs. The nominal maximum step is 25 µs and the finer step is approximately
16.67 µs, limited by the sample budget; both are below half the declared
100 µs shortest pulse. The heartbeat check is an assumed design intent, not
a hardware specification. These inputs are new reproducible examples, not
the lost inputs of the historical runs.

The chip's specified range is 3.0–3.6 V and the diagnostic's flash is specified
down to 2.7 V. On the initial ramp from 0 to 3.3 V the model starts the chip
at 2.3 V, below both limits. During the later fade it can read flash outside its range;
the emulator continues but cannot establish physical behavior there. A run can
therefore remain inconclusive even with sufficiently short steps. Nothing here
is a hardware measurement or approval to build the example.

## Check the reports

Read each corner's `status`, `reasons`, `checks` and, when present, `coverage`.
Inspect `refinement.effective_ratio` and `estimates.known_to_s` rather than treating the
requested `step_ratio` or `tolerance_s` as a timing guarantee. Unless overridden above,
these recipes use two repeats, 128 rounds, 2,048 events, a 3,600 s emulated-time
budget, 1,024 variants and eight sampled chips; `solvers` only sets worker concurrency.
