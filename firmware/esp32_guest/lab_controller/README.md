# Pinned garage controller with a request pin

This standalone PlatformIO project runs the relay controller of the garage-door-opener
firmware in a [closed loop with the garage circuit](../../../examples/garage-controller/simulation/firmware-loop.md),
without a network. It is an emulator diagnostic, not product firmware or evidence about
physical hardware.

## What is the controller and what is the fixture

The controller is not kept here. `controller_sources.py` puts `relay_controller.cpp`,
`relay_controller.h`, `pulse_state.h` and `boot_health.h` into the build directory,
unchanged, from a pinned commit, and checks the SHA-256 of each file. Set
`TRACE_CONTROLLER_SOURCE` to a checkout of that repository to build without a network.
The files are MIT licensed, copyright 2026-present mattv8.

These decide everything about the relays on GPIO25, 27 and 32: the length of a pulse, and
that every relay stays off until the firmware has been healthy for two seconds.

`src/main.cpp` is the fixture:

- A rising edge on GPIO34 stands in for an accepted MQTT command and presses the door
  relay. A level that is already high at the boot is not a request.
- The network counts as connected. MQTT and updates count as not configured.
- The loop runs under the Arduino loop watchdog.

It prints `LAB_CONTROLLER BOOT <reset reason> <relay ready>`, `LAB_CONTROLLER READY` when
the relays are released, and `LAB_CONTROLLER PRESS <accepted>` for each request.
