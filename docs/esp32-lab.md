# Running firmware in the emulator

This guide covers the ESP32 firmware path: running a firmware build in an offline, patched QEMU emulator, recording what its pins did, running a production image on a simulated network, and reading the records in the Lab. An emulator result is not hardware proof. The record says so, the Lab says so, and the design gates count it as emulation only. Read [what firmware evidence is worth](firmware-evidence.md) before you use a result for a design decision.

Pulse and fault acceptance support the legacy garage fixture and source-owned [acceptance profiles](#acceptance-profiles) for other fixtures. The detailed garage scenarios below use GPIO25, 27 and 32, the `door`, `light` and `lock` channels and garage fault cases. The emulator runs only the [classic ESP32](#limits). A closed loop also requires a module and pin mapping reviewed by Trace.

## What you need

- Docker, with the `docker` command on your `PATH`. The emulator and the firmware builds run in containers. Networked runs also use `docker compose`.
- Python tooling for the project, run with `uv` from the repository root.
- The emulator image, built from the emulator's source. See [the emulator image](#the-emulator-image).
- A fixture build of the garage controller, made by the build tool. See [the fixture build](#the-fixture-build).
- A project in the store with one supported ESP32 whose GPIO 25, 27 and 32 are connected. The garage example is one; [Getting a first result](#getting-a-first-result) shows how to make it.
- For a networked run: a production build of the firmware, a network suite, and the simulator images. See [networked runs](#networked-runs).

The commands in this guide run only on the local command line, and their limits are fixed. To run firmware from the page, by an agent or with `tracecad firmware`, for as long as you allow, see [Firmware Lab](firmware-lab.md).

## Getting a first result

Follow these steps in order, from the repository root.

1. Choose one store for every command below and for the server. Set `TRACE_HOME` to the same directory in each, or leave it unset in each so that every one uses `.trace` in the current directory. The command-line tools and the server must read the same store.
2. Create the example projects with `uv run tracecad demo`. It creates `garage-controller` and skips any project that already exists.
3. Build the emulator image. See [the emulator image](#the-emulator-image).
4. Build the fixture. See [the fixture build](#the-fixture-build). Its source is a clean git work tree of the garage-door-opener firmware repository.
5. Run the pulse acceptance on `garage-controller`, with the fixture build, its sources and the commit. See [pulse acceptance](#pulse-acceptance).
6. Run the fault acceptance on the same project and fixture. See [fault acceptance](#fault-acceptance).
7. Start the server with `uv run tracecad serve`. It listens on `127.0.0.1:8300` by default.
8. In the web app, open the `garage-controller` project and select the Lab tab. The firmware evidence part of the page lists the stored records. It lists the records of every project, whatever their method: pulse, fault and network records.

Building the emulator image, the fixture and the production firmware image needs network access for their fetch stages. The acceptance runs with no network.

## The emulator image

The image contains the Espressif QEMU fork at commit `fe9e6cc460eef0358d409614ceeebf67bf96846c`, the head of unmerged [Espressif PR 214](https://github.com/espressif/qemu/pull/214). On top of it, a local patch series adds the peripheral models that the acceptance needs. The series is in `tools/esp32/qemu/patches/` and is listed in `patches/series`. The upstream archive is pinned by commit and SHA-256 in `tools/esp32/qemu/source.lock`.

Build the runtime image from the repository root. The build fetches the pinned archive, so it needs network access:

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
```

Build the test stage, which runs the emulator's qtests and unit tests:

```sh
docker build -f docker/Dockerfile --target emulator-test -t trace-emulator:test .
```

The model rules are in `tools/esp32/qemu/models.json`. Each rule has an identifier, a basis and a text. The basis is `documented` when a vendor manual or the ESP-IDF source states the behaviour, and `assumed` when the project chose it. The text says what follows if the choice is wrong. An evidence record carries each model's name and version, and each rule's identifier and basis. It does not carry the texts, so read them in that file. The emulator's own README describes the patches and the models in detail: [tools/esp32/qemu/README.md](../tools/esp32/qemu/README.md).

Patches 0016–0018 model reset output disable on selected pads and address two
sources of virtual-time variation. Patch 0019 models RMT memory written while a
channel transmits, which ESP-IDF's driver does for every frame that fills the
channel's memory. Patches 0020–0024 add the chip enable and the supply to the lab
script, model the brown-out detector with its effects on the flash and the radio,
let RMT pulses follow a change of their clock, and make repeated runs of one script
give the same records. This was tried with this project's ESP32 guests and without a
network. The records of a [networked run](#networked-runs) come at other times in each
run; see [what was tried](../tools/esp32/qemu/README.md#patches-0022-and-0023-the-same-records-at-every-run).
Patches 0025 and 0026 cure two writes with which a CPU that has run away stopped the
emulator. A few others still can, and such a run does not pass; see
[which ones](../tools/esp32/qemu/README.md#patches-0025-and-0026-a-runaway-cpu-does-not-stop-the-emulator).
Patch 0028 extends reset output-disable modeling to more output pads. Patch 0029
distinguishes known clear-to-clear digital hold writes in the tap. Rebuild the
image after changing the series, including when adding these patches.
These changes do not turn an emulated run into a hardware measurement.

## The fixture build

This section describes the legacy garage fixture. Pulse and fault acceptances run a fixture, not the production firmware. The fixture links the external garage controller sources unchanged into a separate Arduino application. Its wrapper includes fixture-only pad setup; the diagnostic guest has its own setup. Neither changes the external production firmware. It is a PlatformIO project in `firmware/esp32_guest`, built for the environment `native-rmt`. That environment prints `TRACE_TARGET native-rmt`, which the pulse acceptance checks. The production firmware does not print it, so a production build cannot be used for the pulse acceptance.

The fixture is described in [its README](../firmware/esp32_guest/README.md). Build it with the build tool's `build-fixture` command, from the repository root. The build has a fetch stage, which needs network access:

```sh
uv run --project . python tools/esp32/firmware/build.py build-fixture <firmware-source-dir> <out-dir>
```

- `<firmware-source-dir>` is a clean git work tree of the garage-door-opener firmware repository.
- `<out-dir>` receives the fixture's `bootloader.bin`, `partitions.bin`, `firmware.bin` and `firmware.elf`. It also receives a `sources/` directory with the three controller sources the acceptances read: `relay_controller.cpp`, `relay_controller.h` and `pulse_state.h`. And it receives `build.json`, the build record, which states what was built and what it was built from.

Pass `<out-dir>` as `--fixture-build` and `<out-dir>/sources` as `--fixture-sources`. Pass the `source_commit` value from `<out-dir>/build.json` as `--source-commit`.

The acceptance reads `build.json` from the fixture build directory before it runs. The file name is `build.json`. If the file is missing, the command refuses with the message "build record is required" and exit status 2, and it writes no record. The same exit happens when the record is unreadable, when it names another source commit than `--source-commit`, or when an output's SHA-256 is not the one the record states. When the record is valid, its digest is listed in the evidence as a `build-record` intervention.

The record's two flags decide the verification claim:

- `source_commit_verified` says whether the firmware commit is verified: the built tree is the commit's exact content.
- `fixture_commit_verified` says whether the three fixture input files equal this repository's commit of them, `firmware/esp32_guest`. The build tool sets it to true only when they do.

For a fixture build, the subject's `source_commit_verified` is true only when both flags are true. For a production build it is the build record's `source_commit_verified`. A claim that is not verified is recorded as `false`. The build tool's `--allow-uncommitted` option lets a build proceed from a tree that is not a verified commit; such a build's record is not verified.

The build tool's own README describes its other commands: [tools/esp32/firmware/README.md](../tools/esp32/firmware/README.md).

## Acceptance profiles

An acceptance profile is a versioned JSON contract stored with a trusted fixture's
source. It declares the expected pulses, UART markers and fault cases; it is not a
build script or a production firmware image. The checked-in
[example profile](../firmware/esp32_profile_example/acceptance.json) and
[fixture source](../firmware/esp32_profile_example/src/main.cpp) use GPIO18 and 19
for two RMT outputs and GPIO33 as an untouched pin. For example:

```json
{
  "version": 1,
  "target": "native-rmt",
  "sources": ["src/main.cpp"],
  "pulses": [
    {"name": "fan", "gpio": 18, "channel": 2, "width_ns": 100000000},
    {"name": "pump", "gpio": 19, "channel": 3, "width_ns": 150000000}
  ],
  "unused_pins": [33],
  "markers": ["ready", "fan", "pump", "done"],
  "min_gap_ns": 50000000,
  "divider": 250,
  "trigger_gpio": 18,
  "trigger_offset_ns": 50000000,
  "faults": [
    {"id": "stall", "action": "stall=pro"},
    {"id": "reset", "action": "reset=dig"},
    {"id": "brownout", "action": "brownout"},
    {"id": "poke", "action": "poke=gpio.enable.18=0"}
  ]
}
```

### Profile reference

- `version` is `1`, `target` is `native-rmt`, and `divider` is `250`.
  The divider is a timing assumption: the width check allows one 3,125 ns tick.
  The check measures the emulated pulse; it does not read back the programmed divider.
- `sources` lists one to 16 distinct relative C/C++ source and header paths under
  `src/` or `include/`, including `src/main.cpp`. Paths cannot contain `.git` or
  `.pio` components.
  C/C++ source files must be under `src/`; `include/` may contain only headers.
  The builder reads only the declared fixture files and refuses traversal or symlinks.
- `pulses` is an ordered list of one to eight uniquely named outputs (names at most 50 characters), with unique GPIOs
  and RMT channels 0–7. `width_ns` is the expected high time. Signal number is
  87 plus the channel. `unused_pins` lists distinct output-capable GPIOs that must
  remain untouched; they cannot overlap the pulse GPIOs. An untouched pin must have
  no audited writes, even if its output never changes. In the example, GPIO21 is
  not an unused pin: SDK writes to the shared `DIG_PAD_HOLD` register address its
  hold bit even though the fixture does not drive it.
- `markers` lists the expected `TRACE_CHECK` names in order. The fixture must also
  print `TRACE_TARGET native-rmt` once and a successful `TRACE_WAIT` for each
  channel. `min_gap_ns` is the minimum gap between consecutive pulses.
- `trigger_gpio` must name a pulse GPIO; `trigger_offset_ns` must be inside that
  pulse. The one to 18 `faults` entries each have a unique ID and name one supported action, scheduled at that
  offset after the trigger rises. GPIO and RMT pokes must target declared outputs;
  an RMT end-marker poke must target the trigger channel. Fault IDs cannot contain
  `-fault-` or collide with a profile pulse scenario ID. See [scheduled faults](#scheduled-faults) for the action grammar.
- Durations are positive integer nanoseconds; widths, gap and trigger offset are
  multiples of 3,125 ns. Pulse widths plus the minimum gaps between them must not
  exceed 10 seconds. This leaves 2 seconds of headroom in the 12-second pulse run,
  but does not guarantee that the fixture will finish in time.
  The validator rejects unknown fields, duplicate JSON keys, invalid pins and
  incomplete or ambiguous declarations. See
  [`acceptance_profile.py`](../tracecad/esp32/acceptance_profile.py) for the complete limits.

### Build and run a profile

Put the profile and fixture files in a clean standalone git repository, and commit
them together. The checked-in example is a template: its directory is not itself a
standalone git root. Create a project in the same store with exactly one supported
ESP32 whose declared pulse GPIOs are connected; for the example, wire GPIO18 and
GPIO19. Use an empty output directory outside every git repository. Build the
emulator as described above, then run from the Trace repository root:

```sh
uv run --project . python tools/esp32/firmware/build.py build-fixture \
  <fixture-source-root> <out-dir> --acceptance-profile acceptance.json
uv run tracecad esp32 accept --project <project> \
  --fixture-build <out-dir> --fixture-sources <out-dir>/sources \
  --source-commit <source_commit-from-build.json> --image trace-emulator:local
uv run tracecad esp32 accept-faults --project <project> \
  --fixture-build <out-dir> --fixture-sources <out-dir>/sources \
  --source-commit <source_commit-from-build.json> --image trace-emulator:local
```

The custom fixture uses a fixed, trusted `native-rmt` build environment. The build
captures the profile and its declared source files from the same verified commit, with
their identities in `build.json`. An uncommitted build allowed explicitly with
`--allow-uncommitted` still requires a git source with a valid HEAD and is not a
verified source build. The acceptance checks the
build record, profile and source bytes before running. Keep the output intact.

Profiled records embed the contract, its canonical SHA-256 digest and acceptance
kind, and add an `acceptance-profile` intervention as well as the `build-record`
intervention. The Lab identifies the profile by version and digest. Custom gates
are `firmware-profile-pulses` and `firmware-profile-faults`; they cannot satisfy
the legacy garage gates. Offline evaluation checks recorded results against the
embedded contract; it does not recreate discarded UART logs. A content digest
detects inconsistency, not a wholesale replacement of an unsigned record.
Profiled records are not accepted by the legacy garage circuit replay.

Reset output-disable behavior is modeled only for supported pads and reset scopes;
RTC state, pulls and other unmodeled behavior can remain unknown. A fault record
describes the emulator's observation, not a safety verdict. None of these results
is a physical measurement or qualifies a board; validate the real device and its
electrical behavior separately.

## Pulse acceptance

The following commands and detailed checks describe the legacy garage fixture. The pulse acceptance runs one fixture build in the emulator, several times, and checks what the relay pins did in each run. It produces firmware evidence for the design gate `firmware-pulses`.

### The pulse command

```sh
uv run tracecad esp32 accept \
  --project garage-controller \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

| Argument | Required | Meaning |
|---|---|---|
| `--project` | yes | The project. It needs one supported ESP32 with GPIO 25, 27 and 32 connected, or the command refuses with `the project needs one supported ESP32 with GPIO 25, 27 and 32 connected`. |
| `--fixture-build` | yes | The fixture build directory, with its `build.json`. See [the fixture build](#the-fixture-build). |
| `--fixture-sources` | yes | The directory with the three controller sources, normally `<out-dir>/sources`. |
| `--source-commit` | yes | The 40-character lower-case commit the fixture was built from. |
| `--image` | yes | The emulator image, for example `trace-emulator:local`. |
| `--qemu` | no | The emulator source directory. Default `tools/esp32/qemu`. |
| `--runs` | no | The number of runs. Default `3`. The command accepts 3 to 5. |

`uv run tracecad esp32 accept --help` lists the option names. This table gives their meaning.

### What a pulse run does

Each run starts a container from the emulator image with no network. It flashes the fixture image into a 4 MiB flash file and loads a synthetic eFuse MAC. Then it runs the emulator for a virtual time of 12 seconds. The command reads back the run's pin tap and UART log. The command has no option to change the run length.

### The pulse checks

A check reads three things from a run: the UART log, the pin tap and the launch outcome. Each check is `pass`, `fail` or `unknown`. An `unknown` check is never a pass.

The checks that apply to every scenario:

| Check | Passes when | Fails when |
|---|---|---|
| `runs` | There are at least three runs. | There are fewer. |
| `complete` | Each run ended by itself with status `ended`, and its pin tap is complete. | A run timed out, exited, or has a truncated tap. |
| `target` | The UART log has the line `TRACE_TARGET native-rmt`, once. | The line is missing, names another target, or appears twice. |
| `boot-resets-only` | The pin tap has one reset, of scope `app-cpu`, injected by the firmware, before the first configuring write or event on GPIO25, 27 or 32. | There is any other reset, or the boot reset comes later. The check is `unknown` when a configuring write on those pins has no recorded time. |
| `modelled` | The tap has no unmodelled record. | The tap has a `U` record. |
| `pins` | The tap covers GPIO 25, 26, 27 and 32, in that order. | The pins differ. |
| `trace-digest` | The first run has a pin trace with a digest. | It has none. |
| `shape` | At least three runs have the same pin-trace shape. | The runs differ in shape (the check names the first run that differs), there are fewer than three runs, or a run is a placeholder for an unobserved run. |

The scenarios are the five pulse scenarios. Each names its own checks, on top of the common checks above:

| Scenario | Title | Own checks | What they test |
|---|---|---|---|
| `A1` | Idle outputs, GPIO26 never configured | `gpio26-untouched`, `never-high-outside-pulses`, `idle-driven-low`, `configured-before-pulse` | GPIO26 has no events and no configuring writes. GPIO 25, 27 and 32 each have exactly one high interval and one rising edge, and GPIO26 has none. Each of GPIO 25, 27 and 32 ends low, and from its first low level on it shows no high-impedance or unknown level. Each is configured before its first pulse. |
| `A2` | GPIO25 pulse from RMT channel 0 | `one-pulse`, `width`, `peripheral-timed`, `source`, `uninterrupted`, `returns-low` | One high interval of 250 ms from signal 87, with the closing edge timed by the peripheral. |
| `A3` | GPIO27 pulse from RMT channel 1 | The same six pulse checks as `A2` | One high interval of 250 ms from signal 88. |
| `A4` | GPIO32 pulse from RMT channel 2 | The same six pulse checks as `A2` | One high interval of 2200 ms from signal 89. |
| `A5` | Controller rules | `markers`, `waits`, `order`, `spacing` | `markers`: the UART log has the 14 `TRACE_CHECK` markers in order, each ending in 1, and every other `TRACE_*` line is well formed. `waits`: exactly three `TRACE_WAIT` lines, one each for door, light and lock, each with code 0. They are not required to be in order. `order`: each pulse starts at or after the previous pulse ends, in the order GPIO25, 27, 32. `spacing`: the pulses are at least 2.05 s apart. |

The six pulse checks, for `A2` to `A4`:

- `one-pulse`: the pad has exactly one high interval, and it ends before the run does.
- `width`: the pulse is within one RMT tick (3.125 µs) of its expected width.
- `peripheral-timed`: the closing edge was timed by the peripheral, not by a CPU write.
- `source`: every edge on the pad comes from that pad's signal.
- `uninterrupted`: no other event on the pad lies between the opening and the closing edge.
- `returns-low`: the pad is low after its pulse.

The expected widths and the signal numbers are constants in the code. The checks compare the pins with those constants. They do not read the design.

### What the pulse command writes

When the first run was observed and its pin tap decodes, the command stores two files under the store directory:

- the evidence record, at `projects/<project>/firmware-evidence/<sha256>.json`;
- the first run's pin trace, at `projects/<project>/pin-traces/<sha256>.json`.

The store directory is `$TRACE_HOME` if you set it, or `.trace` in the current directory. The file name is the SHA-256 digest of the content. The command stores a record even when the gate blocks it, so the record shows what was run and why the gate blocked. It never writes design evidence and never changes the design.

The image must carry the pulse generator model. An image without it fails the pulse scenarios.

The command prints one JSON object with these keys:

- `record_sha256`: the digest of the stored record;
- `stored`: whether the record was stored;
- `gate`: the gate `firmware-pulses`, with `gate`, `passed`, `blockers` and `steered`;
- `scenarios`: each scenario's `id` and `passed`;
- `outcomes`: each run's launch status, one per run: `ended`, `exited` or `timed-out`;
- `not_evidence_for`: the list of things no firmware record is evidence for, which the record also carries;
- `source_commit_verified`: the subject's value, which is true only when both flags of the fixture build's record are true, and `false` when the record says so;
- `subject_kind`: the kind of the subject, `fixture` for a fixture build.

The command exits with:

- `0` when the gate `firmware-pulses` passed;
- `1` when the gate is blocked;
- `2` when the command refuses its input, or cannot run at all, for example when Docker is missing, or when the build directory has no build record. The message on standard error gives the reason. For an unexpected failure it may be only the name of the error.

### Run length

For the commands in this guide the emulator accepts a virtual-time bound from 1 ns to 900 s. The pulse command uses 12 seconds. Each launch also has a wall-clock limit of 300 seconds. Neither value has a command option.

### What "unobserved" means

A run is unobserved when its launch facts differ from the facts the command expected: the seed, the `icount` and RTC options, the run length, the runtime, the image identifier, the flash size and the eFuse hash. A run is also unobserved when its tap cannot be decoded. The command then replaces that run with a placeholder in which every pad is unknown and no event exists. The placeholder fails the `complete` check, so the gate is blocked. If the first run is unobserved, the command does not store the record and prints `"stored": false`.

## Fault acceptance

This section describes legacy garage fault acceptance. The fault acceptance runs the fixture with one scheduled event for each case, several times, and reads what the model recorded. It produces firmware evidence for the design gate `firmware-faults`. Each garage case schedules one event on the fixture's GPIO25 trigger: a reset, a stall, a brown-out, or a register write (a poke).

### The fault command

```sh
uv run tracecad esp32 accept-faults \
  --project garage-controller \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

| Argument | Required | Meaning |
|---|---|---|
| `--project` | yes | The project. It needs one supported ESP32 with GPIO 25, 27 and 32 connected, or the command refuses with `the project needs one supported ESP32 with GPIO 25, 27 and 32 connected`. |
| `--fixture-build` | yes | The fixture build directory, with its `build.json`. See [the fixture build](#the-fixture-build). |
| `--fixture-sources` | yes | The directory with the three controller sources, normally `<out-dir>/sources`. |
| `--source-commit` | yes | The 40-character lower-case commit the fixture was built from. |
| `--image` | yes | The emulator image, for example `trace-emulator:local`. |
| `--qemu` | no | The emulator source directory. Default `tools/esp32/qemu`. |
| `--runs` | no | The number of runs of each case. Default `3`. The command accepts 3 to 5. |
| `--case ID` | no | Run only this case. Repeat the option for more cases. The record then lacks the other cases, and the gate is blocked for each missing case. Without it, all 17 cases run. |

The command prints the same keys as the pulse command, and the gate's `closures` list as well: the closure rows of the scenarios. Its exit status is the same as the pulse command's.

### What a fault run does

For each selected case, the command runs the fixture the number of times given by `--runs`. Each run starts a container from the emulator image with no network. It flashes the fixture image into a 4 MiB flash file and loads a synthetic eFuse MAC, as the pulse acceptance does. It runs the emulator for a virtual time of 20 seconds with the case's schedule. The schedule is `gpio25=H+125000000:<action>`: the action is applied 125 ms after GPIO25 is first driven high. A run's pin tap is read back and decoded. A run whose tap cannot be decoded has no trace, and its checks do not pass.

The record is stored when at least one case's first run was observed. Otherwise the command prints `"stored": false`. A failure of one case is that case's: the other cases are still checked and stored. The record is stored even when the gate blocks it. The first run's pin trace of each observed case is stored beside the record.

Each run has a launch deadline of 300 seconds of wall-clock time, as the pulse acceptance does.

### The fault cases

The case id is the scenario id, and it is also the name of the case's closures. The intervention for each case has the id `<case id>-fault-0-<action>`. Its kind is `guest-state` for a poke and `environment` for the others.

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

A reset case has a reset kind in its action. `dig`, `mwdt0-sys`, `mwdt1-sys` and `rtcwdt-sys` reset both CPUs and the digital peripherals (mask 7); `mwdt0-cpu` and `mwdt1-cpu` reset one CPU; `rtcwdt-rtc` and `poweron` reset the whole chip, RTC domain included (mask `f`). `poweron` resets the whole chip at once; a time in which the enable pin is held low is written with the [`E` lines of the lab script](../tools/esp32/qemu/README.md#patch-0020-chip-enable-and-supply-e-and-v-lines-of-the-lab-script). The watchdog kinds select a scope and a cause; no countdown runs. A stall holds one or both CPUs until a reset that includes them.

### The fault checks

The fault scenarios have fourteen checks, in this order. The first six are checks that every fault scenario carries; `complete` and `modelled` are decided by the fault code, not by the pulse checks of the same name.

| Check | Passes when | Fails when | Unknown when |
|---|---|---|---|
| `runs` | There are at least three runs. | There are fewer. | Never, in practice. |
| `complete` | Every run ended and its tap was read in full. | Any run did not end, its tap is truncated or cut short, or it has no tap. | Never. |
| `modelled` | No run has an unmodelled record. | Any run has an unmodelled record. | A run's observation is incomplete and no run has an unmodelled record, so the absence of a write is not shown. |
| `pins` | The tap covers GPIO 25, 26, 27 and 32, in that order. | The pins differ. | A run has no decoded tap. |
| `trace-digest` | The first run's trace has a digest. | It has none. | Never. |
| `shape` | At least three runs have the same pin-trace shape. | The runs differ in shape, or there are fewer than three runs. | Never. |
| `fault` | The declared fault is valid. | The declared fault is not valid. | Never. |
| `fired` | Each run has exactly one fault mark, for the scheduled entry, and the mark matches the trace. | A run has no mark, or the mark does not match its trace. | Never, in practice. |
| `trigger` | Each run fired at its deadline or at most 7 ns after it. | A run fired before its deadline or more than 7 ns after it. | Never, in practice. |
| `trigger-pad-high` | The closures can be computed on the trigger pad and the other watched pads, from their states before the action. | The trigger pad or a watched pad was high at the start, or the closures cannot be computed. | Never, in practice. |
| `action-observed` | A reset case has exactly one reset record, of the kind's scope and causes, and no other reset inside the pair. A poke has a write to the declared pad inside the pair. A stall or brown-out case has no reset inside its pair. | The records inside the pair do not match the action. | Never, in practice. |
| `closures-agree` | Every run gives a closure list, and every list matches the first run's in length, fault name, pin, and whether each closure ended. | Any run differs. | Never. |
| `closure-rows` | The first run's closure rows fit the record's limit of 256 rows. | There are more rows. | Never. |
| `sequence` | Every run's fault sequence equals the first run's, in order. | Any run's sequence differs. | Never. |

"Never, in practice" means that the check is `unknown` only when a scenario has no run at all. The command always runs three or more, so a check is then either `pass` or `fail`.

The `trigger` check uses the deadline of the schedule: the trigger's time for a time trigger, and for a pad trigger the rise that the fault device counted, plus the offset. The tap counts every rise, so a reset that drives the pad high can move the deadline; the check's code notes that a difference of more than 7 ns can then fail it.

### What a closure row is

A closure is a span in which a watched pad (GPIO25, 27 or 32) is driven high. It starts when the pad becomes high and ends at the first later low or high-impedance level. A closure row has:

- `fault`: the case id;
- `gpio`: the pad;
- `closure_ns`: the duration of the closure, or `null` when the pad was still high at the end of the run;
- `window_ns`: the time from the closure's start to the end of the run.

The rows come in this order: first the closure in progress on the trigger pad just before the action's begin record; then the closures in progress at that point on the other watched pads; then every closure that starts at or after the begin record on a watched pad, by start time and then by pad.

The unknown level, written `X`, does not end a closure. A watched pad that goes from low or high-impedance to unknown at or after the begin record is treated as possibly still closed. Its row's fault name carries the suffix ` (pad state unknown)`, and that closure ends at the next low or high-impedance level. Before the begin record, an unknown level starts nothing.

The rows of a scenario come from its first run only. They are published only when that run ended, its tap was read in full, and the rows fit the limit of 256. A first run that did not end, or whose tap was cut short, publishes no rows, whatever the other runs show.

### What a completed run is

A fault run is complete when it ended by itself, its tap was read in full, and it has no unmodelled record. The `complete` check requires the first two conditions, and the `modelled` check requires the third.

A completed run is an observation of the model and the fixture under one scheduled event. It is not a safety result. The fault acceptance does not answer a safety question. Its records report what the model recorded.

A pair of boundary records, `F begin` and `F end`, with nothing between them, shows that the action wrote nothing to the tap. It does not show that the action had no effect. It does not show that a CPU halted, that the access point changed state, or that the brown-out had a response: the firmware may act later, outside the pair.

### What to expect from a real run

A model that meets something it does not implement writes an unmodelled record, a `U` line in the pin tap. The `modelled` check then fails, the scenario does not pass, and the `firmware-faults` gate lists the scenario among its blockers. A record that holds such a write is blocked. That is the gate reporting that the model does not cover the case. The model does not let a run pass by silence.

With the present patches one case writes unmodelled records, `A7-mwdt0-cpu`. `A8` and `A9-end-marker` did with older images.

`A7-mwdt0-cpu` resets the PRO CPU alone. The APP CPU goes on with its program, while the ROM loads the bootloader over a part of it and the bootloader switches its flash cache off. The APP CPU then runs away: it executes what the memory holds, and writes into the peripheral registers. The model reports the writes that it does not implement, and the relay pads read `X`. So `modelled` fails, and the `firmware-faults` gate is blocked for any record that holds this case. That is the gate working: what a chip does here depends on the contents of its memory. ESP-IDF v4.4.7 sets up no watchdog with this action; its watchdogs reset the digital part or the whole chip. An emulator image built before patch 0022 passes the case, because there the runaway CPU sets the software reset bit before it writes to a register that is not modelled. See [the patches](../tools/esp32/qemu/README.md#patches-0025-and-0026-a-runaway-cpu-does-not-stop-the-emulator).

`A8`, the brown-out (`brownout`), trips the detector, which ESP-IDF enables at every start. ESP-IDF's handler prints `Brownout detector was triggered` and restarts the chip with CPU resets. These do not touch the pads or the RMT, so the relay pulse that is being sent goes on during the restart. Its rest takes longer, because the RMT runs on half its clock until the bootloader selects the PLL again. ESP-IDF's start-up code resets the RMT before the application's own code runs, and that would cut the pulse. In the emulator the pulse ends before that: the first closure of GPIO25 lasts 375 ms instead of 250 ms. The clean result depends on how late that reset comes, 335 ms after the restart. In a build with a faster start it comes after 65 ms and cuts the pulse after 190 ms, the model reports `U rmt`, and `A8` fails `modelled`. A board's start has other times, so its closure has another length, and only a measurement settles it; see [the patch](../tools/esp32/qemu/README.md#patch-0024-rmt-transmissions-follow-the-apb-clock). An emulator image built before patches 0021 and 0024 reports `U rtc_cntl` and `U rmt`, and `modelled` fails. Build the image again.

The action of `A8` declares no supply voltage. So the case shows what the firmware does when the detector trips, and nothing about the flash. ESP-IDF's detector trips below 2.43 V by default, its handler runs from the flash, and the flash is specified from 2.7 V. Written as a dip to 2.4 V with `V` lines of the lab script, the same case gives the same pads and one unmodelled record, `U flash_supply`, so `modelled` would fail. See [the patch](../tools/esp32/qemu/README.md#patch-0021-the-brown-out-detector).

`A9-end-marker`, the end-marker poke (`rmt.end_marker.0=0`), writes the channel's memory while the channel transmits, and the model covers that write. The driver ends a transmission with two end markers. The poke removes the first, so the transmission ends at the second, one tick (3.125 µs) later, and the pulse on GPIO25 keeps its width. An emulator image built before patch 0019 reports the write as `U rmt`, and `modelled` fails. Build the image again; see [the patch](../tools/esp32/qemu/README.md#patch-0019-rmt-memory-written-while-a-channel-transmits).

If the runs of a case differ, the `shape` and `sequence` checks fail, and the gate names the case in its blockers (for example `Scenario A7-mwdt1-cpu check shape is fail.`). The gate reports the case; it does not pass it. With an emulator image built before patch 0014 this happens in `A6-app` and `A7-mwdt1-cpu`: about every second run held an extra reset by the boot watchdog, which came from the emulator and not from the firmware. Build the image again; see [the patch](../tools/esp32/qemu/README.md#patch-0014-no-time-skip-before-a-reset-is-applied).

## Reading a result

A record is a statement about one firmware build, one emulator and one set of runs. Read it in this order.

**The method label.** The record's `method` says what produced it. For the pulse and fault acceptances it is `emulated-peripheral`. The Lab shows the sentence "Fixture firmware with the real IDF driver on Trace's patched emulator, no network." Read that sentence as the scope of the evidence. A network record has the method `emulated-system`, and the Lab shows the sentence "Firmware image on Trace's patched emulator with a simulated network."

**The interventions.** The record lists every change made to the emulator or to the system under test that a real board would not have. The pulse acceptance lists six environment interventions: `synthetic-efuse`, `rng-seed`, `icount`, `rtc-base`, `flash-image` and `emulator-image`. The last one names the image identifier that ran. The fixture build's record is listed as a `build-record` intervention. The fault acceptance adds one intervention for each case, and a poke case's intervention is `guest-state`. Each intervention has a kind, which [firmware evidence](firmware-evidence.md#interventions) describes.

**The pin trace.** Each run's pin tap decodes to a pin trace. The trace holds:

- `initial`: the state of each pin at power-on, as `drive` and `pull`;
- `events`: each change of a pin's state. An event has `t_ns` (virtual time in nanoseconds), `gpio`, `drive`, `pull`, `source` and `timed_by`;
- `audits`: for each pin, the number of audited guest writes, including unchanged
  digital hold clears;
- `resets`: each reset, with its scope, its cause and `injected_by`.

A `drive` is `high`, `low`, `hiz` (not driven) or `unknown`. A `pull` is `none`, `up`, `down` or `unknown`. `source` names where the level comes from. The emulator's README gives examples: `gpio`, `sig87` for a peripheral signal, and `iomux0` for function 0. `timed_by` is `peripheral` when a peripheral's own timing caused the change, and `cpu` when a guest register write did.

An unknown level, written `X`, means the model cannot state the pad's state. The model reports `X` where the documentation disagrees, where the state depends on hardware it does not model, or where a pad is held. It never picks a level. Checks do not read `X` as a pass. The `idle-driven-low` check requires a low level, and the co-simulation refuses any window that contains an unknown level. Treat an `X` on a pin you care about as a question the emulator cannot answer.

Patch 0029 tags a known clear-to-clear `DIG_PAD_HOLD` write as `W ... hold-clear`.
It counts in the pin's audit and therefore prevents an unused-pin check from
passing. Only the first effective configuration time used by the boot-reset check
excludes it; other `rtcio` writes remain configuring writes. See the
[tap contract](../tools/esp32/qemu/README.md#patch-0007-pin-tap-trace-tap-1).

For modeled output pads, reset output-disable can establish high impedance
without making unknown register bits or pulls known. `reset-pad` identifies a
reset-owned high-impedance state with no pull; `reset-oe` can have a known or
unknown pull. The decoder validates reset-pad provenance, including matching
causes for a digital reset.

**The resets.** A reset record carries three things. The scope says which reset domains it reached. The cause is the decoder's name for the reset cause. `injected_by` names the source of the reset: `firmware`, `circuit` or `test`. The boot check requires the reset to be injected by `firmware`. The scopes are:

| Scope | Meaning |
|---|---|
| `power-on` | The power-on reset (mask `f`). |
| `digital` | The digital reset (mask `7`). |
| `pro-cpu` | The PRO CPU reset (mask `1`). |
| `app-cpu` | The APP CPU reset (mask `2`). |
| `cpus` | Both CPUs (mask `3`). |
| `mask-<hex>` | Any other mask, written in hex. |

The cause is the PRO CPU's cause when the PRO CPU bit is set, and the APP CPU's cause otherwise. A boot reports one `app-cpu` reset, which starts the second core. The power-on record at time zero is the start of the run and is not a reset.

**An unmodelled record.** When the firmware, or a scheduled action, writes something the model does not implement, the tap records an unmodelled write. The run then fails the `modelled` check, and the gate is blocked. The emulator's README lists the writes the model reports and the writes it does not.

## The Lab view

The Lab page shows firmware evidence in a section of the page. The section lists the pulse, fault and network records of every project, with their pin traces. The view is read-only. The browser cannot run firmware; it reads what the command stored. The server answers two requests:

- `GET /api/projects/{name}/lab/firmware` lists the records, newest first, with their gates, scenarios, interventions and the reasons some files are hidden;
- `GET /api/projects/{name}/lab/pin-traces/{sha256}` returns one pin trace for the chart. It answers for any project.

For each record, the view shows:

- the record's method sentence, its subject and its target;
- the gates, with one badge each. "Met in emulation" is shown when a gate passed on an emulated method. "Blocked" is shown when the gate has blockers. For the fault gate the badges are "Recorded" or "Incomplete", and a fault gate never reads as met, because it records what happened. "Met by calculation" is the badge for a calculation. No firmware gate accepts a calculation, so a stored firmware record never shows this badge;
- the scenarios, with "Pass", "Fail" or "Not verified". A scenario with an `unknown` check is "Not verified";
- the interventions, each with a sentence on what it means;
- the "Not evidence for" list;
- a list of the design items that no record can close;
- for each stored pin trace, a "Show pin trace" button. It opens a chart of the trace, a table of its intervals and its resets.

The garage circuit is driven from the host's recorded capture, not from a pin trace, unless the command in [driving the circuit simulation from a pin trace](#driving-the-circuit-simulation-from-a-pin-trace) is used. The result names its stimulus, with a digest: the capture on the default path, the pin trace on the other.

If a record has a guest-state intervention, the view says "Unmodified image, steered execution" and states that a tool wrote to the image's memory while it ran.

The Lab shows the current build as "Unknown" for every project. The server does not send a current build in this version, so the Lab does not check whether a record is for the build you have now.

What the view refuses to show, and why:

- A record it cannot read in full is hidden as a whole, with the words "not recognized by this version of the app". A partly shown record could mislead.
- A file that is not a regular file, is too large, does not parse, or whose name is not its content's digest is listed as unreadable, with the reason. A record larger than 1 MiB is refused.
- At most 64 files are read. A file beyond the 64th is listed as unreadable with the reason "too many records". The view shows at most 16 MiB of records in total.
- A pin trace whose content does not match its name is refused.

## Driving the circuit simulation from a pin trace

`tracecad lab` can drive the garage circuit simulation from the GPIO timing of a stored pin trace:

```sh
uv run tracecad lab garage-controller --settings '{"scenario": "door"}' --pin-trace <sha256>
```

`--pin-trace` needs `--settings`. The HTTP run endpoint, the MCP run and the PCBWay export drive the circuit from the host's recorded capture, not from a pin trace. The garage circuit's result from a pin trace is labelled with the trace's digest and its declaration.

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

## Scheduled faults

The fault device takes one event, `<trigger>:<action>`, and it has no access point action.

### Replay a recorded fault in the garage circuit

Use the trace digest and case ID from the same stored fault record. For
example, for a recorded stall of the PRO CPU:

```sh
uv run tracecad lab garage-controller --pin-trace "$TRACE_SHA256" --fault-case A6-pro --settings '{}'
```

The case selects the intervention even if several cases produced identical
pin bytes. The [case list](../tracecad/esp32/accept_faults.py) includes A6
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
states in that window. The diagnostic feedback example below does not make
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

### Run the diagnostic guest with electrical feedback

This local Python example needs ngspice, the trusted local emulator image
and an assembled flash for the [diagnostic guest](../firmware/esp32_guest/lab_diagnostic/).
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
result, see [firmware in closed loop with a circuit](firmware-coupling.md).

## Networked runs

A networked run starts a production firmware image in the emulator, on a simulated network. The command is `tracecad esp32 accept-network`. It takes a network suite: a directory with a manifest, the scripts that act on the network, and a judge that names the checks.

### What a networked run is

The network is a Compose project of the simulator's services. It has an MQTT broker, a time server, an emulated Wi-Fi access point, and a driver container. The driver runs the suite's scripts. It reads the firmware's UART output, talks to the broker, and writes what it observed to an observation file. The runner then reads the emulator's pin tap and the observation file. The suite's judge names the checks and gives each one a result. The command stores the result as a network record.

The network has no route to the outside. The keys, certificates and passwords are made when the simulator starts. They are synthetic, and they are not the release keys.

A networked run is good for checking what the firmware does on the network and on its UART, when a suite states those checks. The garage example checks provisioning, reconnection after a broker restart, the firmware's behaviour when the time server is silent, and its answers to three uploads it must refuse. A networked run is not a test of a real Wi-Fi network, of radio range, of the WPA2 handshake, of a real Home Assistant, of GitHub updates, or of any physical device. The record and the Lab say so.

The suite decides what is tested. The command checks only what the suite declares. A suite with fewer checks gives a result about fewer things.

### Run the garage example

The garage example is a network suite in `examples/garage-controller/network`. It has four scenarios: `provisioning`, `broker-restart`, `silent-time-server` and `update-refusals`. Its [README](../examples/garage-controller/network/README.md) describes each scenario and its files.

The command needs a project in the store. Use `garage-controller`. [Getting a first result](#getting-a-first-result) shows how to create it with `uv run tracecad demo`.

#### Build the images

Build the emulator image from the repository root, as in [the emulator image](#the-emulator-image):

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
```

Get the emulator image's ID. Then build the simulator images with Compose. The `firmware` profile needs `TRACE_ESP32_IMAGE` set to the emulator's image ID, even for a build. The build does not use that image:

```sh
docker image inspect --format '{{.Id}}' trace-emulator:local
TRACE_ESP32_IMAGE=<emulator image ID> docker compose -f tools/esp32/netsim/compose.yml --profile firmware build init driver
```

This builds the simulator image `trace-netsim:local`. The command checks for that image before it starts a launch. The simulator's services, and how the simulator runs, are described in [the simulator's README](../tools/esp32/netsim/README.md).

#### Build the production firmware

Build the production image with the build tool:

```sh
uv run --project . python tools/esp32/firmware/build.py build <firmware-source-dir> <profile> <out-dir>
```

- `<firmware-source-dir>` is the firmware repository's work tree. The tool copies it, and refuses a tree with uncommitted changes unless you pass `--allow-uncommitted`. A build from such a tree is not verified.
- `<profile>` is the profile of the board whose firmware you test. The tool ships `tinypico` and `mini`. The fixture profile, `fixture-native-rmt`, is refused here: the fixture is built with `build-fixture`.
- `<out-dir>` must be empty, and it must lie outside every git repository.

The build writes `build.json` into `<out-dir>`. Its `source_commit` is the value for `--source-commit`. The command refuses the build when the record names another commit.

Two of the garage example's scenarios need the build record to name the firmware version: `broker-restart` and `update-refusals`. `update-refusals` also needs the record's manifest target. A build that names neither is refused before any launch, with a message that names the scenario. Whenever the record names them, the command passes the firmware version and the manifest target to every scenario, whether or not the scenario needs them; a scenario's `needs` only makes one of them required.

The build record may state a toolchain, as name and version pairs. The stored subject lists it. A record that states none gives an empty toolchain.

#### Run the command

```sh
uv run tracecad esp32 accept-network \
  --project garage-controller \
  --suite examples/garage-controller/network \
  --build <out-dir> \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

| Argument | Required | Meaning |
|---|---|---|
| `--project` | yes | The project in the store. The command checks that it exists. |
| `--suite` | yes | The network suite's directory. See [the suite directory](#the-suite-directory). |
| `--build` | yes | The production build directory, with its `build.json`. |
| `--source-commit` | yes | The 40-character lower-case commit the firmware was built from. It must be the commit in `build.json`. |
| `--image` | yes | The emulator image, for example `trace-emulator:local`. |
| `--scenario ID` | no | Run only this scenario of the suite. Repeat the option for more scenarios. Without it, every scenario runs. The gate is then blocked for each scenario that does not run. See [run a selection](#run-a-selection). |
| `--runs` | no | The number of runs of each scenario. Default `3`. The command accepts 3 to 5. |
| `--qemu` | no | The emulator source directory. Default `tools/esp32/qemu`. |
| `--compose-file` | no | A changed copy of the simulator's Compose file, or the default `tools/esp32/netsim/compose.yml`. The file is trusted like the suite: the command runs the services it describes. |

`uv run tracecad esp32 accept-network --help` lists the option names. Each scenario runs `--runs` times. Each run is a launch of its own, with a wall-clock limit. The limit is the scenario's virtual length divided by 0.6, plus 120 seconds, at most 1800 seconds. The suite sets the virtual length of each scenario in `end_ns`.

Each launch's Compose project is named `trace-net-` followed by 8 random hexadecimal digits, and the launch's directory has the same name. Before a launch starts, the command asks the container engine for containers and volumes with that project's label. Any that exist, or a listing that gives no answer, refuses the launch before anything is started. In that case the command runs no teardown for that name, so another run's project is never touched. The run's `launch_id` stays the full UUID in the record.

The command refuses its input before it launches anything. It refuses a test-key build, a build without its record, a scenario whose needs the build does not meet, and a selection with an id the suite does not have. It also refuses when the container engine cannot see the launch directory: each launch makes a private directory under `~/.cache/trace-esp32`, or under the directory named by `TRACE_ESP32_RUNS`, and the engine must be able to see it. The engine must also see the checkout directory that holds the Compose file, not only the launch directory: the services mount files from it, such as `emqx.conf`, and without that the engine reports a mount error. A refusal prints a message on standard error and exits with status 2.

#### What the command prints

The command prints one JSON object on standard output. Its keys are:

- `record_sha256`: the digest of the record;
- `stored`: whether the record was written to the store;
- `gate`: the gate `firmware-network`, with `gate`, `passed`, `label`, `blockers` and `steered`;
- `scenarios`: each scenario's `id` and `passed`;
- `outcomes`: one entry for each run, in order. An entry is the scenario id and the launch status, as `provisioning:ended`. An entry also carries a reason when the run's observation file was missing or rejected: `observations-none` or `observations-rejected`;
- `not_evidence_for`: the list of things the record is not evidence for, including the limitations of the suite;
- `source_commit_verified`: whether the build record verifies the commit;
- `subject_kind`: the subject's kind, `production-image` or `profile-image`;
- `observations`: one digest for each run's observation file, in order.

On standard error the command prints three kinds of message. A driver that exits with a non-zero status has its last 20 lines printed under a header that says they are not evidence and are not stored. Those lines go to the terminal of the person who runs the command only. The command does not check them for credentials. The container engine also keeps the containers' last output, up to 1 MiB each, until the containers are removed. A teardown that cannot be confirmed prints the commands in [teardown not confirmed](#teardown-not-confirmed). A launch that cannot start prints its reason, and when its teardown is also not confirmed, the same commands follow that reason. An interrupted launch whose teardown is not confirmed prints the same commands.

#### Exit codes and stored files

The command exits with:

- `0` when the gate `firmware-network` passed;
- `1` when the gate is blocked. The record may still be stored; the `stored` key says whether it was;
- `2` when the command refuses its input or cannot run. No record is stored in that case. If writing to the store fails partway, observation files without a record can remain.

The record is stored when every launched scenario's first run has a pin trace, and at least one run's observation file was accepted. When it is stored, the command writes three kinds of file under the store directory, which is `$TRACE_HOME` or `.trace`:

- the record, at `projects/<project>/firmware-evidence/<sha256>.json`;
- the first run's pin trace of each scenario, at `projects/<project>/pin-traces/<sha256>.json`;
- each accepted run's observation file, at `projects/<project>/firmware-observations/<sha256>.jsonl`.

The record's fields are described in [the network record](firmware-evidence.md#the-network-record).

#### Run a selection

A selection runs only the scenarios you name, each the number of times `--runs` gives:

```sh
uv run tracecad esp32 accept-network \
  --project garage-controller \
  --suite examples/garage-controller/network \
  --build <out-dir> \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local \
  --scenario provisioning --scenario silent-time-server
```

The gate stays blocked after a selection. The record names every scenario of the suite, not only the ones you ran. The gate requires each named scenario exactly once. So for each scenario you did not run it reports `Scenario <id> must appear exactly once.`. The command exits with `1`, and the record is stored when the storage rules above hold.

A selection is a way to repeat part of a suite while you work on it. It is not evidence for the whole suite. A gate passes only when a record holds every scenario of the suite, each with every check passing.

### Write a suite for your own board

A network suite is a directory. The command loads it, runs its driver in the simulator's containers, and judges the runs with its `judge.py`.

#### Trust

A suite is code. Its `judge.py` runs in the `tracecad` process on your machine, when the command loads it. Its `driver/` files and `acl.conf` run inside the simulator's containers. Use only suites you trust, in the same way that you use firmware and images.

#### The suite directory

The command reads these files from the directory. All five are required:

- `suite.json`: the manifest;
- `acl.conf`: the broker's access rules;
- `judge.py`: the judge, with a function `judge`;
- `driver/__init__.py`: the driver package, which may be empty;
- `driver/script.py`: the scripts, and the names the driver needs.

Other files in the directory, such as more driver modules, are allowed. The directory may hold at most 64 regular files, with at most 1 MiB in all. Links and other special files are refused. A `__pycache__` directory is ignored. The command copies the suite before it launches anything, and the copy is what runs. A change to the suite after the copy does not affect a run in progress.

The suite's digest is the SHA-256 of its files, their relative paths and their contents, sorted. The digest of `driver/` is computed the same way over those files alone. The record names both.

#### suite.json

`suite.json` is a JSON object. It has no other keys than the ones below. Each key has the type given, and a value of another type refuses the suite.

| Key | Type and limits | Meaning |
|---|---|---|
| `schema` | the text `trace.network-suite/1` | The format. |
| `id` | lower-case letters, digits and hyphens, starting with a letter or digit, at most 64 characters | The suite's name. The record stores it. |
| `title` | printable text, 1 to 128 characters | The suite's title. |
| `device_host` | letters, digits, dots and hyphens, at most 253 characters, not starting or ending with a dot or hyphen | The name the device uses on the network. The device's certificate has this name. |
| `pins` | a list of 1 to 40 different GPIO numbers, each from 0 to 39 | The pins the emulator's pin tap records. |
| `scenarios` | a list of 1 to 16 scenarios, with different ids | The scenarios. |

Each scenario is an object with these keys:

| Key | Type and limits | Meaning |
|---|---|---|
| `id` | as for the suite's `id` | The scenario's name. The driver's `SCENARIOS` must have a function with this name. |
| `title` | printable text, 1 to 128 characters | The scenario's title. |
| `end_ns` | an integer above 0 and at most 900000000000 (900 seconds) | The emulator's virtual run length, in nanoseconds. |
| `ntp_silent` | `true` or `false` | `true` makes the time server accept requests without answering, for the whole run. |
| `controls` | a list of `stop-broker` and `start-broker`, in the order they run | The control actions the driver asks for, in order. A run may perform at most 8 control actions. |
| `boots` | an integer of at least 1 | The number of boot episodes the pin tap must show. The first boot is one. Each more boot needs a group of restart resets. |
| `checks` | a list of 1 to 32 check names, each as an `id`, with different names, none of them one of the seven common check names (`runs`, `complete`, `tap`, `controls`, `resets`, `driver-identity`, `ap-handshake`) | The checks the judge returns, in this order. |
| `limitation` | printable text, 1 to 1024 characters | The sentence that the record carries as a limitation of this scenario. |
| `needs` | optional: a list of `firmware_version` and `manifest_target`, with no repeats | What the build record must name. Without the build's value, the command refuses the scenario before it launches. |

The loader rejects a key that is not in the list, and a value of another type. `end_ns` must be an integer. A boolean does not count as an integer here.

#### The driver script

`driver/script.py` is the module the driver container imports. It must provide these names. The names may be imported from other modules, as the garage example does.

- `SCENARIOS`: a dictionary from each scenario id to a function that takes one argument, the context.
- `SUBSCRIPTIONS`: a tuple of MQTT topic filters. The observer subscribes to them when it connects, as the account `observer`.
- `classify_uart(raw)`: takes one UART line as bytes, and returns a pair: a class name and a dictionary of fields. The class name is text of printable ASCII. A line the suite does not count returns the class `other`.
- `view_message(message)`: takes one message that the observer received. It returns a pair: a topic label and a payload value. Return `("other", None)` for any message the suite does not count. The label is printable ASCII of at most 128 characters. The value is `null`, a boolean, an integer, a printable ASCII string of at most 128 characters, or a list or object of those, nested at most three levels.

The core treats the reset banner and the boot lines of the ESP32 ROM on its own. They reach the observation file as the class `boot`, and the suite does not need to classify them.

The context, `ctx`, has these parts:

- `ctx.scenario`: the scenario's `id`, `end_ns`, `suite_sha256`, `firmware_version` and `manifest_target`. The last two are `None` unless the scenario lists them in `needs`.
- `ctx.device_host`: the suite's `device_host`.
- `ctx.deadline`: the time, on the monotonic clock, when the run stops. `ctx.clock()` returns the monotonic clock, and `ctx.sleep(seconds)` sleeps.
- `ctx.wait_until(predicate, timeout_s, what)`: calls `predicate(limit)` until it returns a true value. It raises `StepTimeout` at the timeout or at the run's stop time, whichever comes first.
- `ctx.step(name)`: writes a `step` row. A name is at most 40 characters: lower-case letters, digits and hyphens.
- `ctx.expect(mark, classes, timeout_s, what)`: waits for a UART line whose class is one of `classes`, among the lines after index `mark` of `ctx.lines`. It returns that line.
- `ctx.send(data, cls)`: sends bytes on the UART. It writes a `uart-sent` row after the send succeeds.
- `ctx.ask(data, sent_cls=..., answer_cls=..., window_s=..., what=...)`: sends a line and returns the answer that arrives within `window_s` of the send. An answer that arrives later is written as a row, and it satisfies nothing.
- `ctx.wait_reset_banner(mark, timeout_s, what)`: waits for a reset banner after index `mark`.
- `ctx.publish(topic, payload, qos=0, retain=False)`: publishes as the observer, and writes an `mqtt-sent` row.
- `ctx.follow(topic)`: subscribes the observer to one more topic, on its live connection.
- `ctx.request_control(action)` and `ctx.wait_control(n, action)`: ask the runner to stop or start the broker, and wait for its reply.
- `ctx.await_end()`: waits until the emulator's UART closes, then writes the step `emulator-ended`.
- `ctx.observer.record(kind, at=..., **fields)`: writes a row of a kind the suite defines. The kind and the fields follow the rules of the observation file. The kinds `start`, `step`, `control`, `end` and the core's own kinds are reserved.
- `ctx.lines`, `ctx.seen` and `ctx.events`: the UART lines, the messages and the session events received so far. `ctx.pump()` writes what has arrived, and returns the time of that cut.
- `ctx.secrets`: the run's credentials and file paths. Each run stops if an observation row would contain one of the four credential values.

The time rules for the driver are these:

- A wait never goes past the run's stop time. The stop time is the scenario's virtual length divided by 0.6, plus 60 seconds of wall time.
- `ctx.ask` sends its request only when the whole answer window fits before the run's stop time. If it does not fit, the request is not sent, and the run stops.
- An answer counts only when its line arrives within the window.
- The durations a suite uses are its own. The runner's own waits are in `netsim/timing.py`, and the [simulator's README](../tools/esp32/netsim/README.md#time-rules) lists them.

The observation file records host time. Its times are not the emulated device's clock.

#### acl.conf

`acl.conf` is the broker's access file, in the broker's rule format. Each rule is a term that ends with a full stop, and a rule may run over several lines, as the garage example's does. `init` writes the file into the broker's secrets directory. Two accounts are used:

- `device`: the account the firmware connects with. Its rules must allow what the firmware publishes and subscribes to.
- `observer`: the account the driver connects with. Its rules must allow the driver's subscriptions and the topics the driver publishes.

End the file with a rule that denies everything else. The garage example's `acl.conf` shows the form.

#### judge.py

`judge.py` defines `judge(scenario_id, run)`. It returns a list with one `Check` for each name in the scenario's `checks`, in the same order. `Check` is imported from `tracecad.esp32.suite`:

```python
from tracecad.esp32.suite import Check
```

A `Check` has a `name`, a `status` and a `detail`. The status is `pass`, `fail` or `unknown`. A judge that cannot tell says `unknown`, not `pass`. The detail is printable text. It is cut to 300 characters.

If the judge raises an error, or returns a list that does not match the scenario's checks in name and order, every check of that scenario becomes `unknown`, with the detail "The suite's judge did not return its declared checks."

The `run` argument has these parts:

- `run.scenario`: the scenario's id.
- `run.rows`: the observation rows of the run, in order, as read-only mappings. The first row is the `start` row and the last is the `end` row, when the file has one. Each row has `kind` and `t_ns`, and the other keys the observation file lists.
- `run.trace`: the decoded pin tap, or `None` when the tap could not be decoded. Its `trace` attribute is the pin trace. The pin trace has `events`, with `t_ns`, `gpio`, `drive`, `pull`, `source` and `timed_by`; `resets`, with `t_ns`, `scope`, `cause` and `injected_by`; `initial`; `audits`; and `duration_ns`.
- `run.end_ns`: the scenario's virtual length.
- `run.ntp_silent`: the scenario's `ntp_silent`.
- `run.actions`: the control actions the run performed, as pairs of the action and its exit code.
- `run.firmware_version`: the build record's firmware version, or `None`.

A judge sees only these values. It does not see the files, the credentials or the build record.

The judge runs after every run. The runner counts a `pass` only for a run it accepts. A run that is not accepted cannot make a check pass. The runner changes such a `pass` into `unknown`. An accepted run is one whose launch is `ended`, whose observation file was accepted, whose tap is complete, whose control actions are the ones the scenario lists, and whose start line names the suite and the driver. It is also one that has no fault in its tap and that did not repeat a launch identity. A `fail` is kept even for a run that is not accepted.

#### A minimal suite

This is the smallest suite the loader accepts for one scenario. The device prints `READY` on its UART, then publishes a message on `sensor/state`. The suite has one check, `state-published`. The layout follows the simulator's test fixture in `tools/esp32/netsim/tests/suite`.

Example `suite.json`:

```json
{
  "schema": "trace.network-suite/1",
  "id": "sensor-board",
  "title": "Sensor board network suite",
  "device_host": "sensor-board.local",
  "pins": [4],
  "scenarios": [
    {
      "id": "hello",
      "title": "Hello",
      "end_ns": 5000000000,
      "ntp_silent": false,
      "controls": [],
      "boots": 1,
      "checks": ["state-published"],
      "limitation": "The state message is the device's own publication, as the emulated firmware sends it."
    }
  ]
}
```

Example `acl.conf`:

```text
{allow, {username, "device"}, publish, ["sensor/state"]}.
{allow, {username, "observer"}, subscribe, ["sensor/#"]}.
{deny, all}.
```

Example `driver/__init__.py`:

```python
"""The sensor board's driver: the scripts the simulator runs."""
```

Example `driver/script.py`:

```python
"""Scripts of the sensor board suite. Each script acts, observes and records; it does not judge."""

from netsim.context import Context

SUBSCRIPTIONS = ("sensor/#",)
STATE_TOPIC = "sensor/state"


def classify_uart(raw: bytes) -> tuple[str, dict]:
    if raw.strip() == b"READY":
        return "ready", {}
    return "other", {}


def view_message(message) -> tuple[str, object]:
    if message.topic == STATE_TOPIC:
        return STATE_TOPIC, message.payload.decode("ascii", errors="replace")
    return "other", None


def _hello(ctx: Context) -> None:
    ctx.expect(0, {"ready"}, ctx.deadline - ctx.clock(), "ready")
    ctx.step("ready")
    ctx.wait_until(lambda limit: any(item.topic == STATE_TOPIC and item.received_at <= limit
                                     for item in ctx.seen),
                   ctx.deadline - ctx.clock(), "state")
    ctx.step("state-seen")
    ctx.await_end()


SCENARIOS = {"hello": _hello}
```

Example `judge.py`:

```python
"""Judge the sensor board's observations. Runs on the host, after the runs."""

from tracecad.esp32.suite import Check


def judge(scenario_id, run):
    seen = any(row["kind"] == "mqtt" and row.get("topic") == "sensor/state" for row in run.rows)
    if seen:
        return [Check("state-published", "pass", "The state message was observed.")]
    return [Check("state-published", "fail", "No state message was observed.")]
```

The driver's waits in this example stop at the run's stop time, so the example sets no durations of its own.

#### The common checks

The runner adds seven checks to every network scenario. They come before the suite's own checks in the record, and the gate requires them in this order. The runner decides each common check from the launch, the observation file and the pin tap. The suite's judge does not decide them.

| Check | Passes when | Fails when | Unknown when |
|---|---|---|---|
| `runs` | There are at least three runs, each with its own launch identity. | There are fewer than three runs, or a launch identity repeats or is malformed. | Not used. |
| `complete` | Each run ended by itself, its observation file was accepted with its `end` row, and its teardown was confirmed. | A run's status is not `ended`, its observation file was missing or rejected, the file has no `end` row, or its teardown failed. | Not used in practice. |
| `tap` | The pin tap was read in full, decodes at the scenario's `end_ns`, is not truncated, and has no unmodelled write. | The tap was not read in full, could not be decoded, decodes at another bound, is truncated, or has an unmodelled write. | Not used in practice. |
| `controls` | The control actions performed are the scenario's `controls`, in order. Each was requested, performed and done, and each exited with 0. | The actions differ from the list, the control lines differ from the actions, an action exits non-zero, or more than 8 actions ran. | The observation file is missing. |
| `resets` | The tap shows the first boot as the APP CPU reset with cause `SW_CPU`. For each later boot it shows one or more resets of one CPU with cause `SW_CPU`, then the reset of the other CPU. Which CPU comes first depends on the core that asked for the restart. Every reset is injected by the firmware. | A reset was injected by the circuit or the test, the first reset is not the boot, a restart group has another cause, or there are other resets. | The observation file or the tap is missing. A run that did not complete, and shows too few resets, is also `unknown` rather than `fail`. |
| `driver-identity` | Every run's start line names the driver digest that the record names, and the suite's digest. | A start line names another suite or another driver. | No driver digest is known, which happens when no run was accepted. |
| `ap-handshake` | The emulator announced its handshake report, and a completion lies after the last reset and before the run's bound. | The report announced no completion, or none lies after the last reset and before the bound. | The image did not announce its report, or the tap has no reset. |

The scenario's check is `pass` only when every run passes it. A `fail` in any run makes it `fail`. An `unknown` in any run makes it `unknown` when no run fails it. The check's detail names the first run that gave that result.

#### Teardown not confirmed

Each launch removes its containers and its volumes when it ends. Compose can fail to do so. The runner then kills the project and tries the removal again. If the removal still cannot be confirmed, the command prints a message on standard error that begins with `Compose project <name> may still be running: its teardown was not confirmed`. The message names the project, which starts with `trace-net-`, and it lists these commands:

```sh
docker ps -a --filter label=com.docker.compose.project=<project>
docker volume ls --filter label=com.docker.compose.project=<project>
docker rm -f <container>
docker volume rm <volume>
```

Run the two listing commands with the project name from the message. Then remove each container and each volume they show.

The launch's observations and tap are not used when its teardown is not confirmed. The scenario's `complete` check fails, and the gate is blocked. The other runs still run, and the record is still stored when the storage rules allow it.

If the teardown is confirmed but the launch's directory cannot be removed, the command prints the directory and what remains in it. Remove that directory by hand.

The size of a launch's directory is bounded for each file, not in total. A container that is itself hostile can fill the disk. Use only trusted suites and images.

### Limits of networked results

- **Not hardware.** A networked run does not say anything about a physical board, its radio, its supply or its contacts. The record lists the broker, the time server and the update client as simulated.
- **The suite decides what is tested.** The gate checks the record against the suite the record names. A passing gate shows that the suite's checks passed in every run. It does not show that the checks cover what the device must do.
- **Host time.** The times in the observation file are the host's clock. They are not the emulated device's clock. The pin tap's times are the emulator's virtual time.
- **A host that stops.** In a networked run the virtual time follows the host's clock while the CPUs are idle. If a busy host holds the emulator up for a few tenths of a second, the firmware's own interrupt watchdog can restart the chip. The firmware then prints `Interrupt wdt timeout`. After a longer stop only the ROM reports it, as `TG1WDT_SYS_RESET`. The `resets` check fails, and the driver may print `step timed out`. Such a run says nothing about the firmware: repeat it on a machine that is less busy. A firmware that hangs prints the same message, so if the restart comes again there, look for the cause in the firmware. The pulse, fault and co-simulation runs count instructions instead, so a stop of the host cannot do this to them.
- **One trust domain.** The simulator's services share secrets, and the synthetic keys and passwords are not the release keys. The [simulator's README](../tools/esp32/netsim/README.md#what-the-bench-does-not-protect-against) lists what the bench does not protect against.
- **Control actions.** The only control actions are stopping and starting the broker.
- **No pulse-timing check.** The common checks do not judge pulse width or edge timing. A suite that needs them must judge them in its own checks, from `run.trace`.
- **No fault is scheduled.** A networked launch schedules no fault. The command has no option for one.

## Limits

These limits are the ones the code and the tool READMEs state. Check them before you rely on a result.

- **Not hardware.** No result says anything about a physical board, its pins, its drive strength, its power-up glitches, its supply or its contacts. The design items for those are listed in [firmware evidence](firmware-evidence.md#what-only-a-measurement-can-close).
- **One model of one chip.** The emulator runs only the classic `esp32` machine. The base has no RMT or IO_MUX model; the local patches add them. In this series every model rule is `documented` or `assumed`. Read the text of an `assumed` rule in `models.json` before you rely on it.
- **Unknown levels.** A pad whose state the model cannot state reads `X`. A check does not pass on it. Look at the pin trace where a check fails on an unknown level.
- **Unmodelled writes.** A write the model does not implement fails the run's `modelled` check. The run does not pass by silence. With the present patches one fault case, `A7-mwdt0-cpu`, writes such records: it fails `modelled`, and it blocks the `firmware-faults` gate. See [what to expect from a real run](#what-to-expect-from-a-real-run).
- **Emulator timing.** The emulator runs for a short time past its virtual-time bound. In the emulator's own measurement, with a different firmware, a 400 ms bound and five runs, the clock read 444824 ns past the bound at exit. The pin tap writes nothing with a time above a run's bound, so the overrun adds no events to a trace.
- **Shape, not every timing.** Three runs with the same pin-trace shape show that the pulses repeat. CPU-timed edges can differ between runs, and three runs do not cover every timing.
- **The source.** The acceptances read the fixture build's `build.json` and refuse the run without it. They check each output file and each controller source against the hashes the record states, and they store those hashes in the subject. The record's claim about the commit comes from the build tool. The acceptances do not rebuild the firmware or check its source themselves. The network command reads the production build's `build.json` in the same way, and it does not rebuild the firmware.
- **Length.** The pulse command runs 12 seconds of virtual time, and the fault command 20 seconds, with no option to change either. A networked run's length is the suite's `end_ns`, at most 900 seconds. The co-simulation accepts at most 60 seconds of trace.
- **Fault results.** A fault record reports closure durations and answers no safety question. A fault run that is not complete is not evidence for its scenario. The networked results have their own limits, in [networked runs](#networked-runs).
