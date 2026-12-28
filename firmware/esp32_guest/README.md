# Pulse acceptance fixture

This directory is the built-in fixture of the [controller
example](../../examples/garage-controller/firmware/README.md): the application that pulse and fault
acceptance run for that board. For any other project, write a fixture with an [acceptance
profile](../../docs/esp32-lab.md#acceptance-profiles) instead of editing this one.

The fixture is a **trusted, local-only** test input. It is not a hosted firmware service, not a
security sandbox, and not the garage controller. Do not give it credentials or attach hardware. The
build's only network use is the tool's pinned fetch stage; the run has no network.

## What the fixture is

`platformio.ini`, `src/main.cpp` and `src/rmt_timer.cpp` are the fixture's own files. Only
`src/main.cpp` includes the controller header; `src/rmt_timer.cpp` includes none. The three
controller files, `relay_controller.cpp`, `relay_controller.h` and `pulse_state.h`, are
**not** kept here. The build takes them unchanged from the firmware source (`src/control/`
in the firmware repository) and links them into a small Arduino application.
The application prints `TRACE_TARGET native-rmt`, then drives three relay pulses (door
250 ms, light 250 ms, lock 2200 ms) and prints a `TRACE_WAIT` line for each.

The upstream `garage-door-opener` controller is MIT licensed, copyright 2026-present
mattv8; its `LICENSE` accompanies its source in that repository. No upstream source or binary
is distributed here. The controller files are disposable build inputs copied into the build
and never edited.

## What a result cannot show

- The pulses are the controller's logic running on the emulator's model of the ESP32 RMT
  peripheral. The pin trace is the model's output. It is not a measurement of GPIO, RMT, ISR,
  electrical or physical timing.
- The fixture calls `relay::resume` as isolated controller-level stimulus. It includes no
  network boot policy, no authentication and no production boot path.
- `TRACE_TARGET native-rmt` is part of the acceptance's gate: its `target` check requires
  exactly one such serial line. The bootloader line and `app_main` are hints. A pass is the
  acceptance's own gate on the pulse protocol and timing.
- Real-device and electrical validation are still needed. A result from this fixture cannot
  qualify a board for release.

## The two environments

- `native-rmt` (the default, and the one the acceptance uses). It links the controller
  sources and the real ESP-IDF RMT driver. `rmt_timer.cpp` is excluded from its build.
- `timed-fake-rmt` is the older mock build. It replaces five RMT calls with a timer model in
  `rmt_timer.cpp`, which is compiled into this build only. Its results carry the model label
  `mock-rmt/guest-clock` and the measurement `mock` in the lab's evidence: the firmware report
  (`tracecad/circuits/garage/controller.py`, `controller_report`) accepts only that target, and its tests
  exercise it. Nothing in the build or acceptance pipeline uses it.

`run.py` in this directory runs the lab's controller report on a built image for a target
you name. It is a standalone entry point. Nothing else runs it: the acceptance does not, the
test suite does not, and CI does not. Because the report accepts only `timed-fake-rmt`, it
always reports `native-rmt` as failed.

## Build the fixture

The one command, from the Trace repository root, with Docker running:

```sh
uv run --project . python tools/esp32/firmware/build.py build-fixture <firmware-source-dir> <out-dir>
```

`<firmware-source-dir>` is a clean git work tree of the firmware repository. This
repository's three input files, `platformio.ini`, `src/main.cpp` and `src/rmt_timer.cpp`, must
also be committed and unchanged; the other files here, such as this README and `run.py`, are
not read by the build. Otherwise add `--allow-uncommitted`, and the build is recorded as not
verified. The build uses the same pinned fetch and build stages as the production image, with
PlatformIO environment `native-rmt` only.

`<out-dir>` receives `firmware.bin`, `firmware.elf`, `bootloader.bin`, `partitions.bin`, a
directory `sources/` holding the three controller files exactly as they were built, and
`build.json`. The build fails unless the text `TRACE_TARGET native-rmt` occurs exactly once in
`firmware.bin`, preceded by a non-printable byte or by the start of the image. `build.json` records the firmware commit, this repository's commit for the
fixture files, and the SHA-256 of every controller file and fixture file.

The acceptance takes the outputs directly:

```sh
uv run --project . tracecad esp32 accept --project garage-controller \
  --fixture-build <out-dir> --fixture-sources <out-dir>/sources \
  --source-commit <source_commit from build.json> --image <emulator-image>
```

The acceptance assembles the fixture's flash itself in the production 4 MiB layout. It passes or
fails on the pin trace the emulator image produces, so the image must carry the pulse generator
model. Build that image from this repository's `tools/esp32/qemu`.
