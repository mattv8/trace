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
| `emulated-peripheral` | Pulse and fault acceptance run fixture firmware on the patched emulator without a network. The checks observe the output, not which driver produced it. | The gates `firmware-profile-pulses` and `firmware-profile-faults`, or `firmware-pulses` and `firmware-faults` for the built-in fixture of the controller example. | Physical pin timing, drive strength and power-up glitches, and any board other than the subject target. |
| `emulated-system` | The network command, `tracecad esp32 accept-network`. It runs a production image in the emulator, on a simulated network, against a network suite. | The `firmware-network` gate, which the network command produces, and the `lab-stimulus` gate by its list. | A real Home Assistant, GitHub-initiated updates, RF, range and antenna, and the WPA2 handshake and encryption, as the fixed exclusions list them. |

A fault record meets its gate when its required cases satisfy the checks and it has no blocker, with one diagnostic exception described below. A recorded fault gate is not an approval of the behavior or a safety pass. See [what to expect from a real run](esp32-lab.md#what-to-expect-from-a-real-run).

No code in this version writes a record with method `mock`. The Lab can still show one: its copy reads "RMT calls replaced by a timer model at link time. The real driver did not run." It shows every gate on such a record as Blocked, with "A mock result cannot meet a firmware gate."

## Interventions

An intervention is any change made to the system under test, or to its emulator, that a real board would not have. A record lists every intervention, so a reader can see what was done to the system before judging the result. Each intervention has an `id`, a `kind` and a description.

The intervention kinds used by these records:

- `environment`: a condition of the emulator, such as the seed, the instruction-count options, the RTC base, a synthetic eFuse, the flash image or the image that ran. The firmware ran unchanged under it. The pulse acceptance records six of these. Both acceptance commands also record the fixture's build record as an environment intervention with the id `build-record`, and the record's digest is in its description. The fault acceptance adds one environment intervention for each case whose action is not a poke: its id is the case id, then `fault-0-`, then the action's name, as in `reset-fault-0-reset` for the case `reset` of the [example profile](esp32-lab.md#acceptance-profiles). The network command records its own environment interventions, listed in [the network record](#the-network-record).
- `guest-state`: a write made into the running image from outside, such as a memory or register write. The firmware then runs in a state the real image would not reach by itself. The gate requires the intervention's `image_sha256` to match the subject's firmware, a positive `count`, and a non-empty `confirmed_by`. A record with a `guest-state` intervention carries the label "unmodified image, steered execution". The pulse acceptance writes none. The fault acceptance writes one for each poke case, such as the case `poke` of the example profile. Each records the image's SHA-256, a `count` of 1 when the poke's pair holds the write, and the write that confirms it in `confirmed_by`. A poke whose pair holds no write has a `count` of 0 and no confirmation, and the gate blocks it. The network command writes none.
- `guest-image`: an image that differs from the release build. The gates allow it, but no code in this version writes a record with this kind. A result that uses it applies to that image only.
- `acceptance-profile`: identifies the captured acceptance profile of the fixture. Its `image_sha256` field carries the profile's canonical digest, not a firmware image digest. It accompanies the `build-record` intervention.

## The subject

A record's subject has a kind and a target. The acceptance commands take both from the build record, `build.json`, that the build tool writes beside the outputs of a build.

**The kind** follows the record's `subject` word. The mapping is `RECORD_SUBJECTS` in `tracecad/esp32/record.py`, and the build tool's README gives each word's meaning:

| Subject word in `build.json` | Kind in the evidence | What the build is |
|---|---|---|
| `fixture` | `fixture` | A test application built for pulse and fault acceptance from the sources that its acceptance profile declares. The built-in fixture of the controller example [has no profile](../examples/garage-controller/firmware/README.md#the-fixture-build). |
| `firmware-image` | `production-image` | The firmware's own environment, unchanged. |
| `profile-image` | `profile-image` | An image of a derived profile: another board or environment built from the repository's flags. It is not the firmware's production image. |
| `test-key-image` | `test-key-image` | A build with a substituted test signing key, whatever its profile. |

**The target** is the build profile's name, as the record states it in `profile`. It is a name, not a board. The build tool ships the profiles `tinypico`, `mini` and `fixture-native-rmt`; a source-owned acceptance profile uses the separate build target `fixture-profile-rmt`. A record of a derived profile names that profile. The page shows the name as given. A name must match `^[a-z0-9][a-z0-9._-]{0,63}$` (`TARGET_PATTERN` in `tracecad/evidence.py`).

**A build directory without a build record** is refused by `tracecad esp32 accept`, `tracecad esp32 accept-faults` and `tracecad esp32 accept-network`. The message is "build record is required", and the command exits with status 2 and writes no record. A record that is present but does not match its outputs, or names another source commit, is refused with its own message in the same way.

`tracecad esp32 accept-network` refuses a test-key build before anything is launched, with the message "a test-key image is not covered in this version: the accepted update is not run". No record this version writes is a `test-key-image` record.

## The gates

A gate is a named claim about a record. The code's allow-lists decide what the gate accepts. A gate passes only when the record has no blocker. The claims come from `GATES` and `profile_gate` in `tracecad/evidence.py`. The code composes the claim of `firmware-profile-pulses` from the profile.

A record of a fixture with an acceptance profile is judged by `firmware-profile-pulses` or `firmware-profile-faults`. `firmware-pulses` and `firmware-faults` accept only the built-in fixture of the controller example, and its page gives the claim and scenarios for [pulses](../examples/garage-controller/firmware/README.md#pulse-acceptance) and [faults](../examples/garage-controller/firmware/README.md#fault-acceptance).

| Gate | Claim | Methods | Scenarios | Subject kinds | Intervention kinds | Repeatability |
|---|---|---|---|---|---|---|
| `firmware-profile-pulses` | The controller programs the modelled RMT and GPIO matrix for the declared pulses. The claim lists each pulse's GPIO, channel and width, then the unused pins, the minimum gap and the markers. | `emulated-peripheral` | `profile-idle`, `profile-pulse-<name>` for each declared pulse and `profile-sequence`, each exactly once | `fixture` | `environment`, `guest-image`, `acceptance-profile` | shape |
| `firmware-profile-faults` | Named faults were injected and the modelled closure durations were recorded | `emulated-peripheral` | every fault case of the profile, each exactly once, with closures | `fixture` | `environment`, `guest-state`, `guest-image`, `acceptance-profile` | shape |
| `firmware-pulses` | [The pulses of the built-in fixture](../examples/garage-controller/firmware/README.md#pulse-acceptance) | `emulated-peripheral` | the built-in fixture's five scenarios, each exactly once | `fixture` | `environment`, `guest-image` | shape |
| `firmware-faults` | Named faults were injected and the modelled closure durations were recorded | `emulated-peripheral` | the built-in fixture's 17 cases, each exactly once, with closures | `fixture` | `environment`, `guest-state`, `guest-image` | shape |
| `firmware-network` | The firmware image passed every scenario of the named network suite in emulation | `emulated-system` | every scenario that the record's `network_suite` names, each exactly once | `production-image`, `profile-image` | `environment`, `guest-state` | outcome |
| `lab-stimulus` | This pin trace may drive Lab co-simulation | `calculation`, `emulated-peripheral`, `emulated-system` | none; it reads a stimulus, not scenarios | any | `environment`, `guest-state`, `guest-image` | none |
| `export-stimulus` | This stimulus may feed PCB export qualification | `calculation` | none | none | none | none |

Every result of either fault gate carries the label "reports closure durations and answers no safety question" (`_result` in `tracecad/evidence.py`). A fault record is a statement about what the model recorded in each case. It is not a safety pass or a statement that the event is safe.

For either fault gate, a case whose action is `reset=mwdt0-cpu` is listed in
`diagnostic_cases`, determined from the profile's action rather than its ID. It
remains required exactly once, but is diagnostic only and is never counted as
a passed case, even if its checks pass. A failed `modelled` check and the
scenario's failed status alone do not block the gate for that case; an unknown
`modelled` check and every other failed or unknown check still block it. The
normal record, intervention, run, digest, repeatability and closure integrity
checks still apply. At least one defined, non-diagnostic case is required. A
profile need not declare a PRO CPU reset case; the built-in fixture does.
In the CLI summary, exclude rows with `disposition: "diagnostic"` when
counting passes and failures. These rows always have `passed: false`.

### Acceptance-profile gates

The pins, cases and sources that a gate requires come from the acceptance profile.
`firmware-profile-pulses` derives its claim, scenario IDs
and required checks from the validated profile. `firmware-profile-faults`
requires the profile's named fault cases. Both require a fixture subject,
`emulated-peripheral` method and shape repeatability. The profile fault gate also
accepts the guest-state interventions used for pokes. A record with a profile
cannot satisfy `firmware-pulses` or `firmware-faults`.
The Lab displays fault records as Recorded or Incomplete, not as a safety result.

The record embeds the acceptance profile, its canonical SHA-256 and a `pulses` or
`faults` acceptance kind; its separate `acceptance-profile` intervention binds the
same digest. Evaluation rejects missing, inconsistent or mixed profile identity.
Compare the digest with the intended contract: a self-consistent record alone
cannot establish that the contract was the one intended. The build record and the
captured profile bind source and output identities, but neither the record nor its
digest authenticates a wholesale replacement.

Offline evaluation checks the recorded scenario checks and consistency against the
embedded contract. It does not rerun the firmware or reconstruct discarded UART
logs. A record with a profile cannot drive a circuit replay. See
[acceptance profiles](esp32-lab.md#acceptance-profiles) for the schema and workflow.

### What `firmware-network` reads

The network gate has no scenario list of its own. It reads the record's `network_suite` block, which names the suite and lists its scenarios. The gate requires each scenario of that block exactly once. It requires the scenarios in the block's order, and each scenario's checks to be the seven common checks followed by the suite's own checks.

So the gate tests a record against the suite the record names. It does not know which suite you meant to run. Compare `network_suite.id` and `network_suite.sha256` with the suite you mean to test. The Lab's label shows the id and the first 12 digits of the digest.

A passing `firmware-network` gate says that every check of that suite passed in every run. It does not say that the suite checks what its author intended. See [what a network record cannot show](#what-a-network-record-cannot-show).

### What only a measurement can close

A design's rules name the items that an emulated record cannot close: each evidence rule whose only category is `measurement`. The controller example names `startup`, `stuck-contact`, `contacts`, `supply` and `slow-power-down`. A record never closes these, and the Lab lists the project's measurement-only items as items no record can close.

The fixed list of things no firmware record is evidence for has eleven entries. Its first five are the names `startup`, `stuck-contact`, `contacts`, `supply` and `slow-power-down`, whatever the design states. The other six are:

- physical pin timing, drive strength and power-up glitches;
- RF, range and antenna;
- the WPA2 handshake and encryption;
- a real Home Assistant;
- GitHub-initiated updates;
- any board other than the subject target.

Every record carries this list in `not_evidence_for`, with any limitations the record adds. The pulse record adds none. A network record adds its own limitations, as described in [the network record](#the-network-record).

### Why a gate refuses a record

A gate refuses a record for any of the reasons below. Each reason appears in the record's `blockers` list as the text shown. Placeholders are in angle brackets.

**Every gate**

| The record | What `blockers` says |
|---|---|
| has a method the gate does not list | `Method <method> is not allowed.` |
| has a subject kind the gate does not list | `Subject kind <kind> is not allowed.` |
| has a subject or emulator digest that is not 64 lower-case hexadecimal characters | `Subject <name> must be a valid SHA-256.` or `Emulator <name> must be a valid SHA-256.` |
| lacks a required scenario, or repeats one | `Scenario <id> must appear exactly once.` |
| has a scenario that did not pass, except a diagnostic fault case | `Scenario <id> did not pass.` |
| has a scenario without checks | `Scenario <id> has no checks.` |
| has a scenario check that is not `pass`, except a diagnostic fault case's failed `modelled` check | `Scenario <id> check <name> is fail.` or `... is unknown.` |
| has a scenario with fewer than three runs | `Scenario <id> requires at least three runs.` |
| has a scenario whose reproducibility is not the gate's kind | `Scenario <id> requires shape reproducibility.` or `Scenario <id> requires outcome reproducibility.` |
| is a shape gate whose scenario lacks a pin-trace digest, a shape digest or a CPU-time spread | `Scenario <id> requires pin_trace_sha256.`, `requires shape_sha256.` or `requires cpu_time_spread_ns.` |
| is for a shape gate and has a scenario the gate does not list | `Record holds a scenario that is not one of this gate's.` |
| is for a shape gate and its scenarios ran different numbers of times | `Scenarios do not share one run count.` |
| has an intervention of a kind the gate does not list | `Intervention <id> kind <kind> is not allowed.` |
| has a `guest-state` intervention whose `image_sha256` is not a valid digest | `Intervention <id> image_sha256 must be a valid SHA-256.` |
| has a `guest-state` intervention whose `image_sha256` is not the subject's firmware digest | `Intervention <id> image_sha256 does not match subject firmware_sha256.` |
| has a `guest-state` intervention whose `count` is not positive | `Intervention <id> count must be positive.` |
| has a `guest-state` intervention without a `confirmed_by` | `Intervention <id> confirmed_by must be non-empty.` |
| does not validate as a record | `Evidence error: <the validation error>` |

**The pulse gates**

| The record | What `blockers` says |
|---|---|
| is for `firmware-profile-pulses` and has a scenario whose checks are not the [checks of that scenario](esp32-lab.md#the-pulse-checks), in the code's order | `Scenario <id> checks are not the profile pulse policy checks.` |
| is for `firmware-pulses` and has a scenario whose checks are not the built-in fixture's | `Scenario <id> checks are not the pulse policy checks.` |

**The profile gates, `firmware-profile-pulses` and `firmware-profile-faults`**

| The record | What `blockers` says |
|---|---|
| has no profile, or its digest, acceptance kind or target does not fit the profile and the gate | `Acceptance profile binding is missing or inconsistent.` |
| has a subject whose sources are not the profile's | `Acceptance profile sources do not match subject controller sources.` |
| lacks the `acceptance-profile` intervention with the profile's digest | `Acceptance profile intervention is missing or inconsistent.` |
| lacks a `build-record` intervention that names the profile's digest | `Profile evidence requires a matching build-record profile digest.` |

Every other gate that reads a record refuses one with a profile: `Profile evidence cannot satisfy a legacy gate.`

**The fault gates, `firmware-profile-faults` and `firmware-faults`**

| The record | What `blockers` says |
|---|---|
| declares diagnostic cases but no defined, non-diagnostic case | `Fault gate requires at least one defined case.` |
| has a scenario whose checks are not the fourteen fault checks, in this order: `runs`, `complete`, `modelled`, `pins`, `trace-digest`, `shape`, `fault`, `fired`, `trigger`, `trigger-pad-high`, `action-observed`, `closures-agree`, `closure-rows`, `sequence` | `Scenario <id> checks are not the fault policy checks.` |
| has a scenario with more than 256 closure rows | `Scenario <id> exceeds the closure row limit.` |
| has a closure whose window is longer than the fault run's 20 seconds | `Scenario <id> closure window exceeds the fault run bound.` |
| has a scenario with no closures | `Scenario <id> requires closures.` |
| has a scenario with fewer than three or more than five runs | `Scenario <id> requires three to five fault runs.` |
| has a closure on a pin that is not a watched pad | `Scenario <id> closure pin is not a relay pin.` |
| has a scenario whose first closure is not the case's own closure on the trigger pad | `Scenario <id> first closure is not the trigger closure.` |
| has a later closure with the name of another case | `Scenario <id> closure name does not match the fault.` |
| has a closure window that is not positive | `Scenario <id> closure window must be positive.` |
| has an ended closure that is as long as its window or longer | `Scenario <id> closure ends at or beyond the fault run bound.` |
| has closures that overlap on one pin | `Scenario <id> has overlapping closures on one pin.` |
| is for `firmware-profile-faults` and does not have exactly one fault intervention for a scenario, with the id `<id>-fault-0-<action>` and the kind `guest-state` for a poke and `environment` for the others | `Scenario <id> requires its fault intervention.` |
| is for `firmware-faults` and does not have that one intervention | `Scenario <id> requires exactly one <id>-fault-0-<action> intervention of kind <kind>.` |
| is for `firmware-profile-faults` and has a fault intervention with another schedule than the profile's | `Scenario <id> fault schedule does not match the profile.` |
| is for `firmware-profile-faults` and has a poke whose `count` is not 1, or whose confirming write is not one that the poke makes | `Scenario <id> fault confirmation is invalid.` |
| is for `firmware-faults` and has such a poke | `Scenario <id> fault intervention count must be one.` or `Scenario <id> fault intervention confirmation is invalid.` |
| has an image digest, a count or a confirmation on a fault that is not a poke | `Scenario <id> fault intervention has unexpected fields.` |

**The network gate, `firmware-network`**

| The record | What `blockers` says |
|---|---|
| has no network suite | `Record has no network suite.` |
| lacks a scenario of its network suite, or repeats one | `Scenario <id> must appear exactly once.` |
| has a scenario that its network suite does not name | `Scenario <id> is not in the network suite.` |
| lists its scenarios in an order other than the suite's | `Scenarios are not in network suite order.` |
| has a scenario whose checks are not the seven common checks followed by the suite's checks for it | `Scenario <id> checks are not the network suite checks.` |
| repeats a launch identity across its scenarios | `Record repeats a launch identity.` |

The scenario rules of the table above apply to a network record too. The reproducibility rule is `Scenario <id> requires outcome reproducibility.`

## Repeatability

The code defines two kinds. Each claims a different thing.

- `shape`: the scenario ran at least three times, and the pin-trace shape was the same in every run. The record stores the shape digest and the pin-trace digest, and the largest difference in virtual time between runs, as `cpu_time_spread_ns`. The spread is taken for each position in the event lists, which must have the same length in every run. The claim is that the pulses repeat in shape. CPU-timed edges can differ between runs, and three runs do not cover every timing.
- `outcome`: the scenario ran at least three times, and every check passed in every run. The network scenarios use this kind. No shape digest is stored. Each run gives a verdict on each check, and the scenario's verdict combines them: any run that fails a check makes it `fail`; otherwise any run that gives it `unknown` makes it `unknown`; the check passes only when every run passes it.

The fault scenarios use `shape` and also two checks that compare the runs beyond the shape:

- `sequence`: every run's fault sequence must equal the first run's, in order. The sequence holds the `F` begin and end records, each reset record with its mask and causes, and each change of a watched output pad, in the tap's own order. Those pads are the declared pulse GPIOs of the profile. It holds no times, so it shows where a reset lies among the output changes, which the shape does not show.
- `closures-agree`: every run must give a closure list, and every list must match the first run's in length and, at each position, in fault name, pin, and whether the closure ended. Closure times are not compared. A CPU-timed closure is not reproducible to the nanosecond, so the times are not part of this check. The stored closure times are the first run's.

## The network record

A network record has the method `emulated-system`, and it names a network suite. The network command writes it. The record holds only the scenarios the command launched.

- `subject.toolchain`: the toolchain the build record states, as name and version pairs. It is empty when the record states none.
- `network_suite`: the suite's `id`, `title`, `sha256` and `driver_sha256`, and its `scenarios`, each with its `id`, `title` and `checks`. The `sha256` is the SHA-256 of the suite's files: their relative paths and contents, sorted, with each part preceded by its length. The `driver_sha256` is the same over the files under `driver/`, taken from the start line of the first accepted run. When no run was accepted it is 64 zeros, and such a record is not stored.
- each scenario's `checks`: the seven common checks, `runs`, `complete`, `tap`, `controls`, `resets`, `driver-identity` and `ap-handshake`, followed by the suite's own checks.
- each scenario's `observations_sha256`: one digest per run, in run order. It is the SHA-256 of the run's canonical observation file. A run whose observation file was missing or rejected has the digest of empty content, `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`, and no file is stored for it.
- each scenario's `launch_ids`: one per run, in run order. Each is an identity the runner issued at the start of that run: 32 lower-case hexadecimal digits, the form of a version-4 UUID without hyphens.
- `interventions`, all of kind `environment`:
  - the six interventions that every emulator launch records: `synthetic-efuse`, `rng-seed`, `icount`, `rtc-base`, `flash-image` and `emulator-image`. The `flash-image` description names the production flash image, assembled from the build's files.
  - `simulator-image`: the simulator's image ID.
  - `broker-digest`: the broker image's digest, from the Compose file.
  - `access-point`: the emulated access point's SSID and channel.
  - `passphrase-file`: the access point's passphrase is read from a file.
  - `compose-file`: the SHA-256 of the Compose file the command read.
  - `build-record`: the build record, with the flags it states.
  - `network-suite`: the suite's id and digest.
  - `driver`: the driver's digest, when one run was accepted.
  - for each scenario: `override-<id>` (the SHA-256 of its override text), `bound-<id>` (its `trace-end-ns`), `ntp-silent-<id>` when its time server is silent, and `control-<id>-<run>` for each run that performed control actions. Its description lists the actions in order, each with its exit code, such as `stop-broker (exit 0), start-broker (exit 0)`.
- `not_evidence_for`: the fixed list, then the common limitation, the driver limitation and each launched scenario's own limitation from the suite, in that order. The common limitation reads: "The message broker, time server and update client are simulated, and these results do not establish behavior on physical hardware." The driver limitation reads: "The evaluation relies on the simulator's driver, whose image and digests are recorded, having written the observation file."

### What a network record cannot show

A network record shows what the suite declared and what the runs produced. It does not show the following.

- **The suite's coverage.** The record shows the checks the suite declared and how they came out. It does not show that those checks test what the device must do. The suite's author decides what is tested.
- **The driver.** The evaluation relies on the simulator's driver having written the observation file. The record names the driver by its digest and the simulator by its image. It does not prove that the driver behaved as its source says.
- **Times.** The times in observation rows are the host's clock, counted from the start of the observer. They are not the emulated device's clock. The pin tap's times are the emulator's virtual time.
- **The network.** The broker, the time server and the access point are simulated. The credentials and keys are synthetic. A passing result says nothing about the release key or about a real network.

## Storage

Records, pin traces and network observation files are stored as JSON or JSON Lines files in the project's store directory:

- the record, at `projects/<project>/firmware-evidence/<sha256>.json`;
- a pin trace, at `projects/<project>/pin-traces/<sha256>.json`;
- a network observation file, at `projects/<project>/firmware-observations/<sha256>.jsonl`.

The store directory is `$TRACE_HOME`, or `.trace` in the current directory. A file's name is the SHA-256 digest of its canonical content: the JSON with sorted keys and no spaces. A record's name and its digest are the same value, so a record can be checked by computing its digest. An observation file's name is the digest of its canonical bytes, which are its rows in sorted-key form. The project name must be lower-case letters and digits, with single hyphens between them.

The writer does not overwrite a file. If a file with the same name already exists and differs, the write fails. A pin trace is written before the record that refers to it.

The Lab reads the store and checks each file's name against its content. It does not show a record whose name and content disagree. It lists that file as unreadable, with the reason "name does not match content". For a pin trace, the same check refuses the file, and the Lab shows that it could not load the trace. A file that cannot be read for another reason is also listed, with its reason. The reader never changes a file.

### What a record cannot show

A record shows what it states and what its content allows. It does not show who wrote it, and the page does not check that.

- **Who wrote a record.** A record's name is the SHA-256 digest of its canonical content. A name that matches its content shows that the content is the content the name was computed from. It does not show who wrote the content. Nothing is signed. The build record's own statement says the same: the record is not signed, so it shows consistency only, not where the build came from (`tracecad/esp32/record.py`).
- **A record placed by hand.** A well-formed record that is put in the store by hand, under its own digest, is read and shown like a record a command wrote. Its gates are evaluated on its content, and the page shows the result.
- **What a gate checks.** A gate evaluates the record's content. It cannot check that the runs the record describes happened. Fault evaluation also refuses contradictory content, such as a closure outside the permitted pins or a closure duration outside its window. The permitted pins are the declared pulse GPIOs of the profile.
- **The build claim.** The Source line on the page shows the commit from the record's subject, and the claim about that commit comes from the build record. The acceptance command reads the build record and checks each output's bytes against the SHA-256 the record states, before it uses the record (`read_build_record`, `tracecad/esp32/record.py`). The page says "per the image's build record" when the claim is verified and "build record does not confirm this commit" when it is not.
- **The store.** The store's root is created with mode 0700, for the owner only, when it does not exist; an existing root keeps its mode (`tracecad/store.py`). The evidence readers refuse a symbolic link at the evidence directory and at a record or pin-trace file (`tracecad/lab_evidence.py`). Otherwise they resolve the project as the rest of the application does. Reading a project's own files, its design, its head and its revision sources, has no size limit.
- **The reader's bounds.** The Lab reads at most 64 record files and 8 other files. A record file over 1 MiB, a pin trace over 8 MiB, a trace longer than 900 seconds, a trace with more than 10,000 events, or more than 1,024 resets is refused. The view shows at most 2 MiB of one record and 16 MiB of records in all. A file over a bound is listed as unreadable or refused, and is not shown in part.

## Worked example

This example is labelled as an example. It shows how to read one pulse record, made with the checked-in [example profile](esp32-lab.md#acceptance-profiles). The values are illustrative, not from a real run.

**The method and the subject.** The record's `method` is `emulated-peripheral`, and its subject is kind `fixture` with the target `fixture-profile-rmt`, the name of the build profile of every fixture with an acceptance profile. Read this as: a fixture firmware, run in the emulator. For a fixture, the subject's `source_commit_verified` is `true` only when the build record states both `source_commit_verified` and `fixture_commit_verified` as `true`. For a fixture with a profile both speak of the one commit that holds the profile and the sources. In the example both are `true`, so the page's Source line reads "per the image's build record". With the flags `false`, the subject's value is `false` and the line reads "build record does not confirm this commit".

**The profile.** The record embeds the acceptance profile and its digest. The page shows the first 12 digits of the digest. Compare the digest with the one of the profile you meant to test.

**The emulator.** The `emulator` block names the base commit, the hashes of the patch series and of the emulator binary, the options and the seed value. A reader can compare the binary hash with a hash computed the same way from the image:

```sh
docker run --rm --pull never --network none --entrypoint sh trace-emulator:local -c 'sha256sum "$(command -v qemu-system-xtensa)"'
```

The seed value is the emulator's `-seed` option.

**The models.** The `models` list names each model of the emulator, with its version and each rule's basis. A rule with the basis `assumed` is a choice the project made. Its text, in `tools/esp32/qemu/models.json`, says what follows if the choice is wrong. Read those texts before you trust a pin trace on that point.

**The interventions.** The record lists six `environment` interventions: the synthetic eFuse, the RNG seed, the instruction-count options, the RTC base, the flash image and the emulator image. It also lists the build record as an environment intervention, `build-record`, and the profile as `acceptance-profile`. None of them changes the firmware. Nothing in the list is `guest-state`, so the record is not steered.

**The scenarios.** Each scenario has an `id`, a `passed` flag, its checks, its run count and its digests. Scenario `profile-pulse-fan` says that GPIO18 gave one 100 ms pulse from its signal, with the closing edge timed by the peripheral. The scenario has fourteen checks in all: eight that apply to every scenario, and its six pulse checks. In this example every one reads `pass`, and the scenario ran three times with the same shape. A reader can conclude that, in this model, GPIO18 pulsed for 100 ms, within one RMT tick, in every run.

**The pin trace.** The scenario's `pin_trace_sha256` names the trace of the first run. The trace holds events for each pin. A reader who wants to see the pulse can read the events for GPIO18: a high event and a low event, with their times in virtual nanoseconds, the closing one timed by the peripheral. A pin that shows `X` at some point is one the model could not state. A check does not pass on it.

**The gate.** The command's output has a `gate` block, which names `firmware-profile-pulses` and says whether it passed. Read its `blockers` list before you read its result. An empty list means no blocker. The gate also needs the other three scenarios, `profile-idle`, `profile-pulse-pump` and `profile-sequence`, so a single scenario does not show that the gate passed. A passed gate does not close the design items in the physical list above. A reader can conclude that the firmware, in the emulator, produced the pulses the gate's claim describes, and must still measure the board to know that it does the same on the board.

**What the reader may not conclude.** That the board's pins are driven as the record shows, that the supply or the contacts are fine, that the timing holds at the board's temperature, or that a different build behaves the same.
