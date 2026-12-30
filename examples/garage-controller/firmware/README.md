# Firmware evidence for the garage controller

This page covers what is particular to the garage controller when its firmware is tested in the emulator: its built-in fixture, the scenarios and fault cases of that fixture, and how a recorded run drives the board's circuit model. The general guides explain the commands, the checks and the records: [Running firmware in the emulator](../../../docs/esp32-lab.md) and [What firmware evidence is worth](../../../docs/firmware-evidence.md).

The fixture needs no acceptance profile. Its pins, pulses, markers and fault cases are in `tracecad/circuits/garage/firmware.py`, and they apply when a fixture build has no profile. To test another fixture, use an [acceptance profile](../../../docs/esp32-lab.md#acceptance-profiles).

An emulator result is not hardware proof.

## Get a first result

Follow these steps in order, from the repository root. You need what the general guide lists under [what you need](../../../docs/esp32-lab.md#what-you-need).

1. Choose one store for every command below and for the server. Set `TRACE_HOME` to the same directory in each, or leave it unset in each so that every one uses `.trace` in the current directory. The command-line tools and the server must read the same store.
2. Create the example projects with `uv run tracecad demo`. It creates `garage-controller` and skips any project that already exists. The project has one supported ESP32 whose GPIO 25, 27 and 32 are connected, which both acceptances need.
3. Build the emulator image. See [the emulator image](../../../docs/esp32-lab.md#the-emulator-image).
4. Build the fixture. See [the fixture build](#the-fixture-build). Its source is a clean git work tree of the garage-door-opener firmware repository.
5. Run the pulse acceptance on `garage-controller`, with the fixture build, its sources and the commit. See [pulse acceptance](#pulse-acceptance).
6. Run the fault acceptance on the same project and fixture. See [fault acceptance](#fault-acceptance).
7. Start the server with `uv run tracecad serve`. It listens on `127.0.0.1:8300` by default.
8. In the web app, open the `garage-controller` project and select the Lab tab. The firmware evidence part of the page lists the stored records.

## The fixture build

The fixture links the external garage controller sources unchanged into a separate Arduino application. Its wrapper includes fixture-only pad setup; the diagnostic guest has its own setup. Neither changes the external production firmware. It is a PlatformIO project in `firmware/esp32_guest`, built for the environment `native-rmt`. That environment prints `TRACE_TARGET native-rmt`, which the pulse acceptance checks. The production firmware does not print it, so a production build cannot be used for the pulse acceptance.

The fixture is described in [its README](../../../firmware/esp32_guest/README.md). Build it with the build tool's `build-fixture` command, without an acceptance profile. The build has a fetch stage, which needs network access:

```sh
uv run --project . python tools/esp32/firmware/build.py build-fixture <firmware-source-dir> <out-dir>
```

- `<firmware-source-dir>` is a clean git work tree of the garage-door-opener firmware repository.
- `<out-dir>` receives the fixture's `bootloader.bin`, `partitions.bin`, `firmware.bin` and `firmware.elf`. It also receives a `sources/` directory with the three controller sources the acceptances read: `relay_controller.cpp`, `relay_controller.h` and `pulse_state.h`. And it receives `build.json`, the build record.

Pass `<out-dir>` as `--fixture-build` and `<out-dir>/sources` as `--fixture-sources`. Pass the `source_commit` value from `<out-dir>/build.json` as `--source-commit`. The general guide says [when a build is refused](../../../docs/esp32-lab.md#the-fixture-build).

This fixture's files come from two repositories, so the two flags of its build record differ in meaning:

- `source_commit_verified` says whether the firmware commit is verified: the built tree is the commit's exact content.
- `fixture_commit_verified` says whether the three fixture input files equal this repository's commit of them, `firmware/esp32_guest`. The build tool sets it to true only when they do.

The evidence calls the source commit verified only when both flags are true.

## Pulse acceptance

```sh
uv run tracecad esp32 accept \
  --project garage-controller \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

The project needs one supported ESP32 with GPIO 25, 27 and 32 connected, or the command refuses with `the project needs one supported ESP32 with GPIO 25, 27 and 32 connected`. The general guide explains [the other arguments](../../../docs/esp32-lab.md#the-pulse-command), [what a run does](../../../docs/esp32-lab.md#what-a-pulse-run-does) and [what the command writes](../../../docs/esp32-lab.md#what-the-pulse-command-writes).

The [checks that apply to every scenario](../../../docs/esp32-lab.md#the-pulse-checks) use this fixture's pins. The tap covers GPIO 25, 26, 27 and 32, in that order, and the boot reset must come before the first configuring write or event on GPIO25, 27 or 32.

The scenarios are the five pulse scenarios. Each names its own checks, on top of the common checks:

| Scenario | Title | Own checks | What they test |
|---|---|---|---|
| `A1` | Idle outputs, GPIO26 never configured | `gpio26-untouched`, `never-high-outside-pulses`, `idle-driven-low`, `configured-before-pulse` | GPIO26 has no events and no configuring writes. GPIO 25, 27 and 32 each have exactly one high interval and one rising edge, and GPIO26 has none. Each of GPIO 25, 27 and 32 ends low, and from its first low level on it shows no high-impedance or unknown level. Each is configured before its first pulse. |
| `A2` | GPIO25 pulse from RMT channel 0 | `one-pulse`, `width`, `peripheral-timed`, `source`, `uninterrupted`, `returns-low` | One high interval of 250 ms from signal 87, with the closing edge timed by the peripheral. |
| `A3` | GPIO27 pulse from RMT channel 1 | The same six pulse checks as `A2` | One high interval of 250 ms from signal 88. |
| `A4` | GPIO32 pulse from RMT channel 2 | The same six pulse checks as `A2` | One high interval of 2200 ms from signal 89. |
| `A5` | Controller rules | `markers`, `waits`, `order`, `spacing` | `markers`: the UART log has the 14 `TRACE_CHECK` markers in order, each ending in 1, and every other `TRACE_*` line is well formed. `waits`: exactly three `TRACE_WAIT` lines, one each for door, light and lock, each with code 0. They are not required to be in order. `order`: each pulse starts at or after the previous pulse ends, in the order GPIO25, 27, 32. `spacing`: the pulses are at least 2.05 s apart. |

The general guide says what [each of the six pulse checks](../../../docs/esp32-lab.md#the-pulse-checks) requires. The expected widths and the signal numbers are constants in the code. The checks compare the pins with those constants. They do not read the design.

The result is evidence for the gate `firmware-pulses`. It accepts a record with the scenarios `A1`, `A2`, `A3`, `A4` and `A5`, each exactly once, and its claim is:

> The controller source, through the real IDF RMT driver, programs the modelled RMT and GPIO matrix so GPIO25/27 are high 250 ms and GPIO32 2200 ms, and GPIO26 is never configured

A record made with an acceptance profile cannot satisfy this gate. The Lab describes a record of this fixture as "Fixture firmware with the real IDF driver on Trace's patched emulator, no network." The [firmware evidence guide](../../../docs/firmware-evidence.md#the-gates) explains the gate's other conditions.

## Fault acceptance

```sh
uv run tracecad esp32 accept-faults \
  --project garage-controller \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

Each case schedules one event on the fixture's GPIO25 trigger: a reset, a stall, a brown-out, or a register write (a poke). The schedule is `gpio25=H+125000000:<action>`: the action is applied 125 ms after GPIO25 is first driven high. Without `--case`, all 17 cases run. The watched pads are GPIO25, 27 and 32.

| Case | Action in the schedule | Intervention kind |
|---|---|---|
| `A6-pro` | `stall=pro` | `environment` |
| `A6-app` | `stall=app` | `environment` |
| `A6-both` | `stall=both` | `environment` |
| `A7-dig` | `reset=dig` | `environment` |
| `A7-mwdt0-sys` | `reset=mwdt0-sys` | `environment` |
| `A7-mwdt1-sys` | `reset=mwdt1-sys` | `environment` |
| `A7-mwdt0-cpu` | `reset=mwdt0-cpu` | `environment` |
| `A7-mwdt1-cpu` | `reset=mwdt1-cpu` | `environment` |
| `A7-rtcwdt-sys` | `reset=rtcwdt-sys` | `environment` |
| `A7-rtcwdt-rtc` | `reset=rtcwdt-rtc` | `environment` |
| `A7-poweron` | `reset=poweron` | `environment` |
| `A8` | `brownout` | `environment` |
| `A9-gpio-out` | `poke=gpio.out.25=0` | `guest-state` |
| `A9-gpio-enable` | `poke=gpio.enable.25=0` | `guest-state` |
| `A9-gpio-out-sel` | `poke=gpio.out_sel.25=256` | `guest-state` |
| `A9-idle-level` | `poke=rmt.idle_level.0=1` | `guest-state` |
| `A9-end-marker` | `poke=rmt.end_marker.0=0` | `guest-state` |

The general guide explains [the reset kinds and the stalls](../../../docs/esp32-lab.md#the-fault-cases), [the fault checks](../../../docs/esp32-lab.md#the-fault-checks) and [the closure rows](../../../docs/esp32-lab.md#what-a-closure-row-is). One check is narrower here: for a reset case of this fixture, `action-observed` requires the reset record only, not that the reset releases the pads.

The result is evidence for the gate `firmware-faults`. It requires each of the 17 cases exactly once, with closures, and its claim is "Named faults were injected and the modelled closure durations were recorded". `A7-mwdt0-cpu` is required but diagnostic only: it is not counted as a passed case. Its failed `modelled` check alone does not block the gate; the other checks and record integrity requirements still apply. The gate reports closure durations, not approval or a safety result.

## What to expect from a real run

The [28 December 2026 repeat](../../../docs/esp32-lab.md#what-to-expect-from-a-real-run) recorded all 17 cases, three launches each. Sixteen passed. `A7-mwdt0-cpu` failed `modelled` and remained diagnostic only (record `d248b27eee42`). The observations below date from 24 December 2026, before patches 0027–0029. `A8` and `A9-end-marker` wrote unmodelled records with older images.

- **`A7-mwdt0-cpu`** resets the PRO CPU alone; in that run the APP CPU ran away, the relay pads read `X`, and `modelled` failed. The case remains diagnostic under the current gate policy, rather than passing or blocking solely for that failure.
- **`A8`**, the brown-out (`brownout`), restarts the chip while the relay pulse is being sent. ESP-IDF's start-up code resets the RMT before the application's own code runs, and that would cut the pulse. In the emulator the pulse ends before that: the first closure of GPIO25 lasts 375 ms instead of 250 ms. The clean result depends on how late that reset comes, 335 ms after the restart. In a build with a faster start it comes after 65 ms and cuts the pulse after 190 ms, the model reports `U rmt`, and `A8` fails `modelled`. A board's start has other times, so its closure has another length, and only a measurement settles it; see [the patch](../../../tools/esp32/qemu/README.md#patch-0024-rmt-transmissions-follow-the-apb-clock).
- **`A9-end-marker`**, the end-marker poke (`rmt.end_marker.0=0`), ends the transmission one tick (3.125 µs) later, and the pulse on GPIO25 keeps its width.
- **`A6-app` and `A7-mwdt1-cpu`** differ between runs with an emulator image built before patch 0014, and the gate then names the case in its blockers (for example `Scenario A7-mwdt1-cpu check shape is fail.`). Build the image again; see [the patch](../../../tools/esp32/qemu/README.md#patch-0014-no-time-skip-before-a-reset-is-applied).

## Drive the circuit from a pin trace

The garage circuit is driven from the host's recorded capture, not from a pin trace, unless the command below is used. The result names its stimulus, with a digest: the capture on the default path, the pin trace on the other.

`tracecad lab` can drive the garage circuit simulation from the GPIO timing of a stored pin trace:

```sh
uv run tracecad lab garage-controller --settings '{"scenario": "door"}' --pin-trace <sha256>
```

`--pin-trace` needs `--settings`. The HTTP run endpoint, the MCP run and the manufacturing export drive the circuit from the host's recorded capture, not from a pin trace. The garage circuit's result from a pin trace is labelled with the trace's digest and its declaration.

The trace path has these conditions. Each refusal names its reason:

- The trace must be named by a stored firmware record, and that record must declare the trace with its method and its interventions. A trace that two records declare differently is refused.
- The project's circuit must have a circuit model that can replay pin traces. The garage circuit has one. Any other circuit is refused with `Recorded pin traces need a circuit model that can replay them.`
- The trace must be at most 60 seconds long. A longer trace is refused, not cut.
- The scenario is `door` (GPIO25), `light` (GPIO27) or `lock` (GPIO32). The trace must list GPIO25, 27 and 32, and the scenario's pad must rise inside the trace. A pad that is already high at time zero is refused.
- The window runs from 0.5 s before the pad's rising edge to 0.1 s after its falling edge. The two values are `DRIVE_COMMAND_S` and `DRIVE_LEAD_OUT_S` in `tracecad/circuits/garage/model.py`.

The run always states two limitations: "GPIO timing replays a recorded pin trace; the emulator did not respond to this circuit." and "Schematic model only. Layout, routing and physical operation are not verified." It adds two more when they apply (`tracecad/cosim.py`):

- "Driven-low intervals are modelled as high impedance with the pull-down." when one of the three pads is driven low inside the window. This approximation applies to ordinary single-pulse replay.
- A sentence that names each reset of one CPU or of both CPUs inside the window, with its time, and says that CPU resets do not reset the pads in this model. A reset of any wider scope inside the window is refused.

The limitations the pin trace itself carries are passed on unchanged.

The path is one direction: the trace drives the circuit, and the circuit does not drive the emulator. The timing is replayed from a recording.

To let the circuit answer the firmware, see [firmware in closed loop with the board](../simulation/firmware-loop.md).

## Replay a recorded fault

Use the trace digest and case ID from the same stored fault record. For
example, for a recorded stall of the PRO CPU:

```sh
uv run tracecad lab garage-controller --pin-trace "$TRACE_SHA256" --fault-case A6-pro --settings '{}'
```

The case selects the intervention even if several cases produced identical
pin bytes. The [case list](../../../tracecad/circuits/garage/firmware.py) includes A6
stalls, A7 resets, A8 brownout and A9 register changes. Use `door` with no
additional circuit fault. Older records without the observed action time
and event boundaries cannot establish the sequence; record the case again.

The replay starts 0.5 s before the first GPIO25 rise and runs to the end of
the trace. The `fault` object preserves the original window offset, relative
trigger and action times in nanoseconds, initial states, transitions, resets
and interventions. Relay pads drive high, drive low or float independently
of the model's MCU state. A reset does not invent a release. An observed
release inside the reset action can share its timestamp. Unknown relay
states, ambiguous ordering and unsupported internal pulls prevent replay.
For example, the checked-in `A6-pro-0.tap.txt` capture has unknown relay
states in that window. The [diagnostic feedback
example](../simulation/firmware-loop.md#run-the-diagnostic-guest-from-python) does not make
that recording replayable.

For stall cases, the replay also accepts a later firmware watchdog digital reset
with coincident reset-owned releases when its provenance and ordering satisfy
the decoder's constraints. Other ambiguous reset and GPIO ordering is refused.
Three new A6-pro captures in the investigated environment had identical raw
tap bytes and passed that case's checks; this does not establish repeatability
for every image, fault or environment, and does not repair older captures.

Inspect **Recorded fault contacts** for unintended closures, reactivation,
excessive duration or missing release. Without a detected failure the check
remains unverified. A8 records an emulator action, not a rail waveform.

The fault gate checks that the intervention and its effects were recorded
consistently. It does not require the contacts to stay open. For example,
in a verified A6-pro fixture run, the watchdog reset the guest 1.524 s into
the replay. Its `setup()` ran the door, light and lock test sequence again.
The nominal contact model reported closures starting at 3.326, 5.626 and
7.926 s. The recording passed A6-pro, but the contact check failed. This
sequence belongs to the fixture, not the production boot policy.
These experimental runs cannot qualify a board for export.

## Networked runs

The [network suite](../network/README.md) of the garage controller tests the production firmware on a simulated network. It has four scenarios: `provisioning`, `broker-restart`, `silent-time-server` and `update-refusals`. The general guide says how to [build the images and the firmware and run a suite](../../../docs/esp32-lab.md#networked-runs):

```sh
uv run tracecad esp32 accept-network \
  --project garage-controller \
  --suite examples/garage-controller/network \
  --build <out-dir> \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

To repeat only some scenarios, add for example `--scenario provisioning --scenario silent-time-server`.

Two of the scenarios need the build record to name the firmware version: `broker-restart` and `update-refusals`. `update-refusals` also needs the record's manifest target. A build that does not name them is refused before any launch.
