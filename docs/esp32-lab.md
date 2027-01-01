# Running firmware in the emulator

This guide covers the ESP32 firmware path: running a firmware build in an offline, patched QEMU emulator, recording what its pins did, running a production image on a simulated network, and reading the records in the Lab. An emulator result is not hardware proof. The record says so, the Lab says so, and the design gates count it as emulation only. Read [what firmware evidence is worth](firmware-evidence.md) before you use a result for a design decision.

Pulse and fault acceptance run a fixture: a small application that sends known pulses on the pins of your board. An [acceptance profile](#acceptance-profiles), stored with the fixture's source, declares its pulses, pins, markers and fault cases. One fixture needs no profile: the built-in fixture of the [controller example](../examples/garage-controller/firmware/README.md). The legacy pulse, fault and network acceptance commands and circuit coupling are for [classic ESP32](#limits). Use a [Firmware Lab scenario](#run-the-esp32-c6-fixture) for the ESP32-C6.

## Run the ESP32-C6 fixture

Build the [ESP-IDF fixture](../firmware/esp32_guest/lab_c6/README.md) and the
[emulator image](#the-emulator-image). Start the [firmware
worker](firmware-lab.md#worker-and-access) with that image. On a hosted stack
check the C6 runtime profile in `firmware_capabilities` before starting a run.

Use a project with the [reviewed ESP32-C6-MINI-1-N4 footprint and
mapping](firmware-lab.md#esp32-c6). Connect module pads 5 (GPIO2 input) and
6 (GPIO3 output) to distinct nets. Upload the three build files or a 4 MiB
raw image for the current revision. The fixture's factory app starts at
`0x10000`; use the partition table to locate the app in other builds.

Save and run the `scenario` from the `c6-mirror-split` entry in the
[stack scenarios](../tests/stack/scenarios.json) as described under
[Run a scenario](firmware-lab.md#run-a-scenario). It starts observing at
1 s of chip time, drives GPIO2 high at 5 s and low at 7 s, then ends at 9 s.
Check for a single GPIO3 high pulse between 1.8 and 2.2 s, final low and
the UART0 messages `C6 APP READY`, `C6 GPIO3 HIGH` and `C6 GPIO3 LOW`.

In the offline QEMU run with the pinned ROM ELF, GPIO3 rose at
5,006,847,888 ns and fell at 7,006,847,888 ns (a 2 s pulse). The observed
application entry was 14,692,536 ns and the emulator stopped at
9,000,000,000 ns. Holding GPIO2 low produced no pulse in a separate run.
Changing the input schedule produced 1.25 s and 0.33 s pulses.

The local hosted Compose stack passed both upload cases with the same
application entry and 9 s stop. The split upload produced the 2 s pulse above. The raw upload
case drove GPIO2 high at 4 s and low at 5 s; GPIO3 rose at 4,006,847,888 ns
and fell at 5,006,847,888 ns.

The separate `c6-release-reset` scenario holds GPIO2 high from 10 s. The
fixture prints `C6 GPIO3 RELEASED` and `C6 SOFTWARE RESET`. The 14 s QEMU run
observed GPIO3 release at 11,036,848,744 ns, software reset at 11,536,919,064 ns
and application re-entry at 11,551,619,992 ns. Check the trace and serial log
for these observations; the reset leaves its qualification result unknown.
All times in this example come from emulation.

## What you need

These prerequisites are for classic ESP32 acceptance.

- Docker, with the `docker` command on your `PATH`. The emulator and the firmware builds run in containers. Networked runs also use `docker compose`.
- Python tooling for the project, run with `uv` from the repository root.
- The emulator image, built from the emulator's source. See [the emulator image](#the-emulator-image).
- For pulse and fault acceptance: a fixture with its [acceptance profile](#acceptance-profiles), built by the build tool. See [the fixture build](#the-fixture-build).
- For pulse and fault acceptance: a project in the store with exactly one supported ESP32 whose declared pulse GPIOs are connected. [Getting a first result](#getting-a-first-result) shows the way with and without a project of your own.
- For a networked run: a production build of the firmware, a network suite, and the simulator images. See [networked runs](#networked-runs).

The commands in this guide run only on the local command line, and their limits are fixed. To run firmware from the page, by an agent or with `tracecad firmware`, for as long as you allow, see [Firmware Lab](firmware-lab.md).

## Getting a first result

To start without a project of your own, follow the [controller example](../examples/garage-controller/firmware/README.md#get-a-first-result): `uv run tracecad demo` creates its project, and its fixture needs no profile.

With a project of your own, follow these steps in order, from the repository root.

1. Choose one store for every command below and for the server. Set `TRACE_HOME` to the same directory in each, or leave it unset in each so that every one uses `.trace` in the current directory. The command-line tools and the server must read the same store.
2. Create a project with exactly one supported ESP32 in that store, and connect the GPIOs that your fixture sends pulses on. The checked-in example profile needs GPIO18 and GPIO19.
3. Build the emulator image. See [the emulator image](#the-emulator-image).
4. Write the fixture and its [acceptance profile](#acceptance-profiles), or copy `firmware/esp32_profile_example`. Commit them together in a git repository of their own, and build the fixture. See [the fixture build](#the-fixture-build).
5. Run the pulse acceptance on your project, with the fixture build, its sources and the commit. See [pulse acceptance](#pulse-acceptance).
6. Run the fault acceptance on the same project and fixture. See [fault acceptance](#fault-acceptance).
7. Start the server with `uv run tracecad serve`. It listens on `127.0.0.1:8300` by default.
8. In the web app, open your project and select the Lab tab. The firmware evidence part of the page lists the stored records. It lists the records of every project, whatever their method: pulse, fault and network records.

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
distinguishes known clear-to-clear digital hold writes in the tap.
Patch 0031 (`0031-icount-no-warp-inside-virtual-timer-callback.patch`) keeps the
clock from skipping ahead while a virtual timer is being served. Before it, a timed
UART burst to a sleeping guest armed the receive timeout, `rx_timeout_timer`, and
the clock skipped to its end, so the remaining bytes arrived late together. An
emulator image built before patch 0031 can give wrong UART input times: build it
again. See
[the patch](../tools/esp32/qemu/README.md#patch-0031-no-time-skip-while-a-timer-is-being-served).
Rebuild the image after changing the series, including when adding these patches.
These changes do not turn an emulated run into a hardware measurement.

## The fixture build

Pulse and fault acceptances run a fixture, not the production firmware. The fixture is a separate Arduino application that sends the pulses its [acceptance profile](#acceptance-profiles) declares. It is built in the environment `native-rmt`, which the build tool supplies. The fixture prints `TRACE_TARGET native-rmt`, which the pulse acceptance checks.

Build it with the build tool's `build-fixture` command, from the repository root. The build has a fetch stage, which needs network access:

```sh
uv run --project . python tools/esp32/firmware/build.py build-fixture <fixture-source-root> <out-dir> --acceptance-profile acceptance.json
```

- `<fixture-source-root>` is the top level of a clean git work tree that holds the profile and the fixture's source files.
- `acceptance.json` is the path of the profile, relative to that directory. Without `--acceptance-profile` the command builds the [built-in fixture of the controller example](../examples/garage-controller/firmware/README.md#the-fixture-build), which takes other sources.
- `<out-dir>` receives the fixture's `bootloader.bin`, `partitions.bin`, `firmware.bin` and `firmware.elf`. It also receives the profile as `acceptance.json`, and a `sources/` directory with the source files that the profile declares, under their paths, such as `sources/src/main.cpp`. And it receives `build.json`, the build record, which states what was built and what it was built from.

Pass `<out-dir>` as `--fixture-build` and `<out-dir>/sources` as `--fixture-sources`. Pass the `source_commit` value from `<out-dir>/build.json` as `--source-commit`.

The acceptance reads `build.json` from the fixture build directory before it runs. The file name is `build.json`. If the file is missing, the command refuses with the message "build record is required" and exit status 2, and it writes no record. The same exit happens when the record is unreadable, when it names another source commit than `--source-commit`, or when an output's SHA-256 is not the one the record states. It also happens when the profile or a source file is not the one the record states. When the record is valid, its digest is listed in the evidence as a `build-record` intervention.

The record's two flags decide the verification claim:

- `source_commit_verified` says whether the source commit is verified: the built tree is the commit's exact content.
- `fixture_commit_verified` says whether the fixture's own files are verified. The profile and the fixture's files come from one commit, so for a profile build this flag equals `source_commit_verified`, and the acceptance refuses a record in which the two differ.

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
intervention. The Lab identifies the profile by version and digest. Their gates
are `firmware-profile-pulses` and `firmware-profile-faults`. They are separate from
`firmware-pulses` and `firmware-faults`, which accept only the built-in fixture of the
controller example. Offline evaluation checks recorded results against the
embedded contract; it does not recreate discarded UART logs. A content digest
detects inconsistency, not a wholesale replacement of an unsigned record.
A profiled record cannot drive a circuit replay. To run firmware and a circuit
together, use [a coupling](firmware-coupling.md).

Reset output-disable behavior is modeled only for supported pads and reset scopes;
RTC state, pulls and other unmodeled behavior can remain unknown. A fault record
describes the emulator's observation, not a safety verdict. None of these results
is a physical measurement or qualifies a board; validate the real device and its
electrical behavior separately.

## Pulse acceptance

The pulse acceptance runs one fixture build in the emulator, several times, and checks what the declared pulse pins did in each run. It produces firmware evidence for the design gate `firmware-profile-pulses`. The pins, widths, signals, markers and the gap between pulses come from the [acceptance profile](#acceptance-profiles). The built-in fixture of the controller example has [its own scenarios and gate](../examples/garage-controller/firmware/README.md#pulse-acceptance).

### The pulse command

```sh
uv run tracecad esp32 accept \
  --project <project> \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

| Argument | Required | Meaning |
|---|---|---|
| `--project` | yes | The project. It needs exactly one supported ESP32 with every declared pulse GPIO connected, or the command refuses and names the GPIOs. For the example profile the message is `the project needs one supported ESP32 with GPIO 18 and 19 connected`. |
| `--fixture-build` | yes | The fixture build directory, with its `build.json`. See [the fixture build](#the-fixture-build). |
| `--fixture-sources` | yes | The directory with the fixture's declared source files, normally `<out-dir>/sources`. |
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
| `boot-resets-only` | The pin tap has one reset, of scope `app-cpu`, injected by the firmware, before the first configuring write or event on a declared pulse GPIO. | There is any other reset, or the boot reset comes later. The check is `unknown` when a configuring write on those pins has no recorded time. |
| `modelled` | The tap has no unmodelled record. | The tap has a `U` record. |
| `pins` | The tap covers the profile's pulse GPIOs and unused pins, in ascending order. | The pins differ. |
| `trace-digest` | The first run has a pin trace with a digest. | It has none. |
| `shape` | At least three runs have the same pin-trace shape. | The runs differ in shape (the check names the first run that differs), there are fewer than three runs, or a run is a placeholder for an unobserved run. |

The profile decides the scenarios: one for the idle outputs, one for each pulse, and one for the sequence. Each names its own checks, on top of the common checks above:

| Scenario | Title in the Lab | Own checks | What they test |
|---|---|---|---|
| `profile-idle` | Idle outputs | `gpio<n>-untouched` for each unused pin, `never-high-outside-pulses`, `idle-driven-low`, `configured-before-pulse` | An unused pin has no events and no audited writes. Each pulse GPIO has exactly one high interval and one rising edge, and an unused pin has none. Each pulse GPIO ends low, and from its first low level on it shows no high-impedance or unknown level. Each is configured before its first pulse. |
| `profile-pulse-<name>` | GPIO`<n>` pulse from RMT channel `<c>` | `one-pulse`, `width`, `peripheral-timed`, `source`, `uninterrupted`, `returns-low` | One high interval of the declared width from the signal of the declared RMT channel, with the closing edge timed by the peripheral. |
| `profile-sequence` | Pulse sequence | `markers`, `waits`, `order`, `spacing` | `markers`: the UART log has the declared `TRACE_CHECK` markers in order, each ending in 1, and every other `TRACE_*` line is well formed. `waits`: exactly one `TRACE_WAIT` line for each pulse name, each with code 0. They are not required to be in order. `order`: each pulse starts at or after the previous pulse ends, in the order of the profile. `spacing`: the pulses are at least `min_gap_ns` apart. |

The example profile gives `profile-idle` with `gpio33-untouched`, `profile-pulse-fan`, `profile-pulse-pump` and `profile-sequence`.

The six pulse checks, for each `profile-pulse-<name>`:

- `one-pulse`: the pad has exactly one high interval, and it ends before the run does.
- `width`: the pulse is within one RMT tick (3.125 µs) of its expected width.
- `peripheral-timed`: the closing edge was timed by the peripheral, not by a CPU write.
- `source`: every edge on the pad comes from that pad's signal.
- `uninterrupted`: no other event on the pad lies between the opening and the closing edge.
- `returns-low`: the pad is low after its pulse.

The expected widths and the signal numbers come from the profile. The checks compare the pins with the profile. They do not read the design.

### What the pulse command writes

When the first run was observed and its pin tap decodes, the command stores two files under the store directory:

- the evidence record, at `projects/<project>/firmware-evidence/<sha256>.json`;
- the first run's pin trace, at `projects/<project>/pin-traces/<sha256>.json`.

The store directory is `$TRACE_HOME` if you set it, or `.trace` in the current directory. The file name is the SHA-256 digest of the content. The command stores a record even when the gate blocks it, so the record shows what was run and why the gate blocked. It never writes design evidence and never changes the design.

The image must carry the pulse generator model. An image without it fails the pulse scenarios.

The command prints one JSON object with these keys:

- `record_sha256`: the digest of the stored record;
- `stored`: whether the record was stored;
- `gate`: the gate `firmware-profile-pulses` (`firmware-pulses` for the built-in fixture), with `gate`, `passed`, `blockers` and `steered`;
- `scenarios`: each scenario's `id` and `passed`;
- `outcomes`: each run's launch status, one per run: `ended`, `exited` or `timed-out`;
- `not_evidence_for`: the list of things no firmware record is evidence for, which the record also carries;
- `source_commit_verified`: the subject's value, which is true only when both flags of the fixture build's record are true, and `false` when the record says so;
- `subject_kind`: the kind of the subject, `fixture` for a fixture build.

The command exits with:

- `0` when the gate passed;
- `1` when the gate is blocked;
- `2` when the command refuses its input, or cannot run at all, for example when Docker is missing, or when the build directory has no build record. The message on standard error gives the reason. For an unexpected failure it may be only the name of the error.

### Run length

For the commands in this guide the emulator accepts a virtual-time bound from 1 ns to 900 s. The pulse command uses 12 seconds. Each launch also has a wall-clock limit of 300 seconds. Neither value has a command option.

### What "unobserved" means

A run is unobserved when its launch facts differ from the facts the command expected: the seed, the `icount` and RTC options, the run length, the runtime, the image identifier, the flash size and the eFuse hash. A run is also unobserved when its tap cannot be decoded. The command then replaces that run with a placeholder in which every pad is unknown and no event exists. The placeholder fails the `complete` check, so the gate is blocked. If the first run is unobserved, the command does not store the record and prints `"stored": false`.

## Fault acceptance

The fault acceptance runs the fixture with one scheduled event for each case, several times, and reads what the model recorded. It produces firmware evidence for the design gate `firmware-profile-faults`. The cases are those of the [acceptance profile](#acceptance-profiles). Each schedules one event on the profile's trigger: a reset, a stall, a brown-out, or a register write (a poke). The built-in fixture of the controller example has [its own cases and gate](../examples/garage-controller/firmware/README.md#fault-acceptance).

### The fault command

```sh
uv run tracecad esp32 accept-faults \
  --project <project> \
  --fixture-build <out-dir> \
  --fixture-sources <out-dir>/sources \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local
```

| Argument | Required | Meaning |
|---|---|---|
| `--project` | yes | The project. It needs exactly one supported ESP32 with every declared pulse GPIO connected, or the command refuses and names the GPIOs. For the example profile the message is `the project needs one supported ESP32 with GPIO 18 and 19 connected`. |
| `--fixture-build` | yes | The fixture build directory, with its `build.json`. See [the fixture build](#the-fixture-build). |
| `--fixture-sources` | yes | The directory with the fixture's declared source files, normally `<out-dir>/sources`. |
| `--source-commit` | yes | The 40-character lower-case commit the fixture was built from. |
| `--image` | yes | The emulator image, for example `trace-emulator:local`. |
| `--qemu` | no | The emulator source directory. Default `tools/esp32/qemu`. |
| `--runs` | no | The number of runs of each case. Default `3`. The command accepts 3 to 5. |
| `--case ID` | no | Run only this case. Repeat the option for more cases. The record then lacks the other cases, and the gate is blocked for each missing case. Without it, every case of the profile runs. |

The command prints the same keys as the pulse command. Its gate is `firmware-profile-faults` (`firmware-faults` for the built-in fixture), and the gate also has a `closures` list: the closure rows of the scenarios. Its exit status is the same as the pulse command's.

### What a fault run does

For each selected case, the command runs the fixture the number of times given by `--runs`. Each run starts a container from the emulator image with no network. It flashes the fixture image into a 4 MiB flash file and loads a synthetic eFuse MAC, as the pulse acceptance does. It runs the emulator for a virtual time of 20 seconds with the case's schedule. The schedule is `gpio<trigger_gpio>=H+<trigger_offset_ns>:<action>`: the action is applied the profile's offset after its trigger GPIO is first driven high. For the example profile that is `gpio18=H+50000000:<action>`, 50 ms after GPIO18 rises. A run's pin tap is read back and decoded. A run whose tap cannot be decoded has no trace, and its checks do not pass.

The record is stored when at least one case's first run was observed. Otherwise the command prints `"stored": false`. A failure of one case is that case's: the other cases are still checked and stored. The record is stored even when the gate blocks it. The first run's pin trace of each observed case is stored beside the record.

Each run has a launch deadline of 300 seconds of wall-clock time, as the pulse acceptance does.

### The fault cases

The profile names the cases, each with an id and an action. The case id is the scenario id, and it is also the name of the case's closures. The intervention for each case has the id `<case id>-fault-0-<action>`, where `<action>` is the first word of the action, as in `reset-fault-0-reset` for the case `reset` of the example profile. Its kind is `guest-state` for a poke and `environment` for the others.

A profile may omit `reset=mwdt0-cpu`. If declared, that case is required and
listed in the gate's `diagnostic_cases`, but never counted as passed. Its
failed `modelled` check alone does not block the gate; all other checks and
record integrity requirements still apply, including an unknown `modelled`
check. The gate also requires at least one defined, non-diagnostic case. The
built-in fixture requires its PRO CPU reset case. The CLI marks that scenario
with `disposition: "diagnostic"` and `passed: false`, even if all of its
individual checks pass. The stored evidence retains those check results.

| Action | Written as | Intervention kind |
|---|---|---|
| Stall | `stall=pro`, `stall=app`, `stall=both` | `environment` |
| Reset | `reset=dig`, `reset=mwdt0-sys`, `reset=mwdt1-sys`, `reset=mwdt0-cpu`, `reset=mwdt1-cpu`, `reset=rtcwdt-sys`, `reset=rtcwdt-rtc`, `reset=poweron` | `environment` |
| Brown-out | `brownout` | `environment` |
| GPIO poke | `poke=gpio.out.<gpio>=<value>`, `poke=gpio.enable.<gpio>=<value>`, `poke=gpio.out_sel.<gpio>=<value>` | `guest-state` |
| RMT poke | `poke=rmt.idle_level.<channel>=<value>`, `poke=rmt.idle_enable.<channel>=<value>`, `poke=rmt.end_marker.<channel>=0` | `guest-state` |

A poke must name a pulse GPIO or a pulse channel of the profile. [Scheduled faults](#scheduled-faults) lists the values an action can have.

A reset case has a reset kind in its action. `dig`, `mwdt0-sys`, `mwdt1-sys` and `rtcwdt-sys` reset both CPUs and the digital peripherals (mask 7); `mwdt0-cpu` and `mwdt1-cpu` reset one CPU; `rtcwdt-rtc` and `poweron` reset the whole chip, RTC domain included (mask `f`). `poweron` resets the whole chip at once; a time in which the enable pin is held low is written with the [`E` lines of the lab script](../tools/esp32/qemu/README.md#patch-0020-chip-enable-and-supply-e-and-v-lines-of-the-lab-script). The watchdog kinds select a scope and a cause; no countdown runs. A stall holds one or both CPUs until a reset that includes them.

### The fault checks

The fault scenarios have fourteen checks, in this order. The first six are checks that every fault scenario carries; `complete` and `modelled` are decided by the fault code, not by the pulse checks of the same name.

| Check | Passes when | Fails when | Unknown when |
|---|---|---|---|
| `runs` | There are at least three runs. | There are fewer. | Never, in practice. |
| `complete` | Every run ended and its tap was read in full. | Any run did not end, its tap is truncated or cut short, or it has no tap. | Never. |
| `modelled` | No run has an unmodelled record. | Any run has an unmodelled record. | A run's observation is incomplete and no run has an unmodelled record, so the absence of a write is not shown. |
| `pins` | The tap covers the profile's pulse GPIOs and unused pins, in ascending order. | The pins differ. | A run has no decoded tap. |
| `trace-digest` | The first run's trace has a digest. | It has none. | Never. |
| `shape` | At least three runs have the same pin-trace shape. | The runs differ in shape, or there are fewer than three runs. | Never. |
| `fault` | The declared fault is valid. | The declared fault is not valid. | Never. |
| `fired` | Each run has exactly one fault mark, for the scheduled entry, and the mark matches the trace. | A run has no mark, or the mark does not match its trace. | Never, in practice. |
| `trigger` | Each run fired at its deadline or at most 7 ns after it. | A run fired before its deadline or more than 7 ns after it. | Never, in practice. |
| `trigger-pad-high` | The closures can be computed on the trigger pad and the other watched pads, from their states before the action. | The trigger pad or a watched pad was high at the start, or the closures cannot be computed. | Never, in practice. |
| `action-observed` | A reset case has exactly one reset record, of the kind's scope and causes, and no other reset inside the pair. A reset of the digital part, which is every kind but the two CPU kinds, must also release the trigger pad and every other watched pad that was high, or leave it held in an unknown state. For the built-in fixture the reset record is enough. A poke has a write to the declared pad inside the pair. A stall or brown-out case has no reset inside its pair. | The records inside the pair do not match the action. | Never, in practice. |
| `closures-agree` | Every run gives a closure list, and every list matches the first run's in length, fault name, pin, and whether each closure ended. | Any run differs. | Never. |
| `closure-rows` | The first run's closure rows fit the record's limit of 256 rows. | There are more rows. | Never. |
| `sequence` | Every run's fault sequence equals the first run's, in order. | Any run's sequence differs. | Never. |

"Never, in practice" means that the check is `unknown` only when a scenario has no run at all. The command always runs three or more, so a check is then either `pass` or `fail`.

The `trigger` check uses the deadline of the schedule: the trigger's time for a time trigger, and for a pad trigger the rise that the fault device counted, plus the offset. The tap counts every rise, so a reset that drives the pad high can move the deadline; the check's code notes that a difference of more than 7 ns can then fail it.

### What a closure row is

The watched pads are the declared pulse GPIOs. A closure is a span in which a watched pad is driven high. It starts when the pad becomes high and ends at the first later low or high-impedance level. A closure row has:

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

A model that meets something it does not implement writes an unmodelled record, a `U` line in the pin tap. The `modelled` check then fails and the scenario does not pass. The fault gate blocks it except for the diagnostic PRO CPU reset case described above. The model does not let a run pass by silence.

The repeat on 28 December 2026 used the current patched emulator and three launches per case. All 51 launches of the built-in fixture and all 15 of the example profile extended with `reset=mwdt0-cpu` ended. In both records, only that diagnostic case failed `modelled`; its other 13 checks passed. Both fault gates recorded the required evidence. The [earlier observations](../examples/garage-controller/firmware/README.md#what-to-expect-from-a-real-run) below describe emulation, not physical measurements.

**`reset=mwdt0-cpu`** resets the PRO CPU alone. The APP CPU goes on with its program, while the ROM loads the bootloader over a part of it and the bootloader switches its flash cache off. In the historical run the APP CPU ran away, wrote peripheral registers the model did not implement, and the watched pads read `X`. What a chip does here depends on its memory contents. The case is diagnostic only, not a pass; a failed `modelled` check alone does not block the fault gate. ESP-IDF v4.4.7 sets up no watchdog with this action; its watchdogs reset the digital part or the whole chip. An emulator image built before patch 0022 passed the case, because there the runaway CPU set the software reset bit before it wrote to a register that is not modelled. See [the patches](../tools/esp32/qemu/README.md#patches-0025-and-0026-a-runaway-cpu-does-not-stop-the-emulator).

**`brownout`** trips the detector, which ESP-IDF enables at every start. ESP-IDF's handler prints `Brownout detector was triggered` and restarts the chip with CPU resets. These do not touch the pads or the RMT, so the pulse that is being sent goes on during the restart. Its rest takes longer, because the RMT runs on half its clock until the bootloader selects the PLL again: a pulse of 250 ms lasted 375 ms. ESP-IDF's start-up code resets the RMT before the application's own code runs. If that reset comes while the pulse is still being sent, it cuts the pulse, the model reports `U rmt`, and the case fails `modelled`. A board's start has other times, so its closure has another length, and only a measurement settles it; see [the patch](../tools/esp32/qemu/README.md#patch-0024-rmt-transmissions-follow-the-apb-clock). An emulator image built before patches 0021 and 0024 reports `U rtc_cntl` and `U rmt`, and `modelled` fails. Build the image again.

The `brownout` action declares no supply voltage. So the case shows what the firmware does when the detector trips, and nothing about the flash. ESP-IDF's detector trips below 2.43 V by default, its handler runs from the flash, and the flash is specified from 2.7 V. Written as a dip to 2.4 V with `V` lines of the lab script, the same case gives the same pads and one unmodelled record, `U flash_supply`, so `modelled` would fail. See [the patch](../tools/esp32/qemu/README.md#patch-0021-the-brown-out-detector).

**`poke=rmt.end_marker.<channel>=0`** writes the channel's memory while the channel transmits, and the model covers that write. The driver ends a transmission with two end markers. The poke removes the first, so the transmission ends at the second, one tick (3.125 µs) later, and the pulse keeps its width. An emulator image built before patch 0019 reports the write as `U rmt`, and `modelled` fails. Build the image again; see [the patch](../tools/esp32/qemu/README.md#patch-0019-rmt-memory-written-while-a-channel-transmits).

**Runs that differ.** If the runs of a case differ, the `shape` and `sequence` checks fail, and the gate names the case in its blockers (for example `Scenario stall check shape is fail.`). The gate reports the case; it does not pass it. With an emulator image built before patch 0014 this happens with `stall=app` and `reset=mwdt1-cpu`: about every second run held an extra reset by the boot watchdog, which came from the emulator and not from the firmware. Build the image again; see [the patch](../tools/esp32/qemu/README.md#patch-0014-no-time-skip-before-a-reset-is-applied).

## Reading a result

A record is a statement about one firmware build, one emulator and one set of runs. Read it in this order.

**The method label.** The record's `method` says what produced it. For the pulse and fault acceptances it is `emulated-peripheral`. The Lab shows the sentence "Fixture firmware on Trace's patched QEMU emulator without network." for a record with an acceptance profile. For a record of the built-in fixture it shows "Fixture firmware with the real IDF driver on Trace's patched emulator, no network." Read that sentence as the scope of the evidence. A network record has the method `emulated-system`, and the Lab shows the sentence "Firmware image on Trace's patched emulator with a simulated network."

**The interventions.** The record lists every change made to the emulator or to the system under test that a real board would not have. The pulse acceptance lists six environment interventions: `synthetic-efuse`, `rng-seed`, `icount`, `rtc-base`, `flash-image` and `emulator-image`. The last one names the image identifier that ran. The fixture build's record is listed as a `build-record` intervention, and the profile as an `acceptance-profile` intervention. The fault acceptance adds one intervention for each case, and a poke case's intervention is `guest-state`. Each intervention has a kind, which [firmware evidence](firmware-evidence.md#interventions) describes.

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

**An unmodelled record.** When the firmware, or a scheduled action, writes something the model does not implement, the tap records an unmodelled write. The run then fails the `modelled` check, and the gate is blocked except for the diagnostic fault case described above. The emulator's README lists the writes the model reports and the writes it does not.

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

A built-in circuit model that has a recorded capture is driven from that capture, not from a pin trace, unless [the command names a pin trace](../examples/garage-controller/firmware/README.md#drive-the-circuit-from-a-pin-trace). The result names its stimulus, with a digest: the capture on the default path, the pin trace on the other. For any other circuit, run the firmware and the circuit together with [a coupling](firmware-coupling.md).

If a record has a guest-state intervention, the view says "Unmodified image, steered execution" and states that a tool wrote to the image's memory while it ran.

The Lab shows the current build as "Unknown" for every project. The server does not send a current build in this version, so the Lab does not check whether a record is for the build you have now.

What the view refuses to show, and why:

- A record it cannot read in full is hidden as a whole, with the words "not recognized by this version of the app". A partly shown record could mislead.
- A file that is not a regular file, is too large, does not parse, or whose name is not its content's digest is listed as unreadable, with the reason. A record larger than 1 MiB is refused.
- At most 64 files are read. A file beyond the 64th is listed as unreadable with the reason "too many records". The view shows at most 16 MiB of records in total.
- A pin trace whose content does not match its name is refused.

## Scheduled faults

A schedule is one event, `<trigger>:<action>`. The fault device takes one event per run, and it has no access point action. An acceptance profile gives the trigger as `trigger_gpio` and `trigger_offset_ns` and only the action in each fault case. The [`fault` field of a coupling](firmware-coupling.md#fields) takes the whole schedule.

| Trigger | Fires | Limits |
|---|---|---|
| `t=<ns>` | At this virtual time. Fault acceptance does not use it. | From 1 ns to just before 900 s, and before the end of the run |
| `gpio<n>=H+<ns>` | This long after GPIO `<n>` is first driven high | GPIO 0 to 39, offset 0 to 900 s |
| `gpio<n>=H#<k>+<ns>` | The same after the `<k>`-th time that it is driven high | `<k>` from 2 to 16 |

| Action | Values |
|---|---|
| `stall=<cpu>` | `pro`, `app` or `both` |
| `reset=<kind>` | `dig`, `mwdt0-sys`, `mwdt1-sys`, `mwdt0-cpu`, `mwdt1-cpu`, `rtcwdt-sys`, `rtcwdt-rtc` or `poweron`. See [what each kind resets](#the-fault-cases). |
| `brownout` | None |
| `poke=gpio.out.<n>=<value>`, `poke=gpio.enable.<n>=<value>` | GPIO 0 to 39, value 0 or 1 |
| `poke=gpio.out_sel.<n>=<value>` | GPIO 0 to 39, value 0 to 511 |
| `poke=rmt.idle_level.<c>=<value>`, `poke=rmt.idle_enable.<c>=<value>` | RMT channel 0 to 7, value 0 or 1 |
| `poke=rmt.end_marker.<c>=0` | RMT channel 0 to 7, value 0 only |

Numbers are decimal without leading zeros, and a schedule has no spaces. The [emulator's README](../tools/esp32/qemu/README.md#patch-0012-scheduled-faults-trace-faults) says what each action does.

The controller example can [replay a recorded fault](../examples/garage-controller/firmware/README.md#replay-a-recorded-fault) in its built-in circuit model, and [run a diagnostic guest with electrical feedback](../examples/garage-controller/simulation/firmware-loop.md#run-the-diagnostic-guest-from-python) from Python. For any other circuit, see [firmware in closed loop with a circuit](firmware-coupling.md).

## Networked runs

A networked run starts a production firmware image in the emulator, on a simulated network. The command is `tracecad esp32 accept-network`. It takes a network suite: a directory with a manifest, the scripts that act on the network, and a judge that names the checks.

### What a networked run is

The network is a Compose project of the simulator's services. It has an MQTT broker, a time server, an emulated Wi-Fi access point, and a driver container. The driver runs the suite's scripts. It reads the firmware's UART output, talks to the broker, and writes what it observed to an observation file. The runner then reads the emulator's pin tap and the observation file. The suite's judge names the checks and gives each one a result. The command stores the result as a network record.

The network has no route to the outside. The keys, certificates and passwords are made when the simulator starts. They are synthetic, and they are not the release keys.

A networked run is good for checking what the firmware does on the network and on its UART, when a suite states those checks. The example suite checks provisioning, reconnection after a broker restart, the firmware's behaviour when the time server is silent, and its answers to three uploads it must refuse. A networked run is not a test of a real Wi-Fi network, of radio range, of the WPA2 handshake, of a real Home Assistant, of GitHub updates, or of any physical device. The record and the Lab say so.

The suite decides what is tested. The command checks only what the suite declares. A suite with fewer checks gives a result about fewer things.

### Run a suite

The command needs a project in the store and a network suite. Start with the [small production example](../firmware/esp32_network_example/) or the [controller suite](../examples/garage-controller/network/README.md). To test your own firmware, [write a suite](#write-a-suite-for-your-own-board).

#### Build the images

Build the emulator image from the repository root, as in [the emulator image](#the-emulator-image):

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
```

Get the emulator image's ID. Then build the simulator images with Compose. The `firmware` profile needs `TRACE_ESP32_IMAGE` set to the emulator's image ID, even for a build. The build does not use that image:

```sh
docker image inspect --format '{{.Id}}' trace-emulator:local
export TRACE_ESP32_IMAGE=$(docker image inspect --format '{{.Id}}' trace-emulator:local)
docker compose -f tools/esp32/netsim/compose.yml --profile firmware build init
docker compose -f tools/esp32/netsim/compose.yml --profile firmware build driver
```

This builds the simulator image `trace-netsim:local`. The command checks for that image before it starts a launch. The simulator's services, and how the simulator runs, are described in [the simulator's README](../tools/esp32/netsim/README.md).

#### Build the production firmware

Build the production image with the build tool:

```sh
uv run --project . python tools/esp32/firmware/build.py build <firmware-source-dir> <profile> <out-dir>
```

- `<firmware-source-dir>` is the firmware repository's work tree. A project `.json` profile requires a clean, committed tree. Only built-in production profiles accept `--allow-uncommitted`, which marks the build unverified.
- `<profile>` is a relative `.json` path in the firmware repository or a built-in profile (`tinypico` or `mini` for the controller example). Build fixtures with `build-fixture`.
- `<out-dir>` must be empty, and it must lie outside every git repository.

For your own project, commit the [profile](../firmware/esp32_network_example/build-profile.json), `platformio.ini` and source together. Use a clean working tree. Trace supplies the pinned packages for this path and builds offline after fetching them. `pio_env` names the Arduino environment. The two other fields are literal ASCII prefixes. Each must occur exactly once in the image, followed by its value and a NUL byte. In the example the complete strings are `trace-demo:version:1.0.0` and `trace-demo:target:demo`.

To repeat the example, copy the contents of `firmware/esp32_network_example` into a standalone Git repository and commit them. From the Trace root, using the project you created in your local store:

```sh
uv run --project . python tools/esp32/firmware/build.py build ../demo-firmware build-profile.json ../demo-build
uv run tracecad esp32 accept-network --project trace-demo \
  --suite ../demo-firmware/network_suite --build ../demo-build \
  --source-commit "$(git -C ../demo-firmware rev-parse HEAD)" --image trace-emulator:local
```

Use the actual project name in place of `trace-demo`. Check `stored`, `gate.passed` and each launch outcome. The example checks a startup greeting and association with a simulated access point. It does not test application traffic.

The build writes `build.json` into `<out-dir>`. Its `source_commit` is the value for `--source-commit`. The command refuses the build when the record names another commit.

For a project profile, the receipt includes the normalized `production_profile`,
its `production_profile_sha256` and the digest of Trace’s staged pins,
`production_pins_sha256`. Before launch, Trace checks the profile and reads
both markers from `firmware.bin` again. Rebuild an earlier project-profile
directory if its receipt lacks these fields. Existing stored runs remain readable.

A scenario can require the firmware version or manifest target in [`needs`](#suitejson). A missing value stops the command before launch and names the scenario. Trace passes the recorded values to all scenarios that run.

The build record may state a toolchain, as name and version pairs. The stored subject lists it. A record that states none gives an empty toolchain.

#### Run the command

```sh
uv run tracecad esp32 accept-network \
  --project <project> \
  --suite <suite-dir> \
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
  --project <project> \
  --suite <suite-dir> \
  --build <out-dir> \
  --source-commit <40-character-lower-case-commit> \
  --image trace-emulator:local \
  --scenario <id> --scenario <id>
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

`driver/script.py` is the module the driver container imports. It must provide these names. The names may be imported from other modules, as the example suite does.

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

`acl.conf` is the broker's access file, in the broker's rule format. Each rule is a term that ends with a full stop, and a rule may run over several lines, as the example suite's does. `init` writes the file into the broker's secrets directory. Two accounts are used:

- `device`: the account the firmware connects with. Its rules must allow what the firmware publishes and subscribes to.
- `observer`: the account the driver connects with. Its rules must allow the driver's subscriptions and the topics the driver publishes.

End the file with a rule that denies everything else. The example suite's `acl.conf` shows the form.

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
- **Classic ESP32 acceptance.** These checks use the classic `esp32` machine. The base has no RMT or IO_MUX model; the local patches add them. Read the text of an `assumed` rule in `models.json` before you rely on it. The separate `esp32c6` machine is available for [Firmware Lab scenarios](firmware-lab.md#esp32-c6).
- **Unknown levels.** A pad whose state the model cannot state reads `X`. A check does not pass on it. Look at the pin trace where a check fails on an unknown level.
- **Unmodelled writes.** A write the emulator does not implement fails `modelled`. For the required diagnostic `reset=mwdt0-cpu` only, that failure alone does not block the fault gate. The case never counts as passed. See [what to expect from a real run](#what-to-expect-from-a-real-run).
- **Emulator timing.** The emulator runs for a short time past its virtual-time bound. In the emulator's own measurement, with a different firmware, a 400 ms bound and five runs, the clock read 444824 ns past the bound at exit. The pin tap writes nothing with a time above a run's bound, so the overrun adds no events to a trace.
- **Shape, not every timing.** Three runs with the same pin-trace shape show that the pulses repeat. CPU-timed edges can differ between runs, and three runs do not cover every timing.
- **The source.** The acceptances read the fixture build's `build.json` and refuse the run without it. They check each output file and each fixture source against the hashes the record states, and they store those hashes in the subject. The record's claim about the commit comes from the build tool. The acceptances do not rebuild the firmware or check its source themselves. The network command reads the production build's `build.json` in the same way, and it does not rebuild the firmware.
- **Length.** The pulse command runs 12 seconds of virtual time, and the fault command 20 seconds, with no option to change either. A networked run's length is the suite's `end_ns`, at most 900 seconds. The co-simulation accepts at most 60 seconds of trace.
- **Fault results.** A fault record reports closure durations and answers no safety question. A fault run that is not complete is not evidence for its scenario. The networked results have their own limits, in [networked runs](#networked-runs).
