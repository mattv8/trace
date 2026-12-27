# Network simulator

This directory holds the offline Compose project for networked runs. The project starts an MQTT
broker, a time server, an emulated Wi-Fi access point and a driver container around the firmware's
emulator. A network suite supplies the driver's scripts and the judge. The command that uses this
bench is `tracecad esp32 accept-network`, described in
[the ESP32 lab guide](../../../docs/esp32-lab.md#networked-runs). The garage example is a complete suite:
[examples/garage-controller/network](../../../examples/garage-controller/network/README.md).

A suite is code. Its `driver/` files and `acl.conf` run inside the bench's containers, and its
`judge.py` runs on the host when the command loads the suite. Use only trusted suites, as you use
trusted firmware and images.

The bench's keys, certificates and passwords are synthetic. They are made when `init` starts. A result
from the bench is emulation. It says nothing about the release keys or about physical hardware.

## Services

| Service | Profile | Image | What it does |
|---|---|---|---|
| `init` | none | `trace-netsim:local` | Writes the synthetic secrets and the broker's access files, then creates the ready marker. |
| `broker` | none | `emqx:5.8.8`, pinned by digest | Serves MQTT over TLS only. Its name on the network is `broker.netsim.test`. |
| `ntp` | none | `trace-netsim:local` | Serves SNTP on UDP 123. It answers only when `NETSIM_NTP_SILENT` is `0`. |
| `device-standin` | `selftest` | `trace-netsim:local` | Runs the suite's `standin` command, a stand-in for the device. |
| `emulator` | `firmware` | the image given to the command | Runs the firmware in the emulator. The runner gives it its command. |
| `driver` | `firmware` | `trace-netsim:local` | Runs `python -m netsim network`, which runs the suite's scripts. |
| `selftest` | `selftest` | `trace-netsim:local` | Runs the suite's `selftest` command. |

All services share the Compose network `netsim`. It is marked `internal`, so no container has a route
outside it. The emulator and the stand-in answer to the device's host name, from `NETSIM_DEVICE_HOST`.

## The suite mount

The suite is mounted at `/suite`, read-only, in `init`, `driver`, `device-standin` and `selftest`. The
broker and the emulator do not mount it. The mount's source is `NETSIM_SUITE_DIR`. The bind mount sets
`create_host_path: false`, so a missing directory fails the start and is not created.

For a networked run, the runner first copies the suite into the launch's private directory. It makes the
copy read-only, and it mounts that copy. The launch writes the suite's digest into `scenario.json`. The
driver checks the mounted files against that digest before it runs. The driver package is imported from
`/suite` without writing bytecode.

The runner and the simulator read at most 64 regular files and 1 MiB in total. Links and other special
files are refused. Directories named `__pycache__` are ignored.

For the self-test, set `NETSIM_SUITE_DIR` to an absolute path. Do not rely on a relative path.

## Runner interface

The command builds nothing. Build the images before a run, and again after a change to the simulator's
sources or to the emulator image.

Build the emulator image from the repository root:

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
```

Get its image ID, then build the simulator images. The `firmware` profile needs `TRACE_ESP32_IMAGE` set,
even for a build. The build does not use that image.

```sh
docker image inspect --format '{{.Id}}' trace-emulator:local
TRACE_ESP32_IMAGE=<emulator image ID> docker compose -f tools/esp32/netsim/compose.yml --profile firmware build init driver
```

This builds `trace-netsim:local`. The command checks for that tag before it starts a launch.

### Start

The runner copies the Compose file's bytes into the launch's private directory. It writes an override file
beside the copy. It then starts the project with the copy as the first `-f`, the override as the second,
and the directory of the supplied Compose file as the project directory:

```sh
docker compose -p trace-net-<8 hex digits> --project-directory <directory of the file> \
  -f <launch>/compose.yml -f <launch>/override.yml --profile firmware up -d --no-build --pull never
```

The project name is the prefix `trace-net-` and 8 random hexadecimal digits. The launch's directory has the same name,
so two launches cannot share one. Before `up`, the launcher asks the container engine for containers and volumes
labelled `com.docker.compose.project=<project>`. Any that exist, or a listing without an answer, refuse the launch:
nothing is started, and no teardown runs for that name. Every Compose call of the launch uses the same files and
project directory. The containers are named `<project>-<service>-1`, so a driver is `trace-net-<8 hex>-driver-1`.

The runner passes these environment variables to Compose. It passes no other variable from the host,
apart from `PATH`, `HOME`, `DOCKER_HOST` and `DOCKER_CONTEXT` when they are set.

| Variable | Set to |
|---|---|
| `TRACE_ESP32_IMAGE` | the emulator's image ID |
| `TRACE_ESP32_WORK` | the launch's work directory, mounted at `/work` in `emulator` and `driver` |
| `TRACE_ESP32_EMU` | the launch's emulator directory, mounted at `/emu` in `emulator` only |
| `NETSIM_WIFI_SSID` | `trace-netsim` |
| `NETSIM_NTP_SILENT` | `1` when the scenario sets `ntp_silent`, otherwise `0` |
| `NETSIM_SUITE_DIR` | the launch's copy of the suite |
| `NETSIM_DEVICE_HOST` | the suite's `device_host` |

The override sets the `command` of `emulator` to the emulator's binary and its arguments. The arguments
set the machine to `esp32` with the scenario's bound (`trace-end-ns`), two CPUs, no display, no monitor,
a translated-code buffer of 128 MiB (`-accel tcg,tb-size=128`), the instruction-count options
`shift=3,align=off,sleep=on`, seed 1, and the RTC base
`2026-01-01T00:00:00` with `clock=vm`. The flash image and the eFuse image are drives under `/emu`. The
serial port is a Unix socket at `/work/uart.sock`. The tap goes to `/emu/tap.txt`. The access point is
`esp32_wifi` on channel 1, with its SSID and a passphrase file at `/run/netsim/wifi.pass`.

The launch's directories have these modes:

| Path | Mode | Used by |
|---|---|---|
| the launch's private directory, which holds the Compose copy, the override and the two directories | 0700 | the runner |
| `emu` | 0777 | `emulator` writes `tap.txt` and `emulator.stderr` |
| `work` | 0777 | `emulator` and `driver` create `uart.sock` and `observations.jsonl` |
| `work/control` | 0777 | `driver` writes requests; the runner writes replies |
| `emu/flash.bin`, `emu/efuse.bin` | 0666 | `emulator` |
| `work/scenario.json` | 0644 | `driver` |
| the override file | 0600 | the runner |

`emulator` and `driver` run as uid 10001 and gid 1000, with all capabilities dropped and no new
privileges. The runner's files are created with the runner's account.

### Checking containers

The runner asks Compose for the container of `emulator` and of `driver`, under the launch's project and
profile. Each answer must be exactly one identifier of 12 or 64 lower-case hexadecimal characters.
Otherwise the launch is `unresolved`, and nothing is read from it.

Before the first control request, the runner inspects both containers. It checks the emulator's image ID
and its command, and the driver's image ID. It checks them again before teardown. If an inspection fails,
or a value differs from what was launched, the launch is `identity-mismatch`, and nothing is read from it.

### Supervision and the wall limit

The runner serves control requests and watches both containers until both have exited. The launch has a
wall-clock limit: the scenario's virtual length divided by 0.6, rounded up, plus 120 seconds, and at most
1800 seconds. Each call the runner makes gets no more time than is left before that limit. A call that
runs past the limit ends the launch as `timed-out`.

### Control requests

The driver cannot reach the container engine. To stop or start the broker, it writes a file
`control/<n>.request` with the content `{"action": "stop-broker"}` or `{"action": "start-broker"}`. It writes
the file under a temporary name and renames it into place. It then waits for `control/<n>.done`.

The runner performs one pending request at a time, in order. The two actions are the only ones it knows:
`stop-broker` runs `docker compose … stop broker`, and `start-broker` runs `docker compose … start broker`.
Any other name is refused by the driver before it writes the request. The runner allows at most 8 control
actions in one launch. It writes the reply as `{"exit": <code>}` under the number `<n>.done`, and it never
replaces an existing reply.

The run ends when a request is out of order, when it is not one the scenario lists in `controls`, when its
action exits non-zero, or when its reply slot is not empty. The driver checks the run deadline before it
writes each request.

Everything under `/work` is written by containers. The runner treats it as untrusted input. It opens the
control directory without following links.

### Emulator output the runner reads

The runner reads the emulator's standard error from `/emu/emulator.stderr`. The launch is complete only
when that file has this line, with the scenario's bound:

```text
trace-end-ns reached <end_ns>
```

The access point's handshake report is read from the same file. A line `wpa2-handshake-report 1` announces
the report. Each completed handshake then has a line `wpa2-handshake-complete <virtual time in ns>`. A
handshake line that is not in this form makes the launch `malformed-handshake`. If the image writes no
announcement, the scenario's `ap-handshake` check is `unknown`.

### Teardown

After the launch, the runner kills the project when it has to, and runs `docker compose … --profile firmware
down -v`. If that fails, it kills the project and tries the removal once more. If teardown cannot be confirmed, the runner discards the
launch's observations and tap. The command prints the project name and the commands for the leftovers. The
[ESP32 lab guide](../../../docs/esp32-lab.md#teardown-not-confirmed) lists those commands.

If the teardown succeeds but the launch's directory cannot be removed, the runner keeps the launch's status
as `exited`. It prints the directory and what remains in it.

## Launch statuses

The runner gives each launch one status. It checks them in this order:

| Status | Meaning |
|---|---|
| `unresolved` | A service did not have exactly one container, so nothing was supervised or read. |
| `identity-mismatch` | An image or the emulator's command could not be inspected, or did not match. |
| `efuse-changed` | The eFuse image differs after the run from before it, or cannot be read after it. |
| `timed-out` | The launch reached its wall-clock limit. |
| `exited` | Either container stopped without completing the run, or the teardown or directory removal failed. |
| `malformed-handshake` | The run completed, but a handshake line is malformed. |
| `ended` | Both containers exited with status 0, the emulator printed its bound line, its tap was read in full, and the teardown was confirmed. |

A launch that is `unresolved`, `identity-mismatch` or `efuse-changed`, or whose teardown was not confirmed,
contributes nothing to the record. Its observation file and tap are not read.

## Observation file

The driver writes `/work/observations.jsonl`. It has one JSON object per line. Each line ends with a line
feed, and it has no carriage return. The file has at most 20000 lines and at most 8 MiB. A line has at most
4096 bytes.

Every row has `t_ns`, the time in nanoseconds since the observer started, and `kind`. Times never decrease.
The largest allowed time is 7200 seconds. The observer's times are the host's clock. They are not the
emulated device's clock.

The rows, in order:

- `start`: the first row, and only one. It has `schema` (`trace.network-observations/1`), `scenario`,
  `suite_sha256` and `driver_sha256`.
- `step`: a named point in the script, with `name`. A name has at most 40 characters: lower-case letters,
  digits and hyphens.
- `control`: `action`, `phase` (`requested` or `done`) and `n`.
- `uart`: a line received from the emulator's serial port. It has `class`, `virtual_ms` (or `null`), `fields`
  and `len`. A ROM reset banner or boot line has the class `boot`, and its `fields.marker` is `reset-banner` or
  `boot-banner`. The suite's `classify_uart` labels every other line.
- `uart-sent`: a line the driver sent, with its `class` and `len`. It is written only after the send
  succeeds.
- `mqtt`: a message received on the observer's connection. It has `topic`, `retained`, `qos`, `payload_len`
  and `payload`. The topic and the payload are what `view_message` returns.
- `mqtt-sent`: a publish made by the driver. It has the same keys, and `reason_code` is always `null`.
- `mqtt-session`: `event` (`connected`, `subscribed` or `disconnected`) and `reason_code`.
- the suite's own kinds, written with `ctx.observer.record`. Their kinds and keys are checked against the
  same rules.
- `end`: the last row, with `status` set to `complete`. The driver writes it only after the script returns.

Values are `null`, booleans, integers that fit in 64 bits, printable ASCII strings of at most 128
characters, and lists or objects of those, nested at most three levels. Keys are lower-case names.

The observer refuses a row that would contain one of the run's four credential values. It refuses a row
with a time that goes backwards, and a row after `end`. In each case the run stops.

The runner accepts the file only when it passes the same checks again. It does not accept a file with a
row after `end`, with a missing `start`, or with a second `start`.

## Driver contract

The suite's `driver/script.py` is loaded by the driver container. It must provide these names:

- `SCENARIOS`: a dictionary from each scenario id in `suite.json` to a function that takes the context. If the
  driver has no function for the scenario it is asked to run, the driver exits with status 2.
- `SUBSCRIPTIONS`: a tuple of MQTT topic filters the observer subscribes to when it connects.
- `classify_uart(raw)`: takes one line as bytes, and returns `(class, fields)`. The fields may include
  `virtual_ms`, an integer. It is then the row's `virtual_ms`, and it is removed from `fields`. A classifier
  that raises, or returns a value that is not a pair, makes the line `other`.
- `view_message(message)`: takes a received message. It returns `(label, value)`. The label becomes the
  `topic` of the row, and the value becomes its `payload`. The label must be printable ASCII of at most 128
  characters. Return `("other", None)` for any message the suite does not count.

The context `ctx` has these parts:

- `ctx.deadline`, `ctx.clock()` and `ctx.sleep(seconds)`: the run's stop time on the monotonic clock, and
  the clock and sleep the scripts use.
- `ctx.scenario`: the scenario's `id`, `end_ns`, `suite_sha256`, `firmware_version` and `manifest_target`.
  The last two are `None` unless the scenario lists them in `needs`.
- `ctx.device_host`: the suite's `device_host`.
- `ctx.secrets`: the run's credentials and file paths.
- `ctx.observer`: the observer. `ctx.observer.record(kind, at=time, **fields)` writes a row of the suite's own
  kind.
- `ctx.lines`, `ctx.seen` and `ctx.events`: the UART lines, the received messages and the session events
  received so far.
- `ctx.pump()`: writes the UART lines and messages received so far, and returns the time of that cut.
- `ctx.wait_until(predicate, timeout_s, what)`: calls `predicate(limit)` until it returns true. It raises
  `StepTimeout` at the timeout or at the run's deadline, whichever comes first.
- `ctx.sleep_until(moment, check=None)`: waits until a monotonic time, and calls `check` while it waits.
- `ctx.step(name)`: writes a `step` row.
- `ctx.follow(topic)`: subscribes the observer to one more topic. The topic joins the subscriptions of every
  later connection, not this one.
- `ctx.send(data, cls)`: sends a UART line, and returns the index in `ctx.lines` before the send.
- `ctx.expect(mark, classes, timeout_s, what)`: waits for a UART line of one of the classes that arrived
  after index `mark`, and returns it.
- `ctx.ask(data, sent_cls=..., answer_cls=..., window_s=..., what=...)`: sends a line, and returns the answer
  that arrives within `window_s` of the send. A later answer is written as a row, and it satisfies nothing.
- `ctx.wait_reset_banner(mark, timeout_s, what)`: waits for a `reset-banner` line after `mark`.
- `ctx.publish(topic, payload, qos=0, retain=False)`: publishes on the observer's connection, and writes an
  `mqtt-sent` row.
- `ctx.request_control(action)` and `ctx.wait_control(n, action)`: ask the runner to stop or start the broker,
  and wait for its reply. The reply is written as a `control` row. A non-zero exit ends the run.
- `ctx.await_end()`: waits until the emulator's serial socket closes, then writes the step `emulator-ended`.

### Time rules

These rules apply to each script:

- The run's stop time is the scenario's virtual length divided by 0.6, plus 60 seconds of wall time. The
  0.6 is the slowest ratio the waits are sized for (`ratio_min`). The margin is `run_margin`.
- Every wait stops at the run's stop time. A wait that is cut short raises `StepTimeout`, and the run
  ends with exit status 1.
- `ctx.ask` sends a request only when its whole answer window fits before the run's stop time, and before
  the `deadline` argument if one is given. If it does not fit, the request is not sent, and the run
  ends with `PollWindowUnavailable`.
- An answer counts only when its line arrives within the window. The send time is taken just before the
  send, so a pause after that time can still delay the bytes past the window.
- The durations a suite uses are its own. The runner sends none. `netsim/timing.py` holds the values the
  runner's waits use, with the reason for each:

| Name | Value | Used for |
|---|---|---|
| `ratio_min` | 0.6 virtual seconds per wall second | the slowest ratio the waits are sized for |
| `poll` | 0.2 s | how often the driver looks at the UART and the messages while it waits |
| `run_margin` | 60 s | slack beyond the run's wall bound |
| `uart_connect_timeout` | 120 s | how long the driver waits for the serial socket at launch |
| `uart_banner_wait` | 10 s | how long the driver waits for the first reset banner |
| `control_wait` | 300 s | how long a script waits for the runner's reply to a control request |

## How a run ends

`python -m netsim network` exits with these codes:

- `0`: the script returned, and the observation file ends with its `end` row.
- `1`: the run failed. A step timed out, or another error stopped it. The file then holds the rows written
  before the failure, and no `end` row. The driver prints one line to standard error:
  `network: step timed out: <step>` or `network: run stopped: <exception class name>`.
- `2`: the scenario or the suite was refused before the run started. The driver prints
  `network: refused: <reason>`.
- `143`: the process received SIGTERM.

The driver writes the `end` row after the script returns and the UART and broker connections are closed.
If closing the observer then fails, the file can still hold the `end` row while the driver exits with `1`.
So read the exit code together with the file's last row. The runner judges a launch as complete only when
both containers exited with status 0, the emulator printed its bound line, and the teardown was confirmed.

Scripts end by calling `ctx.await_end()` or by returning. The emulator's serial socket closing is recorded as
the step `emulator-ended`. That is not the emulator's bound. The runner checks the bound from the emulator's
own standard error.

## Self-test

The self-test runs the suite's own `standin` and `selftest` commands against the bench. It needs a suite
whose `driver/` has `standin.py` and `selftest.py`. The garage example has both. Set `NETSIM_SUITE_DIR` to
that suite's absolute path, and `NETSIM_DEVICE_HOST` to its device host:

```sh
NETSIM_SUITE_DIR=<absolute path to the suite> NETSIM_DEVICE_HOST=<device host> \
  docker compose -f tools/esp32/netsim/compose.yml --profile selftest up --build --abort-on-container-exit --exit-code-from selftest
NETSIM_SUITE_DIR=<absolute path to the suite> NETSIM_DEVICE_HOST=<device host> \
  docker compose -f tools/esp32/netsim/compose.yml --profile selftest down -v
```

The `selftest` command exits with the code the suite's `run()` returns. The CI job runs the self-test with
`NETSIM_SUITE_DIR` set to `examples/garage-controller/network` and `NETSIM_DEVICE_HOST` set to
`garage-controller.local`.

## Tests

The CI `netsim` job runs these commands. The first installs the pinned test requirements. The second runs
the simulator's tests and the garage example's driver tests, with `PYTHONPATH` set to the simulator's
directory:

```sh
python -m pip install --require-hashes -r tools/esp32/netsim/requirements.txt
python -m pytest -q -p no:cacheprovider tools/esp32/netsim/tests examples/garage-controller/network-tests/driver
```

The same job sets `NETSIM_REQUIRE_ALL_TESTS=1`. With that variable a skipped test counts as a failure, so a
skip cannot hide. Without the variable, a skip is reported as usual.

Host parity checks are separate from the standalone simulator tests. Run them explicitly from the repository
root in an environment with both the host development dependencies (`pyproject.toml`) and the simulator's
pinned dependencies (`tools/esp32/netsim/requirements.txt`) installed:

```sh
PYTHONPATH=tools/esp32/netsim python -m pytest -q -p no:cacheprovider tools/esp32/netsim/host_parity.py
```

Both packages must import successfully; missing dependencies fail collection. This command compares the
suite digest and observation limits across the host and simulator. It is not part of the `netsim` job above.

The job also runs the simulator's own tests inside the image, with no network:

```sh
docker run --rm --network none --entrypoint python trace-netsim:local -m pytest -q tests
```

## What the bench does not protect against

The bench is one trust domain. Its parts share these things:

- **The shared secrets volume.** `netsim-secrets` is a tmpfs owned by 10001:1000 with mode 0770. `init`
  writes it. The broker, `driver`, `device-standin` and `selftest` mount it read-only. The files are written
  with mode 0640, so every process in group 1000 can read them. They include the CA certificate, the broker's
  certificate and key, the device's certificate and key, the OTA token, the OTA signing key, the two MQTT
  accounts in `accounts.json`, the Wi-Fi password and MQTT account in `provision.json`, and the broker's
  `emqx/users.csv` and `emqx/acl.conf`. So the driver can read the broker's private key and the Wi-Fi
  password. The broker can read the OTA signing key.
- **The emulator's own secrets.** `netsim-emulator-secrets` is a tmpfs owned by 10001:1000 with mode 0750.
  Only `emulator` mounts it. It holds `wifi.pass` with mode 0440.
- **The work directory.** `/work` is a host directory mounted read-write in `emulator` and `driver`. Either
  container can write any file in it, including the observations, the requests and the replies.
- **The flash image.** Each launch copies the production flash image into its own host directory. The copy
  stays on the host until the runner removes the directory.

The bench's keys are generated each time `init` starts. A result from the bench says nothing about the release
key, or about how production keys are handled. The bench cannot tell where an observation row came from if
one of its own containers is compromised.

Never put a real credential or a real signing key into the bench.
