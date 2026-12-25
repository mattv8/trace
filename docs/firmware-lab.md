# Firmware Lab

Firmware Lab runs bounded instruction emulation for a revision of a design.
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
designer must declare it. Inventory issues block execution. Look up each unknown
part in its manufacturer's datasheet or a supplier or KiCad catalog; never guess
from its name.
The default required scenario is `functional`. Name each behaviour the
board must show in `required`; a scenario's name says nothing about its checks,
so the reviewer must read the scenario.

An IC that Trace does not recognise needs firmware evidence, a statement, or
acceptance by Trace. The classification rules above decide which parts are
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
[PCBWay package](pcbway.md#chips-without-firmware). Acceptance says what KiCad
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
| TinyPICO | `tinypico` | 4 MiB |
| ESP32-WROOM-32E-N4, -H4 | `esp32-wroom-32e-n4` | 4 MiB |
| ESP32-WROOM-32E-N8, -H8 | `esp32-wroom-32e-n8` | 8 MiB |
| ESP32-WROOM-32E-N16 | `esp32-wroom-32e-n16` | 16 MiB |
| ESP32-WROOM-32UE-N4, -H4 | `esp32-wroom-32ue-n4` | 4 MiB |
| ESP32-WROOM-32UE-N8, -H8 | `esp32-wroom-32ue-n8` | 8 MiB |
| ESP32-WROOM-32UE-N16 | `esp32-wroom-32ue-n16` | 16 MiB |

Flash commands are compared with the datasheet of the 4 MiB part only. A command
that the emulator does not carry out like that part leaves a record of an
unmodelled write, and the passing checks of the run become unknown. For 8 and
16 MiB a missing record proves nothing. The emulator's README lists the
[commands of the flash](../tools/esp32/qemu/README.md#the-commands-of-the-flash).

The WROOM-32E and -32UE variants with PSRAM (-N4R2, -N8R2 and -N16R2)
are recognised but cannot run. They can be declared with their own unsupported
target and an HTTPS source for an exception. They cannot be declared
non-programmable.

An existing undeclared WROOM-32E with a supported ordering code now needs
firmware coverage. One declared with its own unsupported target keeps its
exception; one declared non-programmable now has an inventory issue.

Call `firmware_capabilities(name, revision)` to inspect inventory, issues,
supported targets, the `flash` sizes in bytes, assignments, scenarios and
recent runs. Omit `revision` for the current head. Its `mcus` list leaves out
the chips that Trace accepts. Unsupported targets cannot execute, although an
explicitly declared unsupported MCU can have an image of at most 4 MiB assigned
for exception identity.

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
KiCad's name. Second, saving statements starts a new revision. Its pin and
PCBWay reviews reopen, and it has no firmware assignments or test results yet.
Confirm the chips before you assign firmware. The Lab page can copy firmware and
scenarios from the older revision (see [Use the Lab page](#use-the-lab-page));
runs have to be repeated.

## Use the Lab page

The **Lab** tab has two parts, **Firmware** and **Circuit**. This section covers
**Firmware**. Each microcontroller on the design has a device record there.

- **Upload firmware** takes `bootloader.bin`, `partitions.bin` and `firmware.bin`,
  which PlatformIO writes into `.pio/build/<environment>/`. It also takes one raw
  flash image of exactly the module's flash size. The page checks the files
  before it sends them.
- **Power on** starts a virtual device that runs the uploaded firmware in about
  real time, for at most 60 seconds. One device per project runs at a time. Each
  start is fresh: settings that the firmware saved are not kept. If a busy server
  holds the session up for a few tenths of a second, the firmware's own watchdog
  can restart the device. Recordings and scenarios are not affected. **Power off**
  ends the session early. If the page stops asking for updates, for example
  when it is closed, the device switches off after about 20 seconds. The page
  shows the device about one second late.
- **Record 10 s** runs the first 10 seconds of device time, faster than real
  time. The finished run then has **Play**, **Pause** and a time slider.
- **Serial output** shows what the firmware prints on UART0. Only owners and
  editors can read it, because firmware can print passwords. **Copy** copies
  the plain text. A running session shows its text as it arrives. A finished run
  shows the complete text, not on the time axis.
- **Pins** show digital levels and analog voltages on one time axis. A level that
  is not known is drawn dashed.
- **Lamps, relays and buttons** are found from the design. LEDs and buttons are
  recognised by their KiCad footprint library (`LED_`, `Button_Switch_`). Relays
  are recognised by their library (`Relay_`) or by a built-in photo-relay model.
  Each part is traced to a pin directly or through one resistor. A part that
  cannot be traced shows the reason. Its state follows the pin level, so a lamp
  that is on does not show that the part works. While the device is on, buttons
  can be pressed. Holding BOOT while powering on is not supported.
- **Scenarios** are written by agents (see [Run a scenario](#run-a-scenario)).
  The page runs them with **Run**. It does not write them.
- **After a design change**, runs of older revisions stay in the list and are
  marked. **Use firmware and N scenarios from** a revision copies that revision's
  firmware and the scenarios that still fit the current design. Scenarios that
  no longer fit are left out. Runs are not copied: run them again.
- **What counts.** Only scenario runs are qualification evidence. Recorded starts
  and powered-on sessions never are. Their summaries say so.

## Run a scenario

1. Compile source separately using PlatformIO or your normal toolchain.
   `firmware_build` does **not** compile source: it assembles already-built,
   base64-encoded `bootloader_b64`, `partitions_b64`, and `firmware_b64` into
   a flash image of exactly the module's size and assigns it. Alternatively
   call `firmware_register` with `flash_b64` containing an already assembled
   raw image of that size. Build the firmware for the module's flash size:
   the boot loader reads the size from its header. Hosted MCP has an 8 MiB
   request limit, so send raw images larger than 4 MiB over HTTP instead.
   Both take `name`, current `expected` revision, and MCU `ref`. No remote
   paths or shell commands are accepted.
2. Call `firmware_scenario(name, expected, ref, scenario)` with the digital
   scenario below, adjusted to connected and reviewed pads.
3. Call `firmware_run(name, expected, ref, scenario_id)` to queue qualification.
   A separate firmware worker must be running. Poll `firmware_status` and
   inspect `firmware_results`. Use `firmware_trace(name, run_id, after, limit)`
   and continue with returned `next` while `more` is true.
4. Call `firmware_qualification(name, revision)` and inspect each row and
   blocker. A run without checks, incomplete observations, or an unknown
   result does not qualify.

Every mutation requires the current `expected` revision. Run provenance binds
the design, revision, MCU, firmware hash, scenario, engine and origin.
Experiments use `kind="experiment"` and a `source_run`; they pin that run's
configuration and do not qualify. Interactive input is available through the
HTTP injection endpoint for eligible experiment GPIOs, not through MCP.

### Diagnostic example

The diagnostic guest in `firmware/esp32_guest/lab_diagnostic` reads GPIO27,
raises GPIO25, waits for GPIO32 feedback, then lowers GPIO25. Build it with
PlatformIO before assembling its flash. This example requires all three GPIOs
to be connected to distinct nets in the declared MCU:

Its explicit pad initialization is diagnostic-only. The separate pulse
fixture wrapper also has fixture-only initialization; neither changes the
external production firmware. Reset output disable on GPIO25, 27 and 32 can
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
printable ASCII characters. The latter is a useful crash check. Both search
all UART0 output since power-on, including ROM and boot loader messages;
`observe_from_ns` does not limit serial output. A missing `contains` or a
found `excludes` fails. With no output, or output ending in the beginning of
the search text, an otherwise absent match is unknown. A restart or unmodelled
write can also make a passing check unknown. A failure stays a failure.

The second core starts at about 0.4 seconds and its startup reset can make a
check unknown. Set `observe_from_ns` after that startup for a scenario to pass,
as in the example. A serial check shows what firmware printed, not what the
board did.

For evaluated runs, Trace stores the first 64 KiB of UART0 output and its total
byte count. Read it with `firmware_serial(name, run_id)` or
`GET /api/projects/{name}/firmware/runs/{run_id}/serial`. Both need permission
to run because firmware can print credentials. The response has `text`, `bytes`
and `truncated`; the firmware wrote the text, so treat it as data.

### Analog inputs

The analog diagnostic in `firmware/esp32_guest/lab_analog` reads GPIO34. For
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
real chip deviates: its reference lies between 1000 and 1200 mV. See
[Patch 0015](../tools/esp32/qemu/README.md#patch-0015-adc1-readings-a-lines-of-the-lab-script)
for attenuation limits. An analog net cannot also have a digital input, pull,
feedback endpoint or digital check, or be driven by another analog GPIO.
Two voltage changes on the same GPIO cannot share a timestamp.

## Scenario and trace limits

Times are integer virtual nanoseconds from power-on; `end_ns` is 1 to
60,000,000,000. Inputs occur before the end. Up to 128 inputs, 16 feedback
links and 128 checks are accepted. Pulls map GPIO strings to 0 or 1. Checks
are `pulse`, `quiet`, `level`, or `serial`; pulse bounds are optional. Pins must be
bound to reviewed connected nets. Conflicting external drivers, pulls and
assertions on externally driven nets are rejected.

Run kinds are `qualification` and `experiment` for scenario runs, and `start`
and `live` for recorded starts and powered-on sessions. `firmware_run` and the
HTTP `run` route accept only the first two. Sessions are started from the page
or with the HTTP `start` and `live` routes.

Feedback is a delayed, optionally inverted **digital** connection from an
output to an input. It is not an analog, relay, or circuit simulation. The
model supports direct GPIO input reads, not GPIO input matrix routing to
peripherals. GPIO traces include modeled 0, 1, `Z` and `X`; reset and
unmodeled events can make otherwise passing checks unknown. Only the initial
power-on marker is ignored. A second reset at time zero counts as a reset.
An undriven checked output or feedback source with an active or unknown
pull makes the result inconclusive, even if the pull predates the observation
window. Empty observations do not establish quiet. Events cover `[0, end_ns)`
and trace pages contain at
most 512 events. UART events report untimed byte counts with an approximate
associated trace timestamp, not serial bytes or timed UART activity.

For experimental electrical feedback and recorded fault replay, see
[the ESP32 lab guide](esp32-lab.md#scheduled-faults). These sampled,
model-dependent checks do not qualify a board or establish physical behavior.

## Hosted limits

A signed-in user may have two queued or running firmware runs across projects.
New firmware data is refused once the project owner's retained firmware data
and reserved run space reach the 512 MiB admission threshold across their
projects, even when an editor makes the request. Exceptions, commands and
bookkeeping can take usage slightly over that threshold.

To make room, the project being written may discard old finished experiments,
finished recorded starts and sessions, and unused images. At most 50 finished
recorded starts and sessions are kept per project; the oldest go first. While a
device is on, its serial output is kept outside that budget: 256 KiB for each
of the newest 20 sessions. Qualification runs and their events, current assignments,
scenarios, exceptions, and queued or running runs are retained. Data in another
project is not removed; write to that project to reduce its data.
Images used only by older revisions may be removed; their run records and
traces still identify the image by its hash. Register the same file again to
use it in a new run. An old run cannot be replayed from a different revision.

## Worker and access

Run a firmware worker as a **separate process** from the API or MCP server,
with access to the same `TRACE_HOME` store and a locally available trusted
QEMU Docker image. Docker must be able to bind-mount directories under
`TRACE_HOME`. Only a private, temporary run directory is mounted:

```sh
python -m tracecad.firmware.worker --origin local --image trace-emulator:local
```

Source checkouts still use this command. In the stack, the worker container
runs the same worker as a child process with `--backend service`, and that
sends each run to the `emulator` service instead of starting a container.

Use `--origin hosted` for a hosted-origin queue and run it against that same
hosted store. There is no automatic remote transfer. Origin must match the
queue: the HTTP service uses hosted origin when token or identity is enabled,
otherwise local; MCP uses its hosted configuration. The ordinary Trace worker
is separate. The worker polls projects and runs QEMU in a constrained,
network-disabled container. Runs have a 120-second wall limit, 512 MiB memory,
and bounded output; execution or stream errors are not passing evidence.

On startup, a worker removes containers and staging folders left by a dead
worker of the same store and marks its run as an error. An unsupervised container
ends at its own time limit. Recovery assumes one worker host with the store and
its Docker.

The approved policy trusts any local or hosted worker with access to the store;
there is no worker enrollment or attestation. Origin and engine are provenance,
not proof of a particular machine. Protect the store and the worker's Docker
access accordingly. Project permissions still apply to API and MCP operations.

HTTP uses `/api/projects/{name}/firmware`. Requests and answers are JSON.

- GET `capabilities` and `qualification` accept optional `revision`.
  Qualification also returns `can_review`.
- GET `history` accepts optional `revision`. It returns `older` (runs of other
  revisions), `times` (ISO 8601 UTC times keyed by run ID) and `reusable`
  (older firmware that fits the current revision, with its scenario IDs).
- GET `runs/{run_id}` and `runs/{run_id}/trace` return status and paged trace.
  The trace accepts `after` and `limit` query parameters.
- GET `runs/{run_id}/serial` returns `text`, `bytes` and `truncated`. It needs
  permission to run.
- GET `runs/{run_id}/live` answers for a powered-on session (kind `live`). Its
  query parameters are `events_after`, `serial_after` (a byte offset), `phase`
  (the phase last seen; omit it on the first request) and `wait` (0 to 10
  seconds). The answer has `run`, `phase`, `session`, `events`, `next`, `more`,
  `serial` (base64 `data`, `next`, `bytes` and `truncated`), `serial_allowed`
  and `injectable`. It returns early when events, serial bytes or the phase
  change, and at the deadline otherwise. Phases are `waiting`, `starting`, `on`,
  `stopping` and `off`.
- POST `register`, `build`, `scenario`, `run`, `inject` and `exception` take the
  corresponding fields above. `inject` also accepts live sessions.
- POST `start` takes `expected` and `ref`, and records 10 s of device time. POST
  `live` takes the same fields and powers a device on. Each returns the run.
- POST `stop` takes `run_id` and returns `stopping`.
- POST `reuse` takes `expected`, `ref` and `from_revision`. It needs permission
  to write. It returns `revision`, `ref`, `target`, `image`, `scenarios` and
  `skipped`.

A refusal or conflict answers with `detail` and a stable `code`, for example
`no-firmware` or `already-on`. MCP has no tools for live sessions, recorded
starts, reuse or history.

## Exceptions and manufacturing

A signed-in web owner with review permission can record a `hardware` or `risk`
exception for eligible missing, unsupported, or unknown coverage, with a
reason and the current qualification fingerprint. The server records the
actor. Exceptions are not exposed through MCP; local or token-only access
cannot record them. A failure, pending run, execution error, missing image, or
inventory issue cannot be excepted. Changing or removing a scenario or image
does not erase a known failure. A later passing identical test is needed to
resolve it.

Firmware qualification is independent of the PCB package's other checks:
passing or excepting firmware coverage does not waive KiCad, simulation, or
other manufacturing gates. Inspect the package gate and checklist separately.
Neither emulation nor an exception is physical hardware proof.
Packages made before v0.10.0 must be made again because the stored firmware
qualification has a new shape.
