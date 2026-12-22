# What firmware evidence is worth

Firmware evidence is a record of what a firmware build did in a model, stored with the conditions it ran under. The design gates read these records. This page says what a record can support and what it cannot. The running guide is [Running firmware in the emulator](esp32-lab.md).

## The rule

No mock and no emulation is hardware proof. A passing gate on an emulated record means that the firmware behaved as the model shows, under the recorded conditions. It does not mean that the board behaves that way.

For a design decision, this has three consequences:

- A gate that an emulated record meets does not close a design item that needs a measurement on a real board. The Lab lists those items separately, as the design items no record can close.
- A record does not replace a measurement of the physical pins, the supply, the contacts or the radio.
- A result that depends on a change made to the system under test is a result about the changed system. The record lists each change, and the Lab says when a result is steered.

## Methods

A record's `method` says what produced it. The table lists each label the code defines.

| Method | What produced it | What it can support | What it cannot support |
|---|---|---|---|
| `calculation` | The host's encoded RMT ticks, captured on the host. No chip was emulated. | The `lab-stimulus` and `export-stimulus` gates: a circuit input, from a known capture. | Any firmware gate. The Lab's copy says: "Encoded RMT ticks captured on the host. No chip was emulated." |
| `mock` | Not written by any code in this version. | Nothing. No gate lists `mock`. | Everything. The Lab's copy says: "A mock result cannot meet a firmware gate." |
| `emulated-peripheral` | The pulse acceptance and the fault acceptance. Both run fixture firmware with the real IDF driver on the patched emulator, with no network. | The `firmware-pulses` gate, which the pulse acceptance produces; the `firmware-faults` gate, which the fault acceptance produces; and the `lab-stimulus` gate by its list. | Physical pin timing, drive strength and power-up glitches, and any board other than the subject target. |
| `emulated-system` | A firmware run on a simulated network. | The `firmware-network`, `firmware-ota` and `lab-stimulus` gates, as their allow-lists state. | A real Home Assistant, GitHub-initiated updates, RF, range and antenna, and the WPA2 handshake and encryption, as the fixed exclusions list them. |

