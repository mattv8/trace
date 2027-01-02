# Firmware Lab

## Reuse across projects

`firmware_reuse` can copy firmware and compatible scenarios between projects with
the same owner. The caller needs run access to the source and write access to the
destination. Scenarios with a `signal_mismatch` are skipped. Source provenance is
redacted when the reader cannot access the source project.

Verified images can use hardlinks; owner storage accounting deduplicates by
device and inode. If hardlinking fails, a charged copy is used instead.

Firmware Lab runs bounded instruction emulation for a revision of a design.
It is optional: only an unresolved failed qualification run blocks a PCB package
(see [Exceptions and manufacturing](#exceptions-and-manufacturing)).
It records modeled digital GPIO observations, not electrical behavior or proof
that physical hardware works. Run only trusted firmware and trusted QEMU images.

## Declare and inspect MCUs

Use `design_schema` and the normal revision-guarded design editing tools to
declare an MCU on its component. Its `mcu` object contains `target`, `pads`
(canonical decimal GPIO strings mapped to component pad names), and `required`
(scenario IDs). An unsupported part also needs an HTTPS datasheet or catalog
`source`. For emulator-supported parts, an absent `mcu` declaration uses the
reviewed target and connected pads; an explicit mapping must match the reviewed
pads. Classification is required for references starting with `U` or `IC`,
footprints in a library containing `Module`, and footprints in a library
starting with `Package_`, except references consisting of `Q` or `D` followed
by digits. Emulator-supported parts are also inventoried. A chip with another
reference in a private footprint library is not recognised automatically; the
designer must declare it. Inventory issues block execution and qualification,
but not the PCB package. Look up each unknown
part in its manufacturer's datasheet or a supplier or KiCad catalog; never guess
from its name.
The default required scenario is `functional`. Name each behaviour the
board must show in `required`; a scenario's name says nothing about its checks,
so the reviewer must read the scenario.

To qualify the firmware of a design, an IC that Trace does not recognise needs
firmware evidence, a statement, or acceptance by Trace. The classification rules above decide which parts are
checked. Transistors and diodes, with `Q` or `D` references, generally are not.

Trace accepts a chip with no statement when KiCad's library files its part
number under a fixed-function family. The families are KiCad libraries such as
`Regulator_Linear`, `Amplifier_Operational`, the logic libraries, `Relay` and
`Transistor_Array`; the full list is `FIXED_FUNCTION_LIBRARIES` in
`tracecad/parts/kicad.py`. The number needs an entry in such a library, either
exactly or through an entry with a wildcard or without its ordering suffix.
Trace does not accept the chip when:

- another KiCad entry for the number lies outside those families, or an entry
  for it has a pin named for a digital interface, such as `SDA`, `SCL`, `MOSI`
  or `TXD`, or pins that cannot be read, or its name, description or keywords
  mention firmware, EEPROM, non-volatile memory or one-time programming;
- the component's `value` names another part or might do so: `ESP32` does, and
  `3.3V LDO` or the beginning of the part number does not;
- its footprint comes from a library with `Module` in its name;
- the design already has an `mcu` or `non_programmable` for it. The design
  always wins.

Trace writes nothing into the design. The package's checklist lists every
accepted chip with KiCad's version and link; see
[Manufacturing package](manufacturing.md#chips-without-firmware). Acceptance says what KiCad
files under the number. It does not check the part. Without a KiCad library,
nothing is accepted.

A statement says that the chip needs no program: the design loads nothing into
it. The maker's own firmware inside the chip, as in a USB bridge, is fine.
Declare it with `non_programmable`, the exact `mpn`, a `reason` and an HTTPS
datasheet or catalog `source` that shows it. The MPN must match the component,
and emulator-supported parts cannot be declared non-programmable. The design
states this; Trace does not check the source. Stated chips appear in the
`non_programmable` list of capabilities. Qualification and the checklist also
list the accepted chips.

Use the full ordering code as the MPN. The supported parts are:

| MPN | Target | Flash |
|---|---|---|
| ESP32-MINI-1-N4 | `esp32-mini-1-n4` | 4 MiB |
| ESP32-C6-MINI-1-N4 | `esp32-c6-mini-1-n4` | 4 MiB |
| STM32F411CEU6 | `stm32f411ceu6` | 512 KiB |
| TinyPICO | `tinypico` | 4 MiB |
| ESP32-WROOM-32E-N4, -H4 | `esp32-wroom-32e-n4` | 4 MiB |
| ESP32-WROOM-32E-N8, -H8 | `esp32-wroom-32e-n8` | 8 MiB |
| ESP32-WROOM-32E-N16 | `esp32-wroom-32e-n16` | 16 MiB |
| ESP32-WROOM-32UE-N4, -H4 | `esp32-wroom-32ue-n4` | 4 MiB |
| ESP32-WROOM-32UE-N8, -H8 | `esp32-wroom-32ue-n8` | 8 MiB |
| ESP32-WROOM-32UE-N16 | `esp32-wroom-32ue-n16` | 16 MiB |
| NINA-W106-00B, NINA-W106-00B-01 | `nina-w106-00b` | 4 MiB |
| NINA-W106-10B, NINA-W106-10B-00 | `nina-w106-10b` | 8 MiB |

The NINA targets use `d0wd-v3` with `qemu-esp32`. Their pin mapping was
checked against u-blox UBX-17065507-R17 Figure 3 and Tables 4 and 27. Coupled
fake-circuit and QEMU checks do not verify physical boot or RF behavior.

Classic ESP32 flash commands are compared with the datasheet of the 4 MiB part
only. A command the emulator does not carry out like that part leaves a record of an
unmodelled write, and the passing checks of the run become unknown. For 8 and
16 MiB a missing record proves nothing. The emulator's README lists the
[commands of the flash](../tools/esp32/qemu/README.md#the-commands-of-the-flash).

The WROOM-32E and -32UE variants with PSRAM (-N4R2, -N8R2 and -N16R2)
are recognised but cannot run. They can be declared with their own unsupported
target and an HTTPS source for an exception. They cannot be declared
non-programmable.

For qualification, an existing undeclared WROOM-32E with a supported ordering
code now needs firmware coverage. One declared with its own unsupported target keeps its
exception; one declared non-programmable now has an inventory issue.

Call `firmware_capabilities(name, revision)` to inspect inventory, issues,
supported targets, the `flash` sizes in bytes, assignments, scenarios and
recent runs. Omit `revision` for the current head. Its `mcus` list leaves out
the chips that Trace accepts. Unsupported targets cannot execute, although an
explicitly declared unsupported MCU can have an image of at most 4 MiB assigned
for exception identity.

### ESP32-C6

Set the component MPN to `ESP32-C6-MINI-1-N4`. Use the KiCad footprint
`RF_Module:ESP32-C6-MINI-1`, or a valid `Project:` footprint with an HTTPS source
and all 22 reviewed GPIO pad numbers. Trace checks those numbers for a project
footprint; review the pad positions against the datasheet separately.

The mapping follows Table 3-1 of [Espressif's ESP32-C6-MINI-1 & MINI-1U
datasheet](https://documentation.espressif.com/esp32-c6-mini-1_mini-1u_datasheet_en.pdf).
Use GPIO numbers in scenarios and module pad numbers in the design:

| GPIO | Pad | GPIO | Pad |
|---:|---:|---:|---:|
| 0 | 12 | 12 (USB D−) | 17 |
| 1 | 13 | 13 (USB D+) | 18 |
| 2 | 5 | 14 | 19 |
| 3 | 6 | 15 | 20 |
| 4 | 9 | 16 (UART0 TX) | 31 |
| 5 | 10 | 17 (UART0 RX) | 30 |
| 6 | 15 | 18 | 24 |
| 7 | 16 | 19 | 25 |
| 8 | 22 | 20 | 26 |
| 9 | 23 | 21 | 27 |
|  |  | 22 | 28 |
|  |  | 23 | 29 |

Build for `esp32c6` and 4 MiB of flash. Upload one raw image of exactly
4,194,304 bytes, or upload `bootloader.bin`, `partitions.bin` and `firmware.bin`.
The executable headers use chip ID 13. The bootloader starts at `0x0`, the
partition table at `0x8000`, and the app goes at the offset in its partition
entry. The classic ESP32 layout starts its chip ID 0 bootloader at `0x1000`.
Trace refuses cross-family reuse even when the flash sizes match.

Use `firmware_capabilities` (also the HTTP `capabilities` route) to check
`profiles["esp32-c6-mini-1-n4"]`. The profile reports the emulator
(`qemu-esp32c6`), `available`, upload limits and supported modes, including
`live: false` and `interactive: false`. Uploads don't need a worker. Hosted
**Run** and **Record** use the C6 profile's readiness independently of classic
ESP32 readiness. A local run can queue while its worker is absent.

Use [a scripted scenario](#run-a-scenario) with pulls and timed digital inputs
on connected, reviewed pins. The emulator records direct GPIO drive and
release, software resets and UART0 transmit bytes. Run a saved scenario from
**Scenarios** or through the agent. **Record** captures a diagnostic start
without applying a scenario. C6 doesn't support live **Power on**, manual input,
UART receive, analog input, digital feedback, circuit coupling, scheduled
faults, simulated network peers, RF, USB protocols, the low-power CPU or
advanced peripherals.

A C6 qualification pass requires observed application entry and a verified
stop at the requested chip time. The checks report `c6_evidence.app_ns`,
`c6_evidence.terminal_ns` and the emulation limits. A reset or incomplete
capture can make checks unknown; a directly observed failure still counts.
See [the ESP-IDF fixture](esp32-lab.md#run-the-esp32-c6-fixture) for the example
scenario and observed timings.

### STM32F411CEU6

Set the component MPN to `STM32F411CEU6`. Use
`Package_DFN_QFN:QFN-48-1EP_7x7mm_P0.5mm_EP5.6x5.6mm` or
`Package_QFP:UFQFPN-48-1EP_7x7mm_P0.5mm`, or a `Project:` footprint with an
HTTPS source and all 36 reviewed GPIO pads. Review the pad geometry against the
datasheet separately.

The mapping follows Table 7 (UFQFPN48 pinout) of STMicroelectronics'
[STM32F411xC/xE datasheet (DS10314)](https://www.st.com/resource/en/datasheet/stm32f411ce.pdf).
Scenarios use the canonical integer `port * 16 + pin` (A = 0, B = 1, C = 2,
H = 7); the design uses the UFQFPN-48 pad number.

| Port pin | Scenario GPIO | Pad | Port pin | Scenario GPIO | Pad |
|---|---:|---:|---|---:|---:|
| PA0 | 0 | 10 | PB0 | 16 | 18 |
| PA1 | 1 | 11 | PB1 | 17 | 19 |
| PA2 | 2 | 12 | PB2 | 18 | 20 |
| PA3 | 3 | 13 | PB3 | 19 | 39 |
| PA4 | 4 | 14 | PB4 | 20 | 40 |
| PA5 | 5 | 15 | PB5 | 21 | 41 |
| PA6 | 6 | 16 | PB6 | 22 | 42 |
| PA7 | 7 | 17 | PB7 | 23 | 43 |
| PA8 | 8 | 29 | PB8 | 24 | 45 |
| PA9 | 9 | 30 | PB9 | 25 | 46 |
| PA10 | 10 | 31 | PB10 | 26 | 21 |
| PA11 | 11 | 32 | PB12 | 28 | 25 |
| PA12 | 12 | 33 | PB13 | 29 | 26 |
| PA13 | 13 | 34 | PB14 | 30 | 27 |
| PA14 | 14 | 37 | PB15 | 31 | 28 |
| PA15 | 15 | 38 | PC13 | 45 | 2 |
| PC14 | 46 | 3 | PC15 | 47 | 4 |
| PH0 | 112 | 5 | PH1 | 113 | 6 |

Upload one 32-bit little-endian ARM `.elf` executable (up to 4 MiB transfer
size), with up to 512 KiB loaded into flash at `0x08000000..0x0807FFFF` and
runtime segments in flash or 128 KiB SRAM at `0x20000000..0x2001FFFF`. Or upload
one raw `.bin` flash image linked for `0x08000000`, up to 512 KiB. Intel HEX and
three-part `firmware_build` are refused, as is cross-family `firmware_reuse`.

`firmware_capabilities` reports `profiles["stm32f411ceu6"]` with
`emulator: "renode-stm32f4"`, `available`, `live: false`,
`interactive: false`, and the `upload` formats and limits. A
[scripted scenario](#run-a-scenario) supports `pulls`, timed digital `inputs`,
and `pulse`, `quiet` and `level` checks on connected reviewed pins. `serial`
checks use USART1 TX from application entry to the first reset. Qualification
requires observed reset-vector entry and a verified stop at `end_ns`.

Live **Power on**, manual input, UART RX, analog/ADC, digital feedback,
timers/PWM, DMA, USB, I2C, SPI, circuit coupling and simulated network peers are
unsupported. Instruction emulation is not a hardware measurement.

### Inspect and save chip statements

Call `firmware_chips(name, revision)` to see the chips of a revision. It returns
`stated`, `accepted` and `open` lists. An open chip has a `statement` prepared
from KiCad's entry, when there is one, and a `note` when the design needs a
change first. A prepared statement is only a proposal. Read the datasheet
before you declare it.

Call `firmware_declare(name, expected, statements)` to save the statements you
confirmed. Pass one entry for each reference, with a `reason` and a `source`.
Only an open chip with a part number, which KiCad does not call a processor,
can be declared. This example is invented, and its link is a placeholder:

```json
{"U4": {"reason": "USB to UART bridge. This design loads no program into it.",
        "source": "https://www.example.com/datasheet.pdf"}}
```

Send from 1 to 256 statements. The save is all or nothing: one ineligible
reference saves nothing, and the error names it. A reason is one line of
printable text, at most 256 characters.

Over HTTP, the same overview is at
`GET /api/projects/{name}/firmware/chips`, and the save is
`POST /api/projects/{name}/firmware/declare` with `expected` and `statements`.

Two limits. First, KiCad names many parts differently from their ordering
codes, so an ordinary regulator can still need a statement. For example, a
suffix such as `/NOPB` or a prefix such as `SN74` can keep a part from matching
KiCad's name. Second, saving statements starts a new revision. Its pin review and
all five manufacturing evidence records reopen, and it has no firmware assignments or test results yet.
Confirm the chips before you assign firmware. The Lab page can copy firmware and
scenarios from the older revision (see [Use the Lab page](#use-the-lab-page));
runs have to be repeated.

## Use the Lab page

The **Lab** tab has two parts, **Firmware** and **Circuit**. This section covers
**Firmware**. Each microcontroller on the design has a device record there.
The idle device panel contains **Record** and **Scenarios**. A device with live
support also offers **Power on**, which opens a full-width live bench.
Powering off restores the idle panel and **Runs**. A completed run's
**Checks** appear prominently with its details.

- **Upload firmware** takes ESP32 `bootloader.bin`, `partitions.bin` and
  `firmware.bin` from `.pio/build/<environment>/`, or one raw flash image of
  exactly the module's flash size. For STM32F411CEU6, upload one `.elf` or raw
  `.bin` image as described above. The page checks the files before it sends them.
- **Power on** starts a supported classic ESP32 device that runs the uploaded
  firmware in about real time. It stays on until you press **Power off**, until the
  [time limit of the project](#time-limit-progress-and-stop) is reached, or until
  nobody has watched it for 2 minutes. So you can reload the page, but closing it
  switches the device off 2 minutes later. When the limit comes near, **Allow**
  offers more time. One device per project can be on. Each start is fresh:
  settings that the firmware saved are not kept. If a busy server holds the
  session up for a few tenths of a second, the firmware's own watchdog can
  restart the device. Recordings and scenarios are not affected. The page shows
  the device about one second late.
- **Record** runs the firmware from power-on for the **Chip time** beside the
  button, 10 seconds unless you change it. Chip time is the time that passes for
  the chip. The emulator may need less or more time than that to compute it. You
  can record while the device is on. The record opens at once and grows while the
  run works, with **Play**, **Pause** and a time slider.
- **Serial output** shows what the firmware prints on UART0. Only owners and
  editors can read it, because firmware can print passwords. A device that is on,
  a recording and an experiment show their text as it arrives, a qualification run
  shows it at the end. The page holds the last 256 KiB of a text that still
  grows. A longer text opens in parts once the run has ended: **Earlier**,
  **Later**, or the number of a part. **Copy** copies the part that is shown.
- **Pins** show digital levels and analog voltages on one time axis. A level that
  is not known is drawn dashed. The lanes end where the record ends. In a long
  record, **Show** picks a part of 100, 10, 1 or 0.1 seconds around the slider. A
  filled band means that the level changes too fast to draw at this width: choose
  a shorter part. While the device is on, **Show** selects **Last 10 s** or
  **Last 60 s**, and analog voltages have their own lanes. The whole record opens
  when it is off.
- **Board I/O** finds LEDs, relays, buttons, reset switches and supported ADC1
  analog inputs from the design. LEDs and buttons are recognised by their KiCad
  footprint library (`LED_`, `Button_Switch_`), relays by their library
  (`Relay_`) or a built-in photo-relay model, and analog inputs from
  potentiometers, voltage dividers, thermistors, photoresistors, USB-C CC pins
  and analog sensor nets on GPIO 32–39. Each part is traced to a pin directly or
  through one resistor. Untraced parts are omitted from the page while
  `firmware_capabilities` keeps their `reason`. A part's state follows the pin
  level, so a lamp that is on does not show that the part works. While the
  device is on, buttons can be pressed using the whole card; **Restart** is also
  a whole-card button. Supported analog inputs offer sliders and presets. The
  live **Serial output** is flat. Holding BOOT while powering on is not
  supported.
- **Scenarios** are written by agents (see [Run a scenario](#run-a-scenario)).
  The page runs them with **Run**. It does not write them. A scenario of more than
  60 seconds of chip time cannot qualify anything, so its button is **Run as
  experiment**.
- **After a design change**, runs of older revisions stay in the list and are
  marked. **Use firmware and N scenarios from** a revision copies that revision's
  firmware and the scenarios that still fit the current design. Scenarios that
  no longer fit are left out. Agents can call
  `firmware_reuse(name, expected, ref, from_revision)` instead.
  `firmware_capabilities` lists older revisions under `reusable`. Runs are not
  copied: run them again.
- **What counts.** Only qualification runs of scenarios are evidence. Recorded
  starts, powered-on sessions and experiments never are. Their summaries say so.

## Time limit, progress and Stop

A recording, an experiment and a powered-on device go on until their chip time is
over, until somebody stops them, or until they reach the time limit of the
project. Nothing else ends them early except full storage, a full disk or memory,
or an error.

**The time limit** is one number per project, 10 minutes by default, without an
upper bound. [Simulations and field
calculations](simulation.md#long-simulations) follow the same number. It counts
the time in which the emulator works on the run, or in which the device is on.
Waiting and pauses for other runs do not count. If you raise the limit, open
runs get more time at once. Lowering it takes nothing from them. You choose the
chip time for each run, and it has no practical upper bound (104 days).

**A qualification run is different.** Its limits are fixed, so that a result
means the same everywhere:

| | Limit |
|---|---|
| Chip time | 60 seconds |
| Computing | 2 minutes |
| Recorded events | 500,000 |
| Recorded trace, as JSON | 32 MiB |
| Resets after power-on | 1,024 |
| Unmodeled writes | 1,024 |
| UART0 output | 8 MiB |
| Each output file of the emulator | 16 MiB |

A run that needs more ends with an error, which is no passing evidence. It also
ends early, like any other run, when the owner's [firmware storage](#hosted-limits)
of 512 MiB is full or less than 1 GiB is free on the server. It shows no progress
and gets no more time, but you can stop it. Then it has neither passed nor failed.

If a qualification run needs more than its 2 minutes, it ends with an error that
gives its time and this limit. Run it again when the machine has less to do. If
the machine cannot work out that much chip time in 2 minutes at all, the
scenario does not qualify there: shorten it, or use a faster machine. While a
qualification run works, all recordings and experiments of more than 10 seconds
of chip time pause, and their time limit stands still.

**In progress** in the list of runs shows every open run, how far its chip time
is, and how long the whole run will take once that can be estimated. If the
limit is too low for it, **Allow** offers a higher one. A recording or a scenario
run goes on when you close or reload the page.

| | Page | Agent | Command line |
|---|---|---|---|
| Record from power-on | **Record** | `firmware_record`, with `end_ns` for the chip time | `tracecad firmware NAME record U1 --chip-seconds 1200` |
| Run a scenario | **Run** | `firmware_run` | `tracecad firmware NAME run U1 SCENARIO` |
| Run it as an experiment | **Run as experiment**, for scenarios of more than 60 s | `firmware_run` with `kind="experiment"` | the same with `--experiment` |
| Follow a run | **In progress** | `lab_run_status` with its `fw-…` ID | `tracecad firmware NAME status RUN --wait` |
| List open runs | **In progress** | `lab_run_status` without `run_id`, under `firmware` | `tracecad lab NAME --runs` |
| Stop a run | **Stop** | `lab_run_stop` | `tracecad lab NAME --stop RUN` |
| Set the limit | **Change** above the list of runs | `lab_limit` | `tracecad lab NAME --limit 1800` |
| Give one run more time | **Allow** | `lab_limit` with `run_id` | |
| Read pins from the start | Slider | `firmware_trace` | `tracecad firmware NAME trace RUN` |
| Read pins from a time on (not in a run whose events are [not in the order of time](#worker-and-access)) | Slider and **Show** | `firmware_trace` with `from_ns` | `tracecad firmware NAME trace RUN --from 600` |
| Read the serial output | **Serial output** | `firmware_serial`, with `after` for the next part | `tracecad firmware NAME serial RUN` |

**Allow** and `lab_limit` with `run_id` also raise the limit of the project if
that is lower. Agents and the command line cannot power a device on.

`tracecad firmware NAME record` and `run` wait for the end and show the progress
in the terminal. Ctrl+C stops the waiting, not the run. The exit code is 1 if
the run ended early or a qualification did not pass.

### When a run waits

A run needs a free emulator, and a long run also needs a free processor. While it
waits, its time limit has not started. The list says what it waits for:

| Text | Meaning |
|---|---|
| Waiting to start | The worker has not looked at the run yet |
| Waiting for a free emulator | A run must end first. The list says how many runs go before this one |
| Waiting until another of your runs ends | You already have as many long runs and live views as one person may have at once |
| Waiting for its turn | An emulator is free, but the processors are busy or a qualification run works. Long runs take turns |
| Paused | The run gave way to another one, always while a qualification run works. It goes on from where it was |
| Waiting until a live view is switched off, or a qualification run or an impedance calculation ends | The server has too few processors or emulators for both at once |

Runs of at most 10 seconds of chip time share an emulator of their own on a
server with three or more emulators, so they rarely wait for long ones.
[Hosting](hosting.md#firmware-runs) says what starts at once with how many
emulators, and what does not.

### When a run ends early

Everything that a recording, an experiment or a device recorded until then stays
and can be read as usual: its pins, its serial output, and how it ended. It is
not a complete run. The checks of an experiment are then not evaluated, and it
cannot be continued: start it again, which begins at power-on.

| Shown as | Reason | What to do |
|---|---|---|
| Stopped | Somebody pressed **Stop** | **Run again** |
| Time limit | The limit of the project was reached. The text says how long the whole run needs, if that can be estimated | **Run again with** a higher limit |
| Storage full | The [firmware storage](#hosted-limits) of the project's owner is full | Make room, or record less |
| Disk full | Less than 1 GiB is free on the server | Ask the operator |
| Out of memory | The emulator needed more memory than it may have | Record a shorter chip time |
| Output limit | The server's Compose file is older than Trace and limits a run's output to 16 MiB | The operator [installs the current Compose file](hosting.md#upgrade-a-compose-file-without-trace_emulators) |
| Interrupted | The server restarted while the run worked | **Run again** |
| Error | The emulator stopped with an error | **Run again** |

For a run that ended with an error, `work.reason` in the run gives the cause when
Trace knows it, for example "Recorded trace exceeded the qualification event
limit." These are fixed sentences of Trace. They never quote the firmware or the
emulator.

If an experiment or a qualification run has more pin events than there is memory
to check, its checks are unknown. Its record is complete.

## Run a scenario

1. Compile source separately using PlatformIO or your normal toolchain. Then
   upload the binaries straight from disk in two steps. First call
   `firmware_upload_prepare(name, expected, ref, ...)` with the current
   `expected` revision and MCU `ref`. Pass either `flash: {size, sha256}` for a
    ESP32 raw image of 4, 8 or 16 MiB, or `bootloader`, `partitions` and `firmware`,
    each `{size, sha256}`, for a three-part ESP32 build. For STM32F411CEU6, pass
    `flash: {size, sha256}` for one `.elf` or raw `.bin` image. This call does not change the
   project. It issues a link, supersedes any earlier pending link for that chip,
   and reconciles finished run usage. It checks the revision, MCU eligibility,
   part sizes, archive capacity and the account's firmware storage budget up
   front. If reclaiming finished records or unused images could cover a
   shortfall, the answer gives `reclaim_needed_bytes`: the shortfall that commit
   will try to reclaim from disposable runs or unused images in the project.
   When the image archive is at capacity (`64` images) and a build's assembled
   image already exists without `build_parts` metadata (for example from a raw
   upload, `firmware_reuse`, or an older version), `prepare` cannot know the
   assembled digest beforehand and may refuse with `archive-full`. The same
   limit applies to repairing a damaged image with a three-part build; a raw
   upload can repair it in place. Parts and images whose SHA-256 matches a project the caller can run are reused, not
   sent again. The answer holds a 5-minute, single-use upload URL, an
   `X-Trace-Upload-Token` header and a copy-ready `curl` command: `PUT
   --data-binary` for a raw image, `POST -F` multipart for a three-part build,
   or a 0-byte `POST` when everything is already cached. Exact fit in an app
   slot is checked during assembly, after the upload. Identical verified images
   are deduplicated too: after the upload is verified, the owner's projects
   share the bytes through hardlinks, which storage accounting counts once. This
   saves the owner's storage quota across projects without disclosing hidden
   project names.
   Direct binary uploads need a hosted server with accounts or a token, with
   `TRACE_PUBLIC_URL` set to an HTTPS origin or to loopback HTTP. Local stdio
   MCP and unauthenticated local servers do not expose hosted `/mcp` upload
   links and return `upload-unavailable`. Use the Lab page, or a hosted server.
   `firmware_build` and `firmware_register` remain for backward compatibility.
   `firmware_build` does **not** compile source: it assembles already-built,
   base64-encoded `bootloader_b64`, `partitions_b64`, and `firmware_b64` into
   a flash image of exactly the module's size and assigns it. `firmware_register`
    takes `flash_b64`, an already assembled raw ESP32 image of that size, or a
    single STM32F411CEU6 `.elf` or raw `.bin` image. Build ESP32
    firmware for the module's flash size: the boot loader reads the size from its
   header. Hosted MCP has an 8 MiB request limit for these, so upload raw images
   larger than 4 MiB with the direct upload or on the Lab page. Both legacy
   tools take `name`, current `expected` revision, and MCU `ref`. No remote
   paths or shell commands are accepted.
2. Call `firmware_scenario(name, expected, ref, scenario)` with the digital
   scenario below, adjusted to connected and reviewed pads.
3. Call `firmware_run(name, expected, ref, scenario_id)` to queue qualification.
   A separate firmware worker must be running. The answer's `next_step` names the
   ID for `lab_run_status`, which follows the run. Then inspect
   `firmware_results`. Use `firmware_trace(name, run_id, after, limit)` and
   continue with the returned `next` as `after` while `more` is true.
4. Call `firmware_qualification(name, revision)` and inspect each row and
   blocker. A run without checks, incomplete observations, or an unknown
   result does not qualify.

Every mutation requires the current `expected` revision. Run provenance binds
the design, revision, MCU, firmware hash, scenario, engine and origin.
Optional scenario `title` and `summary` are display metadata, stored separately
from the hashed scenario; changing them does not change the scenario digest.
Experiments use `kind="experiment"` and do not qualify. They run a saved scenario
for as long as you like. With a `source_run` they repeat that run's firmware and
scenario unchanged. The HTTP injection endpoint accepts manual input on
eligible classic ESP32 experiment GPIOs. MCP has no injection tool. For C6,
experiment admission and status report `injectable: []`; the HTTP endpoint
refuses manual input with `not-injectable`. Put all input changes in the
saved scenario before starting a C6 run.

### Diagnostic example

The diagnostic guest in `firmware/esp32_guest/lab_diagnostic` reads GPIO27,
raises GPIO25, waits for GPIO32 feedback, then lowers GPIO25. Build it with
PlatformIO before assembling its flash. This example requires all three GPIOs
to be connected to distinct nets in the declared MCU:

Its explicit pad initialization is diagnostic-only. The separate pulse
fixture wrapper also has fixture-only initialization; neither changes the
external production firmware. Reset output disable on modeled output pads can
show `Z` while a pull or register bits remain unknown. It is not a physical
measurement.

```json
{
  "id": "functional",
  "observe_from_ns": 1000000000,
  "end_ns": 15000000000,
  "inputs": [{"at_ns": 5000000000, "gpio": 27, "level": 1}],
  "feedback": [{"output": 25, "input": 32, "delay_ns": 200000000, "inverted": false}],
  "pulls": {"27": 0, "32": 0},
  "checks": [{"kind": "pulse", "gpio": 25, "level": 1, "min_ns": 200000000, "max_ns": 230000000}]
}
```

The equivalent low-level script is:

```text
P 27 0
P 32 0
F 25 32 200000000 0
I 5000000000 27 1
```

These timings are a diagnostic example, not a validated hardware threshold.
The guest's serial markers describe its intended sequence. Initial X or reset
observations can make the full-run pulse result unknown. This example checks
only the interval
from one second after power-on to the end, carrying forward the last known
levels. The trace still includes startup. Omit `observe_from_ns` to check
from power-on. Changing the window creates a different test and cannot clear
a previous failure.

### Timed UART and simulated peers

These inputs and peers require a classic ESP32. For a UART0 experiment at
115200 baud, 8N1, put these fields in a
`firmware_scenario` and call `firmware_run` with `kind: "experiment"`:

```json
{
  "id": "ping",
  "end_ns": 2000000000,
  "uart": [
    {"at_ns": 1500000000, "uart": 0, "baud": 115200, "hex": "7069"},
    {"at_ns": 1501000000, "uart": 0, "baud": 115200, "hex": "6e670a"}
  ],
  "checks": [{"kind": "serial", "contains": "ready", "after_ns": 1501260425}]
}
```

The two writes send `pi` and `ng` followed by LF. Each byte completes
86,806 ns after the preceding one. The check allows for up to 7 ns of chip
clock rounding after the newline. It sees only later UART writes, not a
boot message. The emulator timestamps writes to its transmit FIFO, not a
physical serial wire. Use at most 64 non-overlapping writes, 1,024 bytes
in total. An incomplete capture cannot verify a timed response. Once Trace
has verified the entire capture, an empty reply window fails `contains`
and passes `excludes`. A boot message does not count.

`firmware_network` takes `name`, `expected`, `ref`, `hostname`, `path`,
`message`, `gpio`, `level` and `end_ns`. Connect the assigned program to
the open `trace-netsim` access point and use the chosen hostname on
WebSocket port 80. The local peer offers DHCP, DNS and a single WebSocket
message, closes the connection and observes a new upgrade. Use ASCII:
100 bytes each for name and path, 256 for the message. The horizon is at
most 60 seconds. There is no external server, TLS, real radio or general
network transport. A GPIO event after handoff is a timing observation,
not proof of causation. Inspect `observed_sequence` in the network report.

On account-backed servers `firmware_storage(name, scenario_id)` reports
owner-wide used, reserved and available bytes. Owners also get disposable
records and, when available, an estimate from a previous scenario.
`firmware_storage_clear(name, ids)` removes only selected finished records
of that project. Only the project's owner can call it. The project can be active
or archived. Qualification runs and open runs are refused. Use unprefixed run
IDs. Quota can return before SQLite finishes purging the record.

### Serial checks

Add either form to a scenario's `checks`:

```json
{
  "id": "serial-example",
  "observe_from_ns": 1000000000,
  "end_ns": 15000000000,
  "checks": [
    {"kind": "serial", "contains": "LAB_DIAGNOSTIC PASS OUTPUT_LOW"},
    {"kind": "serial", "excludes": "Guru Meditation"}
  ]
}
```

Each check has exactly one of `contains` or `excludes`, with 1 to 256
printable ASCII characters. The latter is a useful crash check. On classic
ESP32, both search UART0 output since power-on by default, including ROM and
bootloader messages;
`observe_from_ns` does not limit serial output. A missing `contains` or a
found `excludes` fails. With no output, or output ending in the beginning of
the search text, an otherwise absent match is unknown. A restart or unmodelled
write can also make a passing check unknown. A failure stays a failure.
On ESP32-C6 the checks use timed UART0 bytes from application entry to the
first subsequent reset. The stored serial log still includes ROM and
bootloader text.

On classic ESP32, the second core starts at about 0.4 seconds and its startup
reset can make a check unknown. Set `observe_from_ns` after that startup for a scenario to pass,
as in the example. A serial check shows what firmware printed, not what the
board did.

Trace stores all the UART0 output of recordings, ordinary experiments and powered-on
devices. Of a qualification run it stores the first 64 KiB and the total byte
count, also when the run fails or its emulator crashes. Qualification checks use
the whole output, up to the limit of 8 MiB. A closed loop records hashes of
its guest outputs. A network experiment is limited to 64 KiB of serial output
and 10,000 events. Runs of older versions kept the first 64
KiB only. Read the text with
`firmware_serial(name, run_id)` or
`GET /api/projects/{name}/firmware/runs/{run_id}/serial`. Both need permission to
run because firmware can print credentials. Without `after` the response has the
first 64 KiB as `text`, with `bytes` and `truncated`. With `after`, a number of
bytes, it continues from there: use the returned `next` as `after` while `more` is
true. The firmware wrote the text, so treat it as data.

### Analog inputs

Analog inputs require a classic ESP32. The diagnostic in
`firmware/esp32_guest/lab_analog` reads GPIO34. For
example, with GPIO34 and GPIO25 connected to distinct reviewed nets:

```json
{
  "id": "analog-example",
  "observe_from_ns": 1000000000,
  "end_ns": 9000000000,
  "analog": [
    {"at_ns": 0, "gpio": 34, "mv": 1000},
    {"at_ns": 5000000000, "gpio": 34, "mv": 2000},
    {"at_ns": 7000000000, "gpio": 34, "mv": 1000}
  ],
  "checks": [
    {"kind": "pulse", "gpio": 25, "level": 1, "min_ns": 1800000000, "max_ns": 2200000000},
    {"kind": "serial", "excludes": "Guru Meditation"}
  ]
}
```

`analog` accepts up to 128 voltage changes, each with `at_ns`, `gpio` and
`mv`. GPIO must be 32 to 39, and voltage 0 to 3300 mV. Only single ADC1 reads
are modelled; ADC2 and continuous reads are not. Reading a pin before a
voltage is declared makes the run unknown. Declaring a voltage does not model
the pin's digital level.

The ADC code is the highest one whose voltage does not exceed the declared
voltage, using Espressif's ADC1 characterisation with a 1100 mV reference. A
real chip deviates: its reference lies between 1000 and 1200 mV. See [Patch
0015](../tools/esp32/qemu/README.md#patch-0015-adc1-readings-a-lines-of-the-lab-script)
for attenuation limits. An analog net cannot also have a digital input, pull,
feedback endpoint or digital check, or be driven by another analog GPIO. Two
voltage changes on the same GPIO cannot share a timestamp.

## Scenario and trace limits

Times are integer nanoseconds of chip time from power-on. `end_ns` is 1 to
9,007,199,254,740,991 (2^53 - 1, about 104 days). A qualification run refuses a
scenario in which any time is above 60,000,000,000 (60 seconds) with the code
`too-long-to-qualify`; run it as an experiment. Inputs occur before the end. Up
to 128 inputs, 16 feedback links and 128 checks are accepted. Pulls map GPIO
strings to 0 or 1. Checks are `pulse`, `quiet`, `level`, or `serial`; pulse
bounds are optional. Pins must be bound to reviewed connected nets. Conflicting
external drivers, pulls and assertions on externally driven nets are rejected.

Run kinds are `qualification` and `experiment` for scenario runs, and `start`
and `live` for recorded starts and powered-on sessions. `firmware_run` and the
HTTP `run` route accept only the first two. Sessions are started from the page
or with the HTTP `start` and `live` routes, recorded starts also with
`firmware_record` and on the command line.

Feedback is a delayed, optionally inverted **digital** connection from an
output to an input. It is not an analog, relay, or circuit simulation. The
model supports direct GPIO input reads, not GPIO input matrix routing to
peripherals. GPIO traces include modeled 0, 1, `Z` and `X`; reset and
unmodeled events can make otherwise passing checks unknown. Only the initial
power-on marker is ignored. A second reset at time zero counts as a reset.
Empty observations do not establish quiet. Events cover `[0, end_ns)` and
trace pages contain at most 512 events. UART events report untimed byte
counts with an approximate associated trace timestamp, not serial bytes or
timed UART activity.

### Undriven outputs

`Z` means the chip isn't driving the pin. If a checked output or feedback
source also has a pull-up, a pull-down or an unknown pull, the trace keeps
`Z` and records a separate `unknown` event with the same `gpio` and `at_ns`,
`reason: "undriven_pull"` and `pull` (`U`, `D` or `X`). Scenario `pulls`
set input bias. Neither they nor a resistor in the schematic establish the
voltage on an undriven output in Firmware Lab.

The check detail shows the first interval of uncertainty that reaches the
observation window, or the last one before it. Only a known drive on that
pin ends the uncertainty. The trace retains every event.

For example, suppose GPIO27 has an unknown pull at power-on and the firmware
drives it low at 422.1 ms. A **quiet** check starting at 1.5 s can pass if
the pin stays low. The check detail still reports the startup interval. A
quiet check covering startup stays `unknown` unless a transition proves it
failed. A drive exactly at the start of observation can still hide an edge;
quiet and pulse checks need the uncertainty to end **before** that boundary.

Other pins and serial checks use their own observations. If the pin feeds
an input through `feedback`, its earlier state could have changed what the
firmware did. In that case even a startup pull makes otherwise passing
checks `unknown`. Rerun a saved scenario to get new results; earlier runs
keep their original verdicts.

For electrical feedback, see [firmware in closed loop with a
circuit](firmware-coupling.md). For a recorded fault replay, see the
[controller example](../examples/garage-controller/firmware/README.md#replay-a-recorded-fault).
These sampled, model-dependent checks do not qualify a board or establish physical behavior.

## Hosted limits

A signed-in user may have four queued or running firmware runs across projects,
which leaves room for a long run, one of an agent, a powered-on device and a short
run. A project may have eight.
New firmware data is refused once the project owner's retained firmware data
and reserved run space reach the 512 MiB admission threshold across their
projects, even when an editor makes the request. Exceptions, commands and
bookkeeping can take usage slightly over that threshold.

The records of long runs count too. While a recording, an experiment or a device
works, Trace looks every few seconds at how much the owner's projects hold. It
ends the run when the 512 MiB are full. Room that the owner makes meanwhile
counts at once.

To make room, the project being written may discard old finished experiments,
finished recorded starts and sessions, and unused images. At most 50 finished
recorded starts and sessions are kept per project; the oldest go first.
Qualification runs and their events, current assignments, scenarios, exceptions,
and queued or running runs are retained. Data in another project is not removed;
write to that project to reduce its data, or delete its finished recordings with
`firmware_storage_clear`, which also works for an archived project. Images used only by older revisions
may be removed; their run records and traces still identify the image by its
hash. Register the same file again to use it in a new run. An old run cannot be
replayed from a different revision.

## Worker and access

Run a firmware worker as a **separate process** from the API or MCP server,
with access to the same `TRACE_HOME` store and a locally available trusted
QEMU Docker image. Docker must be able to bind-mount directories under
`TRACE_HOME`. Only a private, temporary run directory is mounted:

```sh
python -m tracecad.firmware.worker --origin local --image trace-emulator:local
```

Source checkouts still use this command. In the current stack, the separate
`firmware-worker` service sends each run to the `emulator` service instead of
starting a container. Older Compose files retain their combined worker behavior.

Use `--origin hosted` for a hosted-origin queue and run it against that same
hosted store. There is no automatic remote transfer. Origin must match the
queue: the HTTP service uses hosted origin when token or identity is enabled,
otherwise local; MCP uses its hosted configuration. The ordinary Trace worker is
separate. The worker polls projects and runs QEMU in constrained,
network-disabled containers, a fresh one for each run, with 512 MiB of memory
each. A local worker runs one emulator for each GiB of memory, at most six, and
shares them out [as a server does](hosting.md#firmware-runs). Execution or
stream errors are not passing evidence. Build the image from the same version as
Trace. With an older image, recordings, experiments, devices and qualification
runs end with "This emulator image is older than Trace. Build it again."

`tracecad firmware` hands its runs to the worker that serves the store. Without a
worker, a run in a local store waits, and the command says so. In the store of a
server with accounts or a token, the command refuses and starts nothing.

On startup, a worker removes containers and staging folders left by a dead
worker of the same store and marks its runs as interrupted. What they recorded
stays. If a worker dies, the containers of recordings, experiments and devices
end at once, and that of a qualification run at its own time limit. Recovery
assumes one worker host with the store and its Docker. A second local worker on the
same store stands by until the first one has ended.

The approved policy trusts any local or hosted worker with access to the store;
there is no worker enrollment or attestation. Origin and engine are provenance,
not proof of a particular machine. Protect the store and the worker's Docker
access accordingly. Project permissions still apply to API and MCP operations.

HTTP uses `/api/projects/{name}/firmware`. Requests and answers are JSON. These
routes serve the page: on servers with accounts they need its browser session.
Agents use the MCP tools instead.

- GET `capabilities` and `qualification` accept optional `revision`.
  Qualification also returns `can_review`.
- GET `history` accepts optional `revision`. It returns `older` (runs of other
  revisions), `times` (ISO 8601 UTC times keyed by run ID) and `reusable`
  (older firmware that fits the current revision, with its scenario IDs).
- GET `runs/{run_id}` returns the run. Its `work` says how far it is and how it
  ended, and is null for runs of older versions.
- GET `runs/{run_id}/trace` returns a page of at most 512 events, also while a
  recording or an experiment runs. It accepts `after` and `limit`, or `from_ns`
  in place of `after`: the page then begins at that chip time, and `state` has
  the last events of every pin before it. Qualification runs can be read this way
  too. Qualification runs and other recordings created by older versions are not
  stored in the order of time. They refuse a `from_ns` above 0 with the code
  `not-in-order`: read them from the start with `after`.
- GET `runs/{run_id}/marks` accepts `from_ns` and `to_ns`. It returns at most
  2,000 `marks`, places in a long record with the last events of every pin, and
  the number of `events` between the two times. Use it for an overview only. It
  refuses the same runs with `not-in-order`.
- GET `runs/{run_id}/serial` returns `text`, `bytes` and `truncated`. With
  `after`, and `limit` up to 262,144 bytes, it returns `data` (base64), `next`,
  `more` and `bytes`. It needs permission to run.
- GET `runs/{run_id}/live` answers for a powered-on session (kind `live`). Its
  query parameters are `events_after`, `serial_after` (a byte offset), `phase`
  (the phase last seen; omit it on the first request) and `wait` (0 to 10
  seconds). The answer has `run`, `phase`, `session`, `events`, `next`, `more`,
  `serial` (base64 `data`, `next`, `bytes` and `truncated`), `serial_allowed`
  and `injectable`. It returns early when events, serial bytes or the phase
  change, and at the deadline otherwise. Phases are `waiting`, `starting`, `on`,
  `stopping` and `off`.
- POST `register`, `build`, `scenario`, `run`, `inject` and `exception` take the
  corresponding fields above. `inject` also accepts supported classic ESP32
  live sessions. It is refused once the emulator has ended, including while
  Trace evaluates the checks.
- POST `start` takes `expected`, `ref` and optionally `end_ns`, 10 s of chip
  time by default, and records it. POST `live` takes `expected` and `ref` and
  powers a device on. Each returns the run.
- POST `stop` takes the `run_id` of a run of any kind and returns `stopping`:
  whether the worker still has to end it.
- POST `reuse` takes `expected`, `ref` and `from_revision`. It needs permission
  to write. It returns `revision`, `ref`, `target`, `image`, `scenarios` and
  `skipped`.
- PUT or POST `/api/projects/{name}/firmware/uploads/{upload_id}` takes the body
  that `firmware_upload_prepare` describes, with the link's
  `X-Trace-Upload-Token` header. This route is the exception to the browser
  session: it authenticates by that header alone. No cookie or `Authorization`
  header is used or mixed in. Each link works once. `401 upload-invalid` means
  the token is wrong, the user is no longer active or the grant was revoked.
  `409` (`upload-in-progress` or `upload-used`) means the link is busy or
  spent. `410 upload-expired` means it is older than 5 minutes. `400` (size,
  digest or format mismatch), `408` (transfer or idle timeout), `413`
  (oversized upload) and `409 upload-source-gone` (cached source unavailable at
  commit) consume the single-use link. A `405` or `429` answer leaves the link
  usable.

A refusal or conflict answers with `detail` and a stable `code`, for example
`no-firmware` or `already-on`. MCP has no tools for live sessions or the list of
older runs.

Open runs are also in `GET /api/projects/{name}/lab/runs`, under `firmware`, with
`places`, the number of emulators. There, and in `lab/runs/{id}`,
`lab/runs/{id}/stop` and `lab/limit`, a firmware run has its ID with `fw-` before
it. The routes under `firmware/` take the ID without it.

## Exceptions and manufacturing

Only failed runs decide whether firmware blocks a PCB package:

| Qualification | Gate step `firmware` | PCB package |
|---|---|---|
| Every required test passed | `pass` | Not blocked |
| Passed, with recorded exceptions | `pass` | Not blocked |
| Missing, unsupported, unknown or ended with an error | `skipped` | Not blocked. The checklist says that the firmware is not verified |
| At least one unresolved failed run | `fail` | Blocked unless each failure is overridden with a reason |

`firmware_qualification` still reports every gap as a blocker of the
qualification itself. Changing or removing a scenario or image does not erase
a known failure. A later passing identical test resolves it. Alternatively,
an editor or an editing agent can record a release override with a reason for
each failure in **Checks → Release package**. The original failure remains
recorded; an override does not turn it into a pass.

Separately, a firmware qualification exception documents a gap in coverage.
The HTTP route `exception` takes
a `hardware` or `risk` exception for eligible missing, unsupported, or unknown
coverage, with a reason and the current qualification fingerprint. It needs a
signed-in owner with review permission, and the server records the actor. The
web app has no form for it, and MCP does not expose it. A failure, pending run,
execution error, missing image, or inventory issue cannot be excepted.

Firmware qualification is independent of the PCB package's other checks:
passing or excepting firmware coverage does not waive KiCad, simulation, or
other manufacturing gates. Inspect the package gate and checklist separately.
Neither emulation nor an exception is physical hardware proof.
Packages made before v0.10.0 must be made again because the stored firmware
qualification has a new shape.