A fault record meets the `firmware-faults` gate only when every fault scenario passes all its checks and the record has no blocker. A record of a run in which the model reports a case it does not implement does not meet it. See [what to expect from a real run](esp32-lab.md#what-to-expect-from-a-real-run).

No code in this version writes a record with method `mock`. The Lab can still show one: its copy reads "RMT calls replaced by a timer model at link time. The real driver did not run." It shows every gate on such a record as Blocked, with "A mock result cannot meet a firmware gate."

## Interventions

An intervention is any change made to the system under test, or to its emulator, that a real board would not have. A record lists every intervention, so a reader can see what was done to the system before judging the result. Each intervention has an `id`, a `kind` and a description.

The three kinds the code defines:

- `environment`: a condition of the emulator, such as the seed, the instruction-count options, the RTC base, a synthetic eFuse, the flash image or the image that ran. The firmware ran unchanged under it. The pulse acceptance records six of these. Both acceptance commands also record the fixture's build record as an environment intervention with the id `build-record`, and the record's digest is in its description. The fault acceptance adds one environment intervention for each case whose action is not a poke: its id is the case id, then `fault-0-`, then the action's name, as in `A7-dig-fault-0-reset`.
- `guest-state`: a write made into the running image from outside, such as a memory or register write. The firmware then runs in a state the real image would not reach by itself. The gate requires the intervention's `image_sha256` to match the subject's firmware, a positive `count`, and a non-empty `confirmed_by`. A record with a `guest-state` intervention carries the label "unmodified image, steered execution". The pulse acceptance writes none. The fault acceptance writes one for each poke case: `A9-gpio-out`, `A9-gpio-enable`, `A9-gpio-out-sel`, `A9-idle-level` and `A9-end-marker`. Each records the image's SHA-256, a `count` of 1 when the poke's pair holds the write, and the write that confirms it in `confirmed_by`. A poke whose pair holds no write has a `count` of 0 and no confirmation, and the gate blocks it.
- `guest-image`: an image that differs from the release build. The gates allow it, but no code in this version writes a record with this kind. A result that uses it applies to that image only.

## The subject

A record's subject has a kind and a target. The acceptance commands take both from the build record, `build.json`, that the build tool writes beside the outputs of a build.

**The kind** follows the record's `subject` word. The mapping is `RECORD_SUBJECTS` in `tracecad/esp32/record.py`, and the build tool's README gives each word's meaning:

| Subject word in `build.json` | Kind in the evidence | What the build is |
|---|---|---|
| `fixture` | `fixture` | A test application that links the controller sources. It is the build the pulse and fault acceptances run. |
| `firmware-image` | `production-image` | The firmware's own environment, unchanged. |
| `profile-image` | `profile-image` | An image of a derived profile: another board or environment built from the repository's flags. It is not the firmware's production image. |
| `test-key-image` | `test-key-image` | A build with a substituted test signing key, whatever its profile. |

**The target** is the build profile's name, as the record states it in `profile`. It is a name, not a board. The build tool ships the profiles `tinypico`, `mini` and `fixture-native-rmt`, and a record of a derived profile names that profile. The page shows the name as given. A name must match `^[a-z0-9][a-z0-9._-]{0,63}$` (`TARGET_PATTERN` in `tracecad/evidence.py`).

**A build directory without a build record** is refused by `tracecad esp32 accept` and `tracecad esp32 accept-faults`. The message is "build record is required", and the command exits with status 2 and writes no record. A record that is present but does not match its outputs, or names another source commit, is refused with its own message in the same way.

## The gates

A gate is a named claim about a record. The code's allow-lists decide what the gate accepts. A gate passes only when the record has no blocker. The claims below are the code's own words, from `GATES` in `tracecad/evidence.py`.

| Gate | Claim | Methods | Scenarios | Subject kinds | Intervention kinds | Repeatability |
|---|---|---|---|---|---|---|
| `firmware-pulses` | The controller source, through the real IDF RMT driver, programs the modelled RMT and GPIO matrix so GPIO25/27 are high 250 ms and GPIO32 2200 ms, and GPIO26 is never configured | `emulated-peripheral` | `A1`, `A2`, `A3`, `A4`, `A5`, each exactly once | `fixture` | `environment`, `guest-image` | shape |
| `firmware-faults` | Named faults were injected and the modelled closure durations were recorded | `emulated-peripheral` | the 17 cases `A6-pro`, `A6-app`, `A6-both`, `A7-dig`, `A7-mwdt0-sys`, `A7-mwdt1-sys`, `A7-mwdt0-cpu`, `A7-mwdt1-cpu`, `A7-rtcwdt-sys`, `A7-rtcwdt-rtc`, `A7-poweron`, `A8`, `A9-gpio-out`, `A9-gpio-enable`, `A9-gpio-out-sel`, `A9-idle-level`, `A9-end-marker`, each exactly once, with closures | `fixture` | `environment`, `guest-state`, `guest-image` | shape |
| `firmware-network` | The firmware image exhibited the specified provisioning, network, relay-command and manual-upload refusal outcomes in emulation | `emulated-system` | `B1` to `B8`, each exactly once | `production-image`, `profile-image` | `environment`, `guest-state` | outcome |
| `firmware-ota` | The test-key image exhibited the specified manual-upload refusals and accepted, booted and confirmed the replacement in emulation | `emulated-system` | `B8`, exactly once | `test-key-image` | `environment`, `guest-state`, `guest-image` | outcome |
| `lab-stimulus` | This pin trace may drive Lab co-simulation | `calculation`, `emulated-peripheral`, `emulated-system` | none; it reads a stimulus, not scenarios | any | `environment`, `guest-state`, `guest-image` | none |
| `export-stimulus` | This stimulus may feed PCB export qualification | `calculation` | none | none | none | none |

Every result of the `firmware-faults` gate carries the label "reports closure durations and answers no safety question" (`_result` in `tracecad/evidence.py`). A fault record is a statement about what the model recorded in each case. It is not a statement that the event is safe.

Networked scenarios are not part of this version: the `firmware-network` and `firmware-ota` gates are defined here and are blocked, because no command in this version writes the records they need.

### What only a measurement can close

The code names the design items that an emulated record cannot close. The names are:

- `startup`, `stuck-contact`, `contacts`, `supply` and `slow-power-down`. A record never closes these. The Lab lists them as items no record can close.

The fixed list of things no firmware record is evidence for has eleven entries. The five design items above are one part of it. The other six are:

- physical pin timing, drive strength and power-up glitches;
- RF, range and antenna;
- the WPA2 handshake and encryption;
- a real Home Assistant;
- GitHub-initiated updates;
- any board other than the subject target.

Every record carries this list in `not_evidence_for`, with any limitations the record adds. The pulse record adds none.

### Why a gate refuses a record

A gate refuses a record for any of the reasons below. Each reason appears in the record's `blockers` list as the text shown. Placeholders are in angle brackets.

**Every gate**

| The record | What `blockers` says |
|---|---|
| has a method the gate does not list | `Method <method> is not allowed.` |
| has a subject kind the gate does not list | `Subject kind <kind> is not allowed.` |
| has a subject or emulator digest that is not 64 lower-case hexadecimal characters | `Subject <name> must be a valid SHA-256.` or `Emulator <name> must be a valid SHA-256.` |
| lacks a required scenario, or repeats one | `Scenario <id> must appear exactly once.` |
| has a scenario that did not pass | `Scenario <id> did not pass.` |
| has a scenario without checks | `Scenario <id> has no checks.` |
| has a scenario check that is not `pass` | `Scenario <id> check <name> is fail.` or `... is unknown.` |
| has a scenario with fewer than three runs | `Scenario <id> requires at least three runs.` |
| has a scenario whose reproducibility is not the gate's kind | `Scenario <id> requires shape reproducibility.` or `Scenario <id> requires outcome reproducibility.` |
| is a shape gate whose scenario lacks a pin-trace digest, a shape digest or a CPU-time spread | `Scenario <id> requires pin_trace_sha256.`, `requires shape_sha256.` or `requires cpu_time_spread_ns.` |
| has an intervention of a kind the gate does not list | `Intervention <id> kind <kind> is not allowed.` |
| has a `guest-state` intervention whose `image_sha256` is not a valid digest | `Intervention <id> image_sha256 must be a valid SHA-256.` |
| has a `guest-state` intervention whose `image_sha256` is not the subject's firmware digest | `Intervention <id> image_sha256 does not match subject firmware_sha256.` |
| has a `guest-state` intervention whose `count` is not positive | `Intervention <id> count must be positive.` |
| has a `guest-state` intervention without a `confirmed_by` | `Intervention <id> confirmed_by must be non-empty.` |
| does not validate as a record | `Evidence error: <the validation error>` |

**The fault gate, `firmware-faults`**

| The record | What `blockers` says |
|---|---|
| has a scenario whose checks are not the fourteen fault checks, in this order: `runs`, `complete`, `modelled`, `pins`, `trace-digest`, `shape`, `fault`, `fired`, `trigger`, `trigger-pad-high`, `action-observed`, `closures-agree`, `closure-rows`, `sequence` | `Scenario <id> checks are not the fault policy checks.` |
| has a scenario with more than 256 closure rows | `Scenario <id> exceeds the closure row limit.` |
| has a closure whose window is longer than the fault run's 20 seconds | `Scenario <id> closure window exceeds the fault run bound.` |
| has a scenario with no closures | `Scenario <id> requires closures.` |
| does not have exactly one fault intervention for a scenario, with the id `<id>-fault-0-<action>` and the kind `guest-state` for a poke and `environment` for the others | `Scenario <id> requires exactly one <id>-fault-0-<action> intervention of kind <kind>.` |

**The two networked gates, `firmware-network` and `firmware-ota`**

| The record | What `blockers` says |
|---|---|
| has no contract marker `tierb-v2` | `Record has no tierb-v2 contract marker.` |
| has a scenario whose checks are not the exact check names of that scenario for its subject kind, in order | `Scenario <id> checks are not the contract checks for this subject kind.` |
| has a scenario with no launch identities | `Scenario <id> has no launch identities.` |
| has a scenario that repeats a launch identity | `Scenario <id> repeats a launch identity.` |
| has a scenario with fewer than three distinct launch identities | `Scenario <id> needs at least three distinct launch identities.` |

One check can never pass. It is `ap-outage-not-covered`, the one check of scenario `B5`, the access point outage. A record that carries it as `pass` is blocked with `Scenario B5 check ap-outage-not-covered cannot pass: B5 is not covered.`

## Repeatability

The code defines two kinds. Each claims a different thing.

- `shape`: the scenario ran at least three times, and the pin-trace shape was the same in every run. The record stores the shape digest and the pin-trace digest, and the largest difference in virtual time between runs, as `cpu_time_spread_ns`. The spread is taken for each position in the event lists, which must have the same length in every run. The claim is that the pulses repeat in shape. CPU-timed edges can differ between runs, and three runs do not cover every timing.
- `outcome`: the scenario ran at least three times, and the same checks passed in each run. No shape digest is stored. The claim is that the result repeats.

The fault scenarios use `shape` and also two checks that compare the runs beyond the shape:

- `sequence`: every run's fault sequence must equal the first run's, in order. The sequence holds the `F` begin and end records, each reset record with its mask and causes, and each change of a relay pad (GPIO25, 27 or 32), in the tap's own order. It holds no times, so it shows where a reset lies among the relay changes, which the shape does not show.
- `closures-agree`: every run must give a closure list, and every list must match the first run's in length and, at each position, in fault name, pin, and whether the closure ended. Closure times are not compared. A CPU-timed closure is not reproducible to the nanosecond, so the times are not part of this check. The stored closure times are the first run's.

## Storage

Records and pin traces are stored as JSON files in the project's store directory:

- the record, at `projects/<project>/firmware-evidence/<sha256>.json`;
- a pin trace, at `projects/<project>/pin-traces/<sha256>.json`.

The store directory is `$TRACE_HOME`, or `.trace` in the current directory. A file's name is the SHA-256 digest of its canonical content: the JSON with sorted keys and no spaces. A record's name and its digest are the same value, so a record can be checked by computing its digest. The project name must be lower-case letters and digits, with single hyphens between them.

The writer does not overwrite a file. If a file with the same name already exists and differs, the write fails. A pin trace is written before the record that refers to it.

The Lab reads the store and checks each file's name against its content. It does not show a record whose name and content disagree. It lists that file as unreadable, with the reason "name does not match content". For a pin trace, the same check refuses the file, and the Lab shows that it could not load the trace. A file that cannot be read for another reason is also listed, with its reason. The reader never changes a file.

### What a record cannot show

A record shows what it states and what its content allows. It does not show who wrote it, and the page does not check that.

- **Who wrote a record.** A record's name is the SHA-256 digest of its canonical content. A name that matches its content shows that the content is the content the name was computed from. It does not show who wrote the content. Nothing is signed. The build record's own statement says the same: the record is not signed, so it shows consistency only, not where the build came from (`tracecad/esp32/record.py`).
- **A record placed by hand.** A well-formed record that is put in the store by hand, under its own digest, is read and shown like a record a command wrote. Its gates are evaluated on its content, and the page shows the result.
- **What a gate checks.** A gate evaluates the record's content. It cannot check that the runs the record describes happened. For the fault gate, the evaluation also refuses a record whose own content contradicts what the command can write, such as a closure on a pin that is not one of the relay pins (25, 27 or 32), or a closure duration outside its window.
- **The build claim.** The Source line on the page shows the commit from the record's subject, and the claim about that commit comes from the build record. The acceptance command reads the build record and checks each output's bytes against the SHA-256 the record states, before it uses the record (`read_build_record`, `tracecad/esp32/record.py`). The page says "per the image's build record" when the claim is verified and "build record does not confirm this commit" when it is not.
- **The store.** The store's root is created with mode 0700, for the owner only, when it does not exist; an existing root keeps its mode (`tracecad/store.py`). The evidence readers refuse a symbolic link at the evidence directory and at a record or pin-trace file (`tracecad/lab_evidence.py`). Otherwise they resolve the project as the rest of the application does. Reading a project's own files, its design, its head and its revision sources, has no size limit.
- **The reader's bounds.** The Lab reads at most 64 record files and 8 other files. A record file over 1 MiB, a pin trace over 8 MiB, a trace longer than 900 seconds, a trace with more than 10,000 events, or more than 1,024 resets is refused. The view shows at most 2 MiB of one record and 16 MiB of records in all. A file over a bound is listed as unreadable or refused, and is not shown in part.

## Worked example

This example is labelled as an example. It shows how to read one pulse record. The values are illustrative, not from a real run.

**The method and the subject.** The record's `method` is `emulated-peripheral`, and its subject is kind `fixture` with the target `fixture-native-rmt`, the name of the fixture build's profile. Read this as: a fixture firmware, run in the emulator with the real driver. For a fixture, the subject's `source_commit_verified` is `true` only when the build record states both `source_commit_verified` (the firmware commit) and `fixture_commit_verified` (this repository's commit of the fixture's own files) as `true`. In the example both are `true`, so the page's Source line reads "per the image's build record". With either flag `false`, the subject's value is `false` and the line reads "build record does not confirm this commit".

**The emulator.** The `emulator` block names the base commit, the hashes of the patch series and of the emulator binary, the options and the seed value. A reader can compare the binary hash with a hash computed the same way from the image:

```sh
docker run --rm --pull never --network none --entrypoint sh trace-esp32-qemu:local -c 'sha256sum "$(command -v qemu-system-xtensa)"'
```

The seed value is the emulator's `-seed` option.

**The models.** The `models` list names each model of the emulator, with its version and each rule's basis. A rule with the basis `assumed` is a choice the project made. Its text, in `tools/esp32/qemu/models.json`, says what follows if the choice is wrong. Read those texts before you trust a pin trace on that point.

**The interventions.** The record lists six `environment` interventions: the synthetic eFuse, the RNG seed, the instruction-count options, the RTC base, the flash image and the emulator image. It also lists the build record as an environment intervention, `build-record`. None of them changes the firmware. Nothing in the list is `guest-state`, so the record is not steered.

**The scenarios.** Each scenario has an `id`, a `passed` flag, its checks, its run count and its digests. Scenario `A2` says that GPIO25 gave one 250 ms pulse from its signal, with the closing edge timed by the peripheral. The scenario has fourteen checks in all: eight that apply to every scenario, and its six pulse checks. In this example every one reads `pass`, and the scenario ran three times with the same shape. A reader can conclude that, in this model, GPIO25 pulsed for 250 ms, within one RMT tick, in every run.

**The pin trace.** The scenario's `pin_trace_sha256` names the trace of the first run. The trace holds events for each pin. A reader who wants to see the pulse can read the events for GPIO25: a high event and a low event, with their times in virtual nanoseconds, the closing one timed by the peripheral. A pin that shows `X` at some point is one the model could not state. A check does not pass on it.

**The gate.** The `gate` block names `firmware-pulses` and says whether it passed. Read its `blockers` list before you read its result. An empty list means no blocker. The gate also needs the other four scenarios of the pulse set, so a single scenario does not show that the gate passed. A passed gate does not close the design items in the physical list above. A reader can conclude that the firmware, in the emulator, produced the pulses the gate's claim describes, and must still measure the board to know that it does the same on the board.

**What the reader may not conclude.** That the board's pins are driven as the record shows, that the supply or the contacts are fine, that the timing holds at the board's temperature, or that a different build behaves the same.
