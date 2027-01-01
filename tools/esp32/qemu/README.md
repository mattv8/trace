# ESP32 QEMU

The recipe in `docker/Dockerfile` (its `emulator-*` stages) builds the Espressif
QEMU fork at commit `fe9e6cc460eef0358d409614ceeebf67bf96846c`, the head of
unmerged [Espressif PR 214](https://github.com/espressif/qemu/pull/214). The
archive is addressed by commit, not a moving branch or PR ref, but the fork and
its unmerged commit could still disappear. `source.lock` records the source and
Meson subproject URLs, commits and SHA-256 hashes; for the QEMU archive, the
release copy `emulator-source-1` of this repository is tried first and the fork
second. The Debian base image is digest-pinned and packages come from the
2026-12-01 Debian snapshot. The runtime images copy the patched binaries, their
ROM files and licence notices from this recipe. Classic runs use Xtensa's
`esp32` machine. Firmware Lab also runs the single-core RISC-V `esp32c6` machine
for [ESP32-C6-MINI-1-N4](../../../docs/firmware-lab.md#esp32-c6). The `esp32s3`
machine is built in too, but no test of this project covers it.

For the revision-bound Firmware Lab worker, digital feedback and its limits,
see [Firmware Lab](../../../docs/firmware-lab.md). Its direct GPIO input model
does not implement GPIO input matrix routing to peripherals.

The S1a scratch investigation booted unmodified firmware with 4, 8 and 16 MiB
flash, both cores and watchdogs enabled, through `net::begin()` and eight
`loop()` entries. It did not establish determinism, networking, peripheral
behaviour, relay pulses or physical hardware behaviour. The pinned base has no RMT
or IO_MUX model. An emulation result is not hardware evidence.

## Build and run

Run these from the repository root:

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
docker build -f docker/Dockerfile --target emulator-test -t trace-emulator:test .
docker run --rm --network none trace-emulator:local qemu-system-xtensa --version
docker run --rm --network none trace-emulator:local timeout 2 qemu-system-xtensa -machine esp32 -display none -serial none -monitor none
```

The startup smoke check exits with status 124 when the machine remains running
until the timeout.

## Patches 0033–0035: ESP32-C6 ROM and Lab execution

The worker launches `qemu-system-riscv32` with `-machine esp32c6` and passes the
licensed `esp32c6_rev0_rom.elf` to `-bios`. The ELF comes from Espressif's
`esp-rom-elfs` release `20260528`; [source.lock](source.lock) pins its digest
and the [notice](esp-rom-elfs.NOTICE) identifies the license. The standalone
image installs it under `/usr/local/share/qemu`, and the full Trace image
under `/opt/qemu/share/qemu`. The runtime images don't contain a raw C6 ROM.

Patch 0033 loads file-backed segments within internal ROM from the unmodified
ELF. Because that file lacks some initializers referenced by its data-copy
table, patch 0035 supplies modeled startup data for this exact ELF digest.
The model uses pointers to symbols in the ELF and a flash descriptor for the
emulated GD25Q32. These additions let the tested 4 MiB ESP-IDF build boot; they
don't make the sparse ELF equivalent to a raw ROM.

Patch 0034 records direct GPIO levels, output release, software reset and
UART0 TX. Its lab script takes `P` input bias and `I` timed input changes.
The `B <ns>` record marks actual execution at the application's declared
entry point with matching loaded instruction bytes. It does not establish
successful startup. The final `E <end_ns> <tap_bytes> <uart_bytes>` record
must agree with the captured files and the final virtual clock. A boot
banner or a successful process exit alone doesn't establish a passing run.
See the [ESP-IDF fixture scenario](../../../docs/esp32-lab.md#run-the-esp32-c6-fixture)
for actual C6 emulation observations and the
[Firmware Lab reference](../../../docs/firmware-lab.md#esp32-c6) for limits.

## Build stages

The emulator-base stage installs packages from the snapshot, and the source stage
downloads and verifies inputs. All subsequent build and test commands use
BuildKit `RUN --network=none`; the runtime can be run
with `--network none`. `qtests.txt` lists the qtests that the test stage builds
and runs, one name per line; a failing qtest fails the build. `unittests.txt`
lists the QEMU unit tests the test stage builds with `ninja` and runs with the
build's own `meson test`, one name per line, in the same format. The file is
optional: a missing or empty `unittests.txt` runs no unit tests. The stage ends
with `reset-loop.py`, which boots small programs and checks their watchdog, software and
APP CPU resets, the chip enable, the brown-out detector's reset, that a later event of
the lab script does not move an earlier record, and that a UART burst arrives on time while the
CPUs sleep.
A qtest binary that runs longer than ten minutes fails the stage.
On the arm64 build, the configure, compilation and both qtests completed in
those network-disabled steps. A whole-build `docker build --network none`
is different: BuildKit may invalidate the network-enabled source-stage cache,
and then package retrieval cannot succeed.

If the QEMU archive disappears upstream, serve the exact archive from a
temporary local HTTP server reachable by the Docker builder, and set
`QEMU_ARCHIVE` to its HTTP URL with `--build-arg`. The same `source.lock`
SHA-256 check applies. Keep the archive outside the repository.
The other pinned source archives must also be available for a fresh build.

## Adding patches

In a scratch clone of the fork, check out the pinned commit, make and commit
the change, then use `git format-patch` to produce a patch in `patches/`.
Append its filename to `patches/series` in application order; the series file has one patch file name per line, no blank lines, no trailing whitespace, and LF line endings. Patches must
apply exactly, without fuzz, offsets or rejects. Every file a patch adds needs an
`SPDX-License-Identifier:` line in its first 15 lines. Run the input checks and the container test stage.

## Patch 0003: SPI1 dummy cycles on the main flash

This patch changes the ESP32 SPI controller model (`hw/ssi/esp32_spi.c`). The
flash device is unchanged. On the main flash controller (SPI1, chip select 0),
the latency cycles that ESP-IDF adds to a dummy phase at 80 and 40 MHz are no
longer sent to the device. The cycle count comes from the clock register. The
correction applies only to a transaction with a dummy phase and a data-in phase.
Every other transaction, including other SPI ports, chip selects 1 and 2, and
dummy phases without data-in, is forwarded literally.

It is based on the register values the firmware programs for a Quad I/O (0xEB)
NVS read, on ESP-IDF v4.4.7 (the flash HAL's compensation and the ROM constants
`ESP_ROM_SPIFLASH_DUMMY_LEN_PLUS_*`), and on the GigaDevice GD25Q32C command
format. The application's flash HAL computes its own extra dummy count; that
computation was not read.

It assumes that the emulated SPI1 receive path has the input latency that
ESP-IDF's main-flash timing compensation assumes for IOMUX pins. A guest that
reads the main flash at 80 MHz without that compensation would mis-sample on the
real chip. In this model it receives data shifted by one byte.

## Patch 0004: virtual-time bound (`trace-end-ns`)

This patch adds the `trace-end-ns=N` property to the classic `esp32` machine.
`N` is a decimal integer from 1 to 60000000000 with no sign, space, suffix or
leading zero. Any other value is a start-up error with exit status 1.

When the virtual clock (`QEMU_CLOCK_VIRTUAL`) reaches `N` nanoseconds since
power-on, the machine asks the pin tap, if one is attached, whether its window
closes cleanly. If the tap has not failed and no peripheral section is open, the
machine writes `trace-end-ns reached N` and a newline to standard error, then
requests an orderly shutdown with exit status 0. If the line cannot be written, the
status is 1, so status 0 implies the line was written. If the tap has failed, or a
section is open at `N`, the machine writes no line, and the tap's failure sets the
exit status (patch 0007). Without the property there is no timer and no output.

The line and status 0 show that the machine reached its bound. They do not show
that pin evidence exists: a run with no tap attached also prints the line. A pin
claim needs a complete tap from the same launch (patch 0007).

The guest may run for a short time after `N`. Measured with the firmware at
`N = 400000000` in five runs with and without a stop before the shutdown request,
the virtual clock read 444824 ns past `N` at exit in every run, and no UART bytes
arrived after `N`. Nothing stops the vCPUs at `N`, so a consumer that needs
nothing after `N` must enforce that itself.

Do not pass `-no-shutdown` or `-action shutdown=pause`. With either option the line
is printed and the process does not exit. The launcher passes neither.

## Patch 0005: WPA2-PSK access point

This patch adds a WPA2-PSK authenticator to the emulated access point
(`hw/net/esp_wifi_ap.c`, `hw/net/esp_wifi_wpa.c`) and a reader for the transmit
descriptor chain (`hw/net/esp_wifi_dma.c`). The passphrase is read from the file
named by the `passphrase-file` property of `esp32_wifi`: 8 to 63 printable ASCII
characters, with one trailing newline allowed. Errors from the loader name the
property, never the content, and the passphrase is never logged. Pass the
passphrase as a file, never on the command line. A malformed file is a start-up
error: the machine treats a realise error as fatal, and no interface is registered.
With the property unset, the access point is open, and its beacon and probe response
bytes are unchanged.

Report lines. A WPA2-PSK access point writes `wpa2-handshake-report 1` to standard
error once per process, when it is realised and before its network interface is
registered. A failed write fails the realise, and nothing is registered. Each
completed handshake then writes `wpa2-handshake-complete` with the virtual time. A
run that has the report line and no completion line shows that no handshake
completed. A run without the report line cannot show that handshakes were reported.
If the completion line cannot be written, the machine shuts down with status 1.

Evidence. The unmodified firmware completed a WPA2-PSK association and
MIC-verified four-way handshake with the emulated AP under its documented profile.
That run's log begins with the report line and has one completion line. No other
handshake, frame type or frame size has been run.

Handshake. The PMK is PBKDF2-HMAC-SHA1 of the passphrase and SSID (4096 iterations,
256 bits). The PTK is PRF-384. The EAPOL-Key MIC is HMAC-SHA1 truncated to 16 bytes,
computed over the EAPOL header and the declared body with the MIC field treated as
zero. The Key Length bytes are covered by the MIC, but their decoded value is not
validated. The group key is wrapped with RFC 3394. All of these use the base's
crypto library.

Message 2 must match the replay counter of message 1, carry a valid MIC and carry
key info exactly 0x010a. Its key data must be exactly the RSN element the station
sent in its association request: the element ID, the length and the body, with
nothing before or after it. Message 4 must match the replay counter of message 3,
carry a valid MIC and carry key info exactly 0x030a with empty key data. Message 4
is accepted only after message 3 was queued, and only with keys derived for that
session. The state that follows message 3 records that it was queued, not that it
was delivered.

Association. The association request's RSN element is read to its end. After the AKM
list it may carry capabilities (2 bytes), then a PMKID count that must be 0 (2
bytes), then one group management cipher suite (4 bytes). Each is present only if
the ones before it are, and nothing may follow. The suite must be one of the
management frame protection selectors of the 00-0f-ac suite (types 6, 11, 12 and 13).
Other lengths or content are refused with status 40. Capabilities that require
management frame protection are refused with status 31, because the access point
does not protect management frames. Capable without required is accepted. A failed
random draw also refuses the association, with status 40.

Nonces. The access point draws a fresh ANonce and group key from the host's random
source (`qcrypto_random_bytes`) at each accepted association. Host draws do not go
through the guest random source, so `-seed` does not reproduce them, and a same-seed
repeat is not an acceptance check.

Substituted: frame protection. The MAC hardware would encrypt and decrypt data
frames with CCMP. This model does not run CCMP, and no data is encrypted at any point.
Data to the station carries a CCMP header with an incrementing packet number and an
all-zero MIC. The packet number advances only for a frame that was queued.
Station data is decapsulated without a MIC check. The model requires the Extended
IV bit, removes the eight-byte CCMP header and the eight bytes in the MIC's place
without checking them, and bridges the payload. The packet number is not checked: a
protected frame from the station's address is accepted whatever its packet number,
including a repeated one, and including one from an earlier session once a new
handshake has completed. The eight trailing bytes rest on observation: the
production firmware's protected ARP and IPv4 frames carried eight bytes after the
payload, and no other payload type was observed. Both ends are this model, so the
join does not exercise a real cipher.

Dropped frames. Frames the model does not bridge are dropped, each with a traced
reason: fragments (More Fragments set, or a nonzero fragment number; in WPA2 mode
only, since open mode forwards them), QoS data, a frame with no payload byte after
the header, a frame not addressed to the distribution system, a frame without the
Extended IV bit, every unprotected data frame after completion, an address 1 other
than the BSSID, and an LLC/SNAP prefix that does not match. Unprotected null-function
frames from the station are dropped with the other unprotected data; they carry no
payload. A frame from the station with a zero-byte payload is dropped. A bridged
frame is traced with its direction and Ethernet length. A frame to the station is
traced when it is queued, with the length of the frame it is given. Queued is not
delivered: a queued frame can still be purged before delivery by a new
authentication, association or deauthentication.

Transmit chains. The transmit path reads each frame's descriptor chain in
`esp_wifi_tx_gather`. A chain is dropped with a trace when a descriptor or buffer
cannot be read, when a chunk would be cut at the frame buffer, or when the chain ends
without an end mark within 16 descriptors. A frame that reaches the model was read
completely: every read returned OK, the chain ended with its end mark within the
limit, and no chunk was cut. "Read" here means that the region accepted the access.
The unimplemented device regions accept reads and return zeros, so a chain over one
counts as read completely. The largest whole frame the transmit path delivers is 1596
bytes. The largest frame bridged to the station is 1598 of the 1600 bytes of the frame
buffer.

Handshake limits. There is no message 3 retransmit timer. Message 3 is resent only
when the station repeats message 2, up to three sends. When the first message 3
cannot be built or queued, the attempt is abandoned: the session keys, nonces and
counters are wiped, and the station returns to the authenticated state, so no
message 1 is sent until the station associates again. Nothing tells the station that
the attempt was abandoned. A new handshake happens only if the station starts a new
association; the model does not force one. A retry of message 3 that cannot be queued
leaves the message 3 already in flight in place. A retry that queues behind a blocked
frame makes the earlier message 3 stale before the retry is delivered; that answer is
refused, and the handshake goes on only if the station answers the newer message 3.
A lost message 4 is recovered only when the station repeats message 2.

Keys and secrets. Device reset wipes the session keys and the derived PMK. The
passphrase is kept until the device is finalised, which wipes it. A failed report
write fails the realise after the passphrase is loaded and the PMK is derived, and
both stay in memory until the device is finalised.

Scope. The model serves one station. A second station that authenticates takes over
the association. No rekeying, no group-key handshake, no PMF, no TKIP or WPA3, and
no fragmentation, reassembly, A-MSDU or power save. Reassociation requests are not
handled: they change no state and get no answer. A repeated association request
starts a new session. Association and deauthentication reset the session and remove
its frames from the transmit queue.

Open mode. With the passphrase file unset, the access point is open. Its beacon and
probe response bytes are unchanged from the base, and fragments are forwarded and QoS
data is dropped, as in the base.

Receive. Every received frame is bounds-checked before it is read. A packet that is
too short or too large is dropped with a traced reason. A management response is
queued only when the queue has room; the room is checked before any state changes,
and a full queue leaves the state unchanged and is traced.

Tests. Three unit binaries run under the system build. `test-esp32-wifi-wpa` runs
known-answer tests of the primitives and malformed EAPOL-Key frames.
`test-esp32-wifi-ap-wpa` runs device-level tests of the handlers, including the
report line, the passphrase loader, the open-default and WPA2 beacon and probe
response fields, the message 2 and message 4 field checks and the association RSN
element. `test-esp32-wifi-dma` runs the gathering of a transmit descriptor chain: each
refusal, a failed read of a descriptor or a buffer, and the chain limit at 16
descriptors.

## Patch 0006: IO_MUX and RTC IO pads

This patch adds the classic ESP32 IO_MUX pad registers and the RTC IO pad
registers, including the RTC hold fields, to the GPIO model
(`hw/gpio/esp32_gpio.c`). Both are regions of the same device, so one place
resolves each pad from the GPIO matrix, IO_MUX and RTC IO. Each pad reports
`<drive> <pull> <source>`. Drive is `H`, `L`, `Z` or `X`. Pull is `N`, `U`, `D`
or `X`. The source names where the level comes from: `gpio`; `sig<N>` for matrix signal
N; `iomux<F>` for IO_MUX function F; `rtc`; `hold`; `unset`; `input-only` and
`none` for pads without an output; and `pkg` for GPIO 20, whose state depends on
the package. A held pad reports `hold` first, then a pad whose RTC route applies
reports `rtc`, and only a pad with neither reports its IO_MUX function. The state is
read through the read-only `padN` property of the GPIO device (added in patch
0002) and through the pin tap (patch 0007).

What is documented: function 2 is the GPIO function on every output pad. After
reset, IO_MUX selects function 0 and keeps FUN_DRV at 2 (FUN_DRV reads 0 on GPIO 34
to 39). Pads 34 to 39 are input
only. A touch pad's MUX_SEL bit chooses whether IO_MUX or the RTC block controls
its pull. The PAD_DAC MUX bits route pads 25 and 26 to the RTC block, and the
X32P and X32N MUX bits route pads 32 and 33. The ADC1 and ADC2 MUX bits route
GPIO 34 and GPIO 35 only, according to ESP-IDF v4.4.7. A digital reset resets
the GPIO device: IO_MUX, the output, enable and pin registers, the function
output-select registers and the input select. It keeps RTC IO and the levels on the
matrix inputs. A system reset resets RTC IO and the RTC hold bits as well. A CPU
reset resets neither.

On a SoC reset the RTC IO registers are reset first and do not resolve the pads.
The GPIO device reset that follows in the same dispatch resolves every pad once,
after IO_MUX is reset, so a pad changes state at most once per reset.

What is assumed. The pull of an RTC-capable pad is reported only when two
readings agree: the IO_MUX pull bits for a digital pad or the RTC bits for an
RTC-routed pad, and the RTC bits alone. The TRM gives the IO_MUX bits for a
digital pad, but the ESP-IDF driver writes the RTC bits for these pads. So after
the driver sets a pull on a digital-routed RTC pad, the pull reads `X`. GPIO 27's
RDE reset bit is unknown, because the TRM and the SDK header disagree, so its pull
stays `X` until the firmware sets its pull-down. Outside the reset output-disable
case described in patches 0016 and 0028, function 0 reads `X` with source `iomux0`,
even where the table names a GPIO, because neither source says function 0 reaches
the matrix. The DAC power bits (XPD_DAC and DAC_XPD_FORCE on GPIO 25 and 26), the crystal
power bit (XPD_XTAL_32K on GPIO 32 and 33), and the XPD and START bits of each
touch pad (on the GPIO of that pad, and on GPIO 33 and 32 through TOUCH_PAD8 and
TOUCH_PAD9) are assumed routes. The TRM does not name them as routes. A pad on an
assumed route reads its drive as `X` and its source as `rtc`, and its pull follows
the agreement rule above. All of these bits are clear at reset in the SDK defaults.
The basis for treating them as routes is an assumption, and the code states it.

A pad is held when its DIG_PAD_HOLD bit is set (a digital pad) or its own RTC hold
bit is set (an RTC pad). A held pad reports an unknown drive and pull, with source
`hold`, whatever its configuration. The model does not latch the level the pad
held. The report does not show whether the hold is in effect: that depends on
DIG_ISO override bits the model does not track. The SDK clears the unhold override
at start-up, so in a running firmware a set hold bit normally holds the pad.
In RTC IO a plain write makes a bit known only when it writes 1. The GPIO matrix
registers keep the write-makes-known rule from patch 0002. Light sleep is not
modelled, so the sleep fields are stored and never used.

Limits: patch 0006 writes no records. The pin tap, patch 0007, reports the writes
listed in its section. RTC IO registers this patch does not model read zero and
ignore writes. GPIO
20 reads `X X pkg`, because the emulated package is not fixed. The pull costs of
GPIO 0, 14, 15, 27 and the RTC-capable digital pads are listed in `models.json`
under `pull-costs-by-pad`.

## Patch 0007: pin tap (`trace-tap 1`)

This patch adds a pin tap to the GPIO model, a hook in the RTC control device, and
three SoC changes: the reset record, the setter that gives the tap its bound, and
the bound's timer. The bound is set with the `trace-end-ns` machine property, for
example `-machine esp32,trace-end-ns=<ns>`; its accepted values are those of patch
0004, with the maximum raised to 900 s by patch 0010 (`ESP32_TRACE_END_NS_MAX` in `hw/xtensa/esp32.c`),
and further by patch 0027 for a run with a clock file.
The tap writes one line per record, in the format below, with times in virtual
nanoseconds. Attach it with:

```
-chardev file,id=tap,path=<tap-file> -global driver=esp32.gpio,property=tap,value=tap
```

Without the chardev, nothing is written and the machine behaves as before. The
first line is `trace-tap 1`. The records are:

```
P <t_ns> <gpio> <H|L|Z|X> <N|U|D|X> <source> <p|c>
W <t_ns> <gpio> <out|enable|out_sel|pin|iomux|rtcio|rmt|hold-clear>
R <t_ns> <reset-mask-hex> <pro-cause> <app-cause>
U <t_ns> <block> <offset-hex> <value-hex>
F <t_ns> <index> <begin|end>
```

The header is followed by the state of all 40 pads at time 0, a literal zero, before
the guest runs. `P` is written only when a pad's drive, pull or source changes. Its
last field is `p` when a peripheral model's timed section caused the change, and
`c` when the change happened outside a section, which includes a reset.

`R` is written once for each SoC reset, when the reset is dispatched. Its time is
the dispatch time, which can be later than the guest's request. Its fields are the
mask (1 for the PRO CPU, 2 for the APP CPU, 4 for the peripherals, 8 for RTC) and
the reset cause of each CPU. The causes are the values of the `Esp32ResetCause`
enumeration in `include/hw/misc/esp32_rtc_cntl.h`: 1 power-on, 3 software system
reset, 4 overall watchdog, 5 deep sleep, 6 SDIO, 7 and 8 timer group system reset,
9 RTC watchdog system reset, 11 timer group CPU reset, 12 software CPU reset, 13 RTC
watchdog CPU reset, 14 external CPU reset, 15 brown-out, and 16 RTC reset. A digital
reset has mask `7`, a CPU reset mask `1` or `2`, and a reset with no request, such as
power-on or a host reset, has mask `f` (the case where no request is pending in `esp32_soc_reset`).
A scheduled `reset=poweron` or `reset=rtcwdt-rtc` also has mask `f` (patch 0012). The
power-on reset that follows the header is `R 0 f 1 1`. A software system reset,
written to OPTIONS0 bit 31 as an aligned word, is a digital reset with mask `7` and
causes `3` and `3`.

The decoder gives the scope: power-on for mask `f`, digital for `7`, pro-cpu for
`1`, app-cpu for `2`, cpus for `3`, and mask-hex for any other mask. It treats the
power-on record at time 0, after the header, as the start of the run and not as a
reset. A mask-`f` record at time 0 anywhere else is an error. A mask-`f` record
later is an ordinary power-on reset.

`F` records bracket a scheduled fault action: an `F` line with `begin`, the records
the action causes, then an `F` line with `end`, both at the same time. The index
identifies the action. The tap writes these records when a caller asks it to. The
scheduled-fault device of patch 0012 is the caller.

`W` audits guest writes that configure or address a pad, including a write of
the same value, and it is written before the write's `U` check. The writes that give
`W` are: a write to the GPIO output or enable registers (a whole-register write
addresses every pad of the bank; a set or clear register addresses the bits written
as 1; a narrow write addresses only the pads of its byte lanes); a write to PIN or
FUNCn_OUT_SEL (`pin`, `out_sel`); a write to an IO_MUX pad register (`iomux`); a
write to an RTC IO pad register (`rtcio`, for the pad that register serves); a
write to an RTC GPIO pin register (`rtcio`, for the GPIO of its RTC channel), or to
TOUCH_PAD8 or TOUCH_PAD9 (`rtcio`, for GPIO 33 or 32); and a write to DIG_PAD_HOLD
for each pad whose hold bit the write addresses. Patch 0029 marks a known
clear-to-clear hold write `hold-clear`; other hold writes remain `rtcio`. The
decoder counts `hold-clear` in the pad's write audit, including for unused-pin
checks, but excludes it from the first effective configuration time used by the
boot-reset check. Other `rtcio` writes remain configuring writes. A shared SDK
write can thus touch GPIO21 without changing its output. No `W` is written for
IO_MUX_PIN_CTRL, the matrix input select registers, or the sleep fields.

`rmt` records come from a call to the signal-configuration function, for each pad
whose matrix selector names the signal and whose selector bits are all known. The
RMT model makes that call (patch 0008) when a channel's CONF0 is written
(`esp32_rmt_write_conf0`), when a channel's CONF1 is written (`esp32_rmt_write_conf1`), and
when a RAM word inside a channel's region is written (`esp32_rmt_write_ram`). The test-only
property makes it too. The record is a conservative audit: it does not show that the
signal reached the pad.

`U` is written for a guest write to a field the model does not implement, at most
one per write. The scenario check `modelled` fails a run that has any `U` record,
so the reader fails the run on it. A `U` record alone does not fail the tap. A guest
`U` inside a peripheral section does fail the tap. The guest writes that give `U`
are:

- IO_MUX: a write that addresses the function field of a pad, when the function
  after the write is neither 0 nor 2. GPIO 6 to 11 are exempt: the bootloader selects
  their flash functions on every boot, and the pad reads `iomux<F>`. Function 0 is
  the reset value, and a write that selects it gives `W` only.
- DIG_PAD_HOLD: a write that sets bit 13 or any of bits 17 to 31, which no pad maps
  to.
- The RTC GPIO output and enable registers, with their set and clear aliases: after
  a write to either register, a `U` if either retained word is non-zero. This
  includes a write whose bits are all reserved.
- DAC1 and DAC2: after the write, XPD_DAC or DAC_XPD_FORCE is set.
- RTC_CNTL HOLD_FORCE (offset 0xc8): a write that sets one of bits 0 to 17 in a byte
  it addresses.
- DIG_ISO (offset 0x88): a write that sets DG_PAD_FORCE_ISO (bit 13),
  DG_PAD_FORCE_HOLD (bit 15) or DG_PAD_AUTOHOLD_EN (bit 11), in a byte it
  addresses.
- RTC_CNTL_STATE0 (offset 0x18): a write that sets SLEEP_EN (bit 31), in a byte
  it addresses.
- RTC_CNTL OPTIONS0 (offset 0x00): any narrow access. The access has no effect: it
  neither resets nor changes the register or the reset cause.
- SAR_I2C_IO (RTC IO offset 0xc4): a write that changes bits 31 to 23 from the value
  the previous write left.

A `U` record gives the word's offset and the written value shifted into its byte
lanes. The block names are `iomux`, `rtcio` and `rtc_cntl`. A peripheral model may
report its own unimplemented behaviour with a `U` from its own call; that call is
not an integrity failure when it is made inside its section. Other writes to RTC IO
registers that the model does not implement read zero and are ignored without a
record.

Timing. A record carries the virtual clock read once at the entry of the producer,
after the check that the tap is attached and open. The initial block is stamped
with a literal zero. With a CPU executing under the fixed instruction-count shift,
the instruction budget rounds up by 0 to 7 ns. That is not a bound on when every
future timer is dispatched. With `sleep=off`, when every CPU is idle the clock
advances exactly to the next eligible deadline, and an overdue callback runs at the
next opportunity without its clock being moved back. With `sleep=on` there is no
bound on a callback's time, and the networked tier does not claim pulse width.

Window. The tap writes only inside `[0, N)`, where `N` is the bound. An operation
whose clock reads `N` or more has no effect, and so does any operation after the
bound's callback has sealed the tap. The last instant recorded is `N` minus 1. The
reader rejects a record at or above the run's duration.

Seal. At the bound the tap is sealed. If it has not failed and no section is open,
the machine prints its marker and requests status 0 (patch 0004). Otherwise the
tap fails, and the machine prints no marker.

What is assumed. The record is the model's state of each pad. It does not hold
electrical behaviour such as drive strength, glitches or power-up levels. The
audit for an untouched pad is only as good as the write records. A pad gets a write
record only when a configuring write addresses it. A firmware that writes a whole
output register addresses every pad of that bank, so it gets a write record on each. An IO_MUX
write that selects function 0 or 2 gives a `W` record and no `U` record, and the
boot path's writes to GPIO 6 to 11 give no `U` as described above. The consequence of each assumption, and whether
a run fails loudly or passes silently, is stated in `models.json`.

Failure. The tap latches its first failure. A failed or short write to the tap file,
a guest write or guest `U` inside a peripheral section, a reset inside a section, a
section opened while one is open, a section closed while none is open, a section
still open at the bound, and a model's call to `esp32_trace_fail` each latch one.
The first failure is reported once on standard error as `esp32 pin tap: <reason>`,
nothing more is written to the tap, and QEMU is asked to exit with status 1. A
failure while the initial block is written stops QEMU at start-up with the same
message. After a failure the bound prints no line.

Three things are kept apart. The tap's integrity is its failure latch and the seal
at the bound. A `U` record is a guest write that a model does not implement: the tap
writes it, and the reader fails the run on it. The process ending at its bound is
the marker and status 0 of patch 0004, which show only that the machine reached its
bound.

A run that completes with a certified tap, no `U` record and a complete file shows
that no audited write and no modelled transition happened on the pads inside
`[0, N)`. It does not show that the pads were inactive at or after `N`, that no
register access took place, or anything about the physical relay. With no tap
attached, the marker and status 0 show nothing about pin evidence.

A device model calls `esp32_trace_fail(reason)` when it cannot go on in a way the
trace can vouch for. The call latches the same failure, with the fixed reason text
the caller supplies. It has no effect at or after the bound or on a sealed tap. The
clock checks of the reset and of the scheduled-fault device (patch 0012) make this call.

The `trace-test` property is for the qtests only. Outside the qtest accelerator it
is refused at start-up with `trace-test is only for qtest`, and the emulator does
not start. Its arguments are parsed exactly: a signal is 0 to 255, and a fault
index is 0 to 255.

## Patches 0016–0018: reset pads and virtual-time repeatability

Patch 0016 first modeled reset output-disable for GPIO25, 27 and 32. Patch 0028
extends that model to the output pads: it initializes reset ownership for them
and extends possible RTC hold or isolation uncertainty beyond the original three.
The modeled output-pad mask covers GPIO0–19, 21–23, 25–27 and 32–33; it excludes
GPIO20, absent GPIO24 and GPIO28–31, and input-only GPIO34–39. GPIO20 exists on
ESP32-PICO-V3 but its package is not settled in this model. Acceptance profiles
have a narrower allowed pin set.
While reset ownership holds, the model reports high impedance without declaring
unknown matrix bits or pulls known. In the tap, `reset-pad` means a reset-owned
high-impedance state with no pull; `reset-oe` represents output disable with a
pull that can be known or unknown. Configuration, routing or hold conditions can
invalidate ownership. The decoder checks `reset-pad` against the modeled output
pad set, requires high impedance, no pull and CPU timing, and validates reset
provenance; a digital reset must have matching CPU causes. RTC uncertainty can
still produce unknown drive and pull. These are model states, not measurements.

Patch 0017 fences sibling guest execution during a pending reset in round-robin
icount, while continuing CPU stop and work processing. Replay playback retains
its recorded instruction schedule. Patch 0018 schedules Xtensa CCOMPARE using
the CCOUNT clock epoch and fractional tick phase rather than shifting the
deadline on rearming. The native test stage includes `test-xtensa-ccompare`;
`reset-loop.py` also exercises APP CPU reset.

In one investigated A6-pro fixture case, three new runs produced identical raw
tap bytes and matching decoded shapes. This is bounded emulator repeatability,
not a guarantee for other runs or physical timing. Unknown states and ambiguous
ordering remain grounds for refusing replay; older captures are not rewritten.

## Patch 0008: RMT transmit model

This patch replaces the unimplemented RMT block at `0x3ff56000` with a model of
the classic transmitter (`hw/misc/esp32_rmt.c`). Channels 0 to 7 drive matrix
signals 87 to 94. A transmission is timed from the RMT registers. The divider and
clock source are read when it starts (in `esp32_rmt_start`). The APB frequency is
40 MHz at reset, and the SoC sets 80 MHz while the PLL is the clock source
(`APB_FREQ_RESET` in `esp32_rmt_init`; `esp32_clk_update` in `hw/xtensa/esp32.c`).
A transmission follows a change of it (patch 0024).

Timing. Each edge is scheduled at its deadline. Deadlines are counted from the
start of the transmission and are not accumulated (`esp32_rmt_edge_ns`, and `esp32_rmt_send_entry` with the comment above it). Each edge is recorded at the virtual clock its callback reads,
never at the deadline. The tap's header describes that clock: under fixed
`-icount shift=3` the instruction budget adds 0 to 7 ns, which is not a bound on
callback dispatch; with `sleep=off` and every CPU idle, the clock reaches the next
eligible deadline exactly; with `sleep=on` there is no bound (the header comment of `hw/misc/esp32_trace.c`).
The width error due to dispatch is the closing edge's lateness minus the opening
edge's. A networked run gives no width verdict. The first entry is applied by the
start write, so its start latency is zero (the comment above `esp32_rmt_send_entry`; `esp32_rmt_start`). Later
levels and the end are applied by a timer callback inside a peripheral section, so
the tap records them with cause `p` (`esp32_rmt_timer_cb`).

Threshold. Reaching TX_LIM raises the threshold interrupt (patch 0019). Two uses are
reported, once per transmission, with tag `1003` and the limit masked to nine bits
(`esp32_rmt_report_threshold`): a limit of 0, at the start, and a write that changes the
stored TX_LIM word while the channel transmits.
Reserved high bits alone also report, with the same nine-bit value (the `RMT_TX_LIM_BASE` case of `esp32_rmt_write`).
Neither report ends the transmission.
Enabling the threshold interrupt is quiet (the `RMT_INT_ENA` case of `esp32_rmt_write`).

Gate and reset. A write while the clock is gated or the reset is held is reported
and has no effect (the clock and reset check at the start of `esp32_rmt_write`). Gating the clock off during a transmission is
reported with tag `1001` and value 0, and the transmission continues (`esp32_rmt_periph_in`, clock input).
Asserting the peripheral reset during a transmission is reported with tag `1002`
and value 1, and it ends the transmission (`esp32_rmt_periph_in`, reset input). The test
`/trace/esp32/rmt/report-tag/write-reset-distinct` checks that the `1002` report
and a guest write at offset `ffd` are told apart.

Report offsets. A report with an offset below `0x1000` names a guest address of the
block. Such a report includes applied or ignored writes, refused starts and region
exhaustion, so it is not always a write that was not applied (the comment above `RMT_TAG_PERIP_CLK`).
Offsets `0x1000` and above are synthetic tags: `1001`, `1002` and `1003` as described above,
`1004` for a read, below, and `1005` for memory that was never written (patch 0019).

Reads. A read of a location the model holds no value for is reported with tag
`1004`, and its value is the aligned word offset read. Those locations are the FIFO
data ports at offsets `0x00` to `0x1f`, and every offset that falls to the read's
default (the FIFO branch and the default of `esp32_rmt_read_word`). Such a read is reported at every width,
once per delivered access, and it returns zero. Reads of modelled registers are not reported. A
RAM read returns the stored word. It is reported with the same tag when FIFO_MASK is clear, because
FIFO-mode access is not modelled, and when the word was never written (`esp32_rmt_read_ram`,
patch 0019). Reads of APB_MEM_ADDR return zero, because no write stores that
field and reset clears it (`esp32_rmt_read_word`; `esp32_rmt_reset_hold`). STATUS holds only the transmit state,
the read address and the empty flag (`esp32_rmt_read_status`, patch 0019). The tests
`/trace/esp32/rmt/read-report/fifo-word` and
`/trace/esp32/rmt/read-report/default-word` check the report and the zero; the
`conf-quiet`, `status-quiet` and `ram-quiet` cases check that modelled reads are
not reported.

Writes to other offsets. A write to an offset with no register in the write switch,
and a write to APB_MEM_ADDR, has no effect and gives no record (the APB_MEM_ADDR case of `esp32_rmt_write`,
the default of its switch).

Reset. A digital reset (mask 7) or a reset with mask f writes its `R` record, then
cancels an active transmission before the RTC and peripheral resets. The cancellation
makes no report (`esp32_soc_reset`). A CPU-only reset leaves
transmissions running. The test `/trace/esp32/rmt/cpu-reset-keeps-tx` checks
this, and `/trace/esp32/rmt/digital-reset-mid-tx` checks the digital case.

Narrow accesses. A delivered write narrower than a word is reported with its own
address and value, and it has no effect in any state (the narrow check at the start of `esp32_rmt_write`). An outer
transfer may split into several accesses, and each is handled this way. A narrow read
returns the addressed bytes of the aligned word read (`esp32_rmt_read`). The tests are
`/trace/esp32/rmt/narrow-read/*` and `/trace/esp32/rmt/narrow/*`.

Output. The model's pulses reach a pad only through the GPIO matrix, as for every
peripheral signal (patch 0006). The output enable of channels 5 and 6 is an
assumption (`models.json`, rule `output-enable-channels-5-6`).

What is assumed: REF_TICK is 1 MHz (`REF_TICK_HZ`). The divider, clock
source and region size are latched at the start write, and the divider's phase starts
there (the comment above `esp32_rmt_start`). TX_START reads back 0 after a start (`esp32_rmt_write_conf1`). A start while a
transmission is active is ignored and reported, and the transmission continues
(`esp32_rmt_conf1_is_unmodelled` and the start step of `esp32_rmt_write_conf1`). Patch 0019 describes the end of a region, and
MEM_RD_RST during a transmission. Carrier modulation is not modelled: a start with the carrier
enabled is refused, and that includes the carrier's reset value 1 (the carrier check in `esp32_rmt_start`). The
consequence of each assumption is stated in `models.json`.

Reported and not refused: a change of divider, clock source, carrier enable or MEM_SIZE
during a transmission (the transmission keeps the settings it
started with, and the run fails on the report) (`esp32_rmt_write_conf0`, `esp32_rmt_write_conf1`),
and writes to the FIFO data path, or to RAM while the FIFO mask is clear
(`esp32_rmt_write_ram`, and the FIFO path of `esp32_rmt_write`). Refused and reported: receive mode, continuous transmission,
memory power-down, carrier modulation, and a MEM_SIZE of 0 or above 8 (the refusal checks of `esp32_rmt_start`).
A refused start leaves the pad unchanged, and the run fails. Reads are reported only
as described under Reads above.

No configuration is needed. The model runs whenever the firmware starts a
transmission.

## Patch 0009: clock configuration report

This patch does not model the clocks. It reports clock register writes that the RMT
timing and the APB clock depend on, when the value is one the model does not carry,
so that a run that uses such a value fails. It also fixes which scoped reset requests
the SoC accepts, and the causes it records.

- APB_CTRL (`hw/misc/esp32_apb_ctrl.c`): every access to that device is logged under
  `LOG_UNIMP`, and its reads return 0 (`esp32_apb_ctrl_read` and `esp32_apb_ctrl_write`). A `U syscon` record is written for
  a write that touches a pre-divider byte of SYSCLK_CONF and leaves the merged count
  nonzero (the pre-divider check in `esp32_apb_ctrl_write`); for a write that touches the TICK_NUM byte of
  XTAL_TICK_CONF or PLL_TICK_CONF with a value other than 39 or 79 (the tick check in `esp32_apb_ctrl_write`); and
  for any write that touches the TICK_NUM byte of CK8M_TICK_CONF or APLL_TICK_CONF
  (the same check, for CK8M and APLL). The byte shadows start at zero, so they audit the bytes written since
  reset, not the hardware's reset values (the byte merge in `esp32_apb_ctrl_write`; `esp32_apb_ctrl_reset_hold`). The RAM overlays at
  offsets `0x78` and `0x7c` are not accesses to this device (patch 0009 message).
- RTC_CNTL (`hw/misc/esp32_rtc_cntl.c`): a narrow write to CLK_CONF is reported at its
  own offset and ignored (the narrow check at the start of `esp32_rtc_cntl_write`, CLK_CONF). Selecting the 8 MHz clock (value 2) or APLL
  (value 3) as the CPU clock is reported at each write that selects one, at CLK_CONF
  offset `0x70` (the CLK_CONF case of `esp32_rtc_cntl_write`). ANA_CLK_RTC_SEL value 3 is reserved: the write is
  reported at offset `0x70`, and the select keeps its previous value (the same case).
  Entering the PLL state with BBPLL_FORCE_PD set is reported at the write that causes
  it, whether an OPTIONS0 or a CLK_CONF write (the OPTIONS0 and CLK_CONF cases of `esp32_rtc_cntl_write`; `esp32_rtc_pll_forced_down`).
  The tests `/trace/esp32/clock/rtc-select-narrow`, `/trace/esp32/clock/ana-sel-reserved`
  and `/trace/esp32/clock/bbpll-pd-after-pll` check these.
- An RTC-domain reset clears BBPLL_FORCE_PD and returns the clock selects to their
  power-on values; a digital reset keeps them (`esp32_rtc_clock_power_on`; `esp32_rtc_cntl_reset_hold`). The model keeps
  the base emulator's 8 MHz fast clock, and nothing reads it (`esp32_rtc_update_clk`). The tests
  `/trace/esp32/clock/bbpll-full-reset-clears` and
  `/trace/esp32/clock/bbpll-digital-reset-keeps` check the reset behaviour.
- DPORT (`hw/misc/esp32_dport.c`): a write of the reserved CPUPERIOD_SEL value 3 is
  reported at offset `0x3c` and keeps the previous selection (the `A_DPORT_CPU_PER_CONF` case of `esp32_dport_write`). The test
  `/trace/esp32/clock/cpuperiod-reserved` checks it.

Reset requests. The RTC's OPTIONS0 write stores no reset cause. Its system, PRO CPU
and APP CPU strobes pulse the system, PRO CPU and APP CPU requests in that order
(the OPTIONS0 case of `esp32_rtc_cntl_write`, `hw/misc/esp32_rtc_cntl.c`). The SoC decides each request
(`esp32_request_core_reset`, `esp32_request_cpu_reset`, and the handlers below them, in `hw/xtensa/esp32.c`). A pending peripheral reset wins: a later
CPU request is not taken, and its cause is not recorded. CPU requests join one
another, and each keeps its own cause. A peripheral (digital) request replaces the
pending CPU requests, and records its cause for both CPUs. So a write that has the
system strobe and a CPU strobe records the software system cause, 3, for both CPUs.
A write with no strobe queues nothing. Written alone, the PRO strobe gives mask 1 with
causes 12 and 1; the APP strobe gives mask 2 with causes 1 and 12; PRO and APP together
give mask 3 with causes 12 and 12; and any write with the system strobe gives mask 7
with causes 3 and 3, whether or not a CPU strobe is in the same write. A CPU that is
not requested keeps its earlier cause, which is 1 after power-on. The digital reset
line, `esp32_dig_reset`, records cause 3 for both CPUs without any RTC write
(`esp32_dig_reset`). Host-requested resets without a scope are outside this rule. The tests
`/trace/esp32/rmt/reset/causes/system-pro`, `/trace/esp32/rmt/reset/causes/system-app`,
`/trace/esp32/rmt/reset/causes/system-both`, `/trace/esp32/rmt/reset/causes/pro-only`,
`/trace/esp32/rmt/reset/causes/app-only`, `/trace/esp32/rmt/reset/causes/pro-app` and
`/trace/esp32/rmt/reset/causes/system-only` check the records. The watchdog cases
`/trace/esp32/rmt/reset/watchdog/system-system`,
`/trace/esp32/rmt/reset/watchdog/system-cpu` and
`/trace/esp32/rmt/reset/watchdog/cpu-system` check the watchdog requests, with the
cause of the request that wins. `/trace/esp32/tap/options0-sw-reset-word` checks that
a word write of the system strobe records `R 0 7 3 3`.

## Patch 0010: trace-end-ns limit

This patch raises the largest accepted `trace-end-ns` from 60 seconds to 900 seconds
(`ESP32_TRACE_END_NS_MAX`). The range check is in `esp32_machine_set_trace_end_ns`,
and the property description is in `esp32_machine_class_init`. The range check, the start-up error and the property description share
the same maximum; the canonical decimal form is unchanged. The maximum is checked at
start-up. The test
`/esp32/trace-end/limit-accepted` accepts 900 s, and the test
`/esp32/trace-end/limit-refused-with-figure` checks the refusal of the next value. Neither
shows that a timer fires at that bound (patch 0010 message).

## Patch 0011: brown-out interrupt and RTC register model

This patch models the brown-out part of the RTC controller
(`hw/misc/esp32_rtc_cntl.c`) and connects its interrupt line to the interrupt matrix
(`hw/xtensa/esp32.c`). The registers are INT_ENA at `0x3c`, INT_RAW at `0x40`, INT_ST
at `0x44` and INT_CLR at `0x48`, and BROWN_OUT is at `0xd4`. INT_ST is INT_RAW and
INT_ENA ANDed together. A write to INT_CLR clears each raw bit that it sets to 1. The
brown-out source is bit 7 of the interrupt registers. The RTC core interrupt goes to
interrupt matrix source 46 (ETS_RTC_CORE_INTR_SOURCE). The line is raised when any raw
bit and its enable bit are both set. After the matrix's own reset the line is driven
again, so a pending level reaches the matrix (`esp32_rtc_cntl_redrive_irq`, called from
`esp32_soc_reset`).

BROWN_OUT holds the detector's enable at bit 30, its threshold in bits 29 to 27, its own
reset enable at bit 26, the reset wait in bits 25 to 16, the radio power-down enable at
bit 15 and the close-flash enable at bit 14. The detect bit is bit 31 and read-only. The
reset value is `0x13ff0000`, the SDK's value, and an RTC-domain reset writes it back
(`esp32_rtc_cntl_reset_hold`).

Other interrupt sources are not modelled. Their enable bits are stored and read back,
and a write that enables one of them is reported as an unmodelled record.

A narrow store to one of these registers is reported as a guest write and has no
effect. A narrow read returns the addressed bytes of the register's word.

What the detector does is [patch 0021](#patch-0021-the-brown-out-detector). Before that
patch the detect bit stayed set until an RTC-domain reset, the threshold and the wait had
no effect, and the flash and the radio were reported as unmodelled.

The tests of the registers are in `tests/qtest/esp32-faults-test.c`, under
`/xtensa/trace/esp32/faults/`: `brownout-detector-off`, `brownout-raises-and-clears`,
`rtc-other-source-unmodelled`, `brownout-reset-value`, `brownout-sets-detect-bit`,
`rtc-narrow-store-reported`, `rtc-level-redriven-after-digital-reset`,
`brownout-detect-survives-int-clear`, `brownout-detect-survives-rewrite`,
`brownout-detect-cleared-by-system-reset` and `rtc-narrow-reads-return-bytes`.

## Patch 0012: scheduled faults (`trace-faults`)

The machine property `trace-faults` takes one entry: a trigger, a colon and an action, with no commas,
spaces or quotes. An empty value is no schedule. A value that contains `;` stops the start, as do an entry
that does not parse, a property given without `trace-end-ns`, and, outside the test accelerator, instruction
counting that is not in its fixed-shift mode (`esp32_faults_arm`, `parse_entry`).

Triggers. `t=<ns>` fires at an absolute virtual time from 1 ns, and never at or after the bound
(`parse_entry`, `fault_fire`). `gpio<P>=H[#<k>]+<ns>` fires `<ns>` after the pad `P` (0 to 39) is driven high
for the `k`-th time. `k` is 2 to 16, and the first occurrence has no suffix (`parse_trigger`).

Actions. `reset=<kind>`, with kind `dig`, `mwdt0-sys`, `mwdt1-sys`, `mwdt0-cpu`, `mwdt1-cpu`, `rtcwdt-sys`,
`rtcwdt-rtc` or `poweron` (`reset_names`). `stall=<cpu>`, with cpu `pro`, `app` or `both`. `poke=<target>=<value>`,
with the targets of `parse_poke`: `gpio.out.<P>` and `gpio.enable.<P>` (value 0 or 1); `gpio.out_sel.<P>`
(value 0 to 511); `rmt.idle_level.<C>` and `rmt.idle_enable.<C>` (value 0 or 1); and `rmt.end_marker.<C>`
(value 0 only); with `<C>` from 0 to 7. A GPIO target needs a pad that has an output register. `brownout` trips
the brown-out detector (patch 0021).

Firing. An entry fires in its own timer callback, `fault_timer`, which calls `fault_fire`. The begin record
`F <t> <index> begin` and the end record `F <t> <index> end` bracket the action, and both carry the time the
callback runs. The device never inserts a future deadline from inside another model's callback; the header
comment of `esp32_fault.c` gives the reason. So a pad trigger's first callback comes from the rise itself, at
the rise's own time, and only then is the real deadline, the rise plus the offset, inserted. A deadline that is
not ahead when the callback is serviced, a zero offset among them, fires at once (`fault_timer`).

Lateness. The header names two sources, and they are not the same. Under icount with a CPU running, the
instruction budget rounds a timer to the first instruction boundary at or after its due time: 0 to 7 ns at the
fixed shift of 3. With every CPU idle and `sleep=off` the clock reaches the next eligible deadline exactly; with
`sleep=on` the host paces the clock and there is no bound. The device claims nothing about when a callback is
dispatched.

Pad triggers. The GPIO model reports a pad's rise to `fault_pad_high` after its pass has written its records,
each with the time the pass read once before it (`esp32_gpio_resolve_all`). The GPIO block's reset pass
(`esp32_gpio_reset_hold`) reports no rise. A rise from a GPIO, IO_MUX or RTC IO register write, an
output-select poke, or a change of a matrix input counts. The header says that a peripheral reset which drives a
routed pad high also counts; no test asserts that. The `k`-th rise arms the timer at the rise's time, later rises
do not arm it again, and counting stops at the occurrence. A deadline at or after the bound is not armed
(`fault_pad_high`). Test `rise-after-select-no-refire` asserts that three rises of pad 5 under `gpio5=H+1`
produce one pair, beginning at 1001.

Resets. A reset is applied in the entry's callback (`esp32_soc_reset_kind`, `esp32_soc_reset_with`), so its
`R` record lies between the pair's begin and end lines. Test `reset-pad-inside-pair` asserts that a digital
reset's pad record also lies inside the pair. Each kind has an entry in `esp32_reset_specs`: a mask, the causes
of the CPUs it resets, and a shutdown cause. A cause of -1 keeps the stored value.

- `dig`: mask 7 (both CPUs and the peripherals), causes 3 and 3: `R <t> 7 3 3`.
- `mwdt0-sys`: mask 7, causes 7 and 7: `R <t> 7 7 7`. `mwdt1-sys`: mask 7, causes 8 and 8: `R <t> 7 8 8`.
  `rtcwdt-sys`: mask 7, causes 9 and 9: `R <t> 7 9 9`.
- `mwdt0-cpu`: mask 1 (the PRO CPU), cause 11 for it, and the APP CPU keeps its stored cause: `R <t> 1 11 1`
  after power-on. `mwdt1-cpu`: mask 2 (the APP CPU), cause 11 for it: `R <t> 2 1 11`.
- `rtcwdt-rtc`: mask f (the RTC domain included), causes 16 and 16: `R <t> f 16 16`.
- `poweron`: mask f, causes 1 and 1 on both CPUs: `R <t> f 1 1`.

Test `reset-kinds` asserts the record of each kind except `poweron`, inside a pair, with one reset. Test
`reset-poweron-whole-chip` asserts the `poweron` record and that the brown-out register reads its reset value
(`0x13ff0000`) afterwards. A digital reset that comes from the `dig-reset` input, outside any entry, writes
`R 0 7 3 3`; test `dig-input-records-sw-reset-cause` asserts that. Test `watchdog-request-after-entry-taken`
asserts that a watchdog system reset expiring after a scheduled `mwdt0-cpu` entry writes its own `R <t> 7 7 7`
record after the pair's end line. The causes are the reset reasons of table 7.1-1 (`reset-kind-causes`).

Stalls. `stall=<cpu>` sets the device's fault stall level for the named CPUs (`fault_stall_cpus`), which holds
the CPU's run stall. A reset whose scope includes a CPU lowers that CPU's line (`esp32_soc_reset`). Test
`stall-survives-other-cpu-reset` asserts that a reset of the PRO CPU alone, by its watchdog, leaves the APP
stall in place. Test `stall-both-dig-reset-releases-pro` asserts that a digital reset releases the PRO stall;
it reads the PRO line only.

Pokes. A GPIO output or enable poke is a W1TS or W1TC register write through the GPIO register path
(`fault_poke`), the path a guest write takes, so the tap records it the same way; test `poke-gpio-out` asserts
`W 1000 5 out`. A `gpio.out_sel` poke goes through `esp32_gpio_poke_out_sel`: it sets the selector field and
keeps the known state of the other fields (tests `poke-out-sel-keeps-other-fields` and
`poke-out-sel-keeps-unknown-neighbours`). An RMT idle level or idle enable poke goes through the channel's CONF1
path (`esp32_rmt_poke_conf1`), which clears the strobe bits in the value it writes, so the RMT's own reports
apply. An end-marker poke (`esp32_rmt_poke_end_marker`) finds the first zero-period entry the transmitter comes
to, sets its period to 1 and keeps its level, with a RAM write. The tap records `U rmt <offset> <word>` for it only
when that entry is in the word being sent or in the next one, where the write may come too late (patch 0019). Test
`poke-rmt-end-marker-continues` asserts `U 5000 rmt 804 80060001` inside the pair for the next word, and that the
transmit-end interrupt is raised at 14000 and not before. The driver's stop word has two zero-period entries, and the
poke clears one of them: the transmission then ends one tick later, at the other (test
`poke-rmt-end-marker-two-ahead`).

A poke is refused, and its entry fails, when the RMT clock is gated or its reset is held (`esp32_rmt_poke_refusal`,
for every RMT poke; tests `poke-rmt-gated-refused` and `poke-rmt-reset-held-refused`). An end-marker poke is also
refused when the channel is not transmitting, when no end marker lies ahead of the read position (test
`rmt-end-marker-no-marker-ahead-refused`), and when the transmitter comes to a word that was never written before
one (test `rmt-end-marker-unwritten-refused`).

Brown-out. `brownout` makes the output of an enabled detector go high. It stays high until the next reset of the
PRO CPU, which is the restart of the chip: a digital reset, or the CPU resets with which ESP-IDF restarts (test
`brownout-ends-with-a-restart`). The effects are those of patch 0021, the detector's own reset among them. With the
detector disabled nothing happens. The action declares no supply voltage, so it says nothing about the flash. A dip of
a known depth and length is written with `V` lines of the lab script.

Failure. An entry fails, and writes no `F end` record, in these cases:

- a reset is already requested. This is checked before the begin record, with the reason
  `a reset is already requested` (test `reset-refused-when-watchdog-requested` asserts that text);
- the tap failed on the begin record;
- the chip enable is low (patch 0020), with the reason `the chip enable is low`;
- a poke is refused;
- the clock moved between the begin record and the end of the action, with the reason
  `the clock moved while the fault was applied`.

The reason goes to the tap's failure function, `esp32_trace_fail`, which has three outcomes
(`include/hw/misc/esp32_trace.h`). REPORTED: the tap printed the reason and requested exit status 1. EARLIER:
the tap had already failed. UNREPORTED: the tap cannot report, because it is not attached, is sealed, is at or
after the bound, or has no initial block yet. The device prints its own line, `trace-faults entry <n>: <reason>`,
only for UNREPORTED. Every case requests exit status 1. `fault_fail` makes the first failure end the device's
callbacks: `fault_timer` and `fault_pad_high` check its flag. Test `poke-rmt-gated-refused` asserts that the tap
prints `esp32 pin tap: the pulse generator's clock is gated` and that the device prints no line of its own;
test `bound-without-tap-after-refused-poke` asserts that without a tap the device prints `trace-faults entry 0:`
with the same reason.

Bound. The bound's callback, `esp32_trace_end_timer_cb`, seals the tap first, then checks the device's failure flag.
After a device failure it prints no bound line and requests status 1, with or without a tap. When only the tap has failed,
it prints no bound line, and the status 1 the tap requested stands. Otherwise it prints `trace-end-ns reached`
with the bound and requests status 0. Test `failed-entry-then-bound-no-certificate` asserts status 1 and no bound
line with no tap; test `failure-and-bound-one-drain` asserts no bound line after a refused poke with a tap.

Clock. Three measures keep one time on an entry's records.

1. Before a synchronous reset, `esp32_soc_reset_with` clears `halted` on the CPUs in the reset's scope, so an
   idle warp cannot start inside the reset. It does not clear the run stall and does not restart a CPU outside
   the scope.
2. `esp32_reset_check_clock` runs after the GPIO model's reset, in a reset that includes the peripherals. If the
   clock has moved since the reset's record, it calls the tap's failure function with
   `the clock moved between a reset's record and its pads`. A move after the pads is not checked.
3. `fault_fire` reads the clock before the begin record and again after the action, and fails the entry if the
   two differ.

The comments in the code say that under the test accelerator an idle step does not move the clock, so the failing
branches of measures 2 and 3 are reached only by fixture runs. No test in the file asserts either branch.

Limits. `poweron` is a reset of the whole chip with no hold time, with which the flash starts up again (patch 0021); `E` lines of the lab script (patch 0020) hold the
enable pin low. The watchdog kinds select a scope and a cause; no countdown runs. A stalled CPU executes nothing until a reset of that
CPU lowers its line. A completed run is an observation of the model and the fixture, not a safety result; the
rules of `trace-faults` in `models.json` say what each assumption is.

Tests. The names below are registered in `tests/qtest/esp32-faults-test.c`, under `/xtensa/trace/esp32/faults/`. They are the
registered names of this patch; the brown-out and RTC names are listed under Patches 0011 and 0021.

`refusals`, `refused-comma`, `icount-required`, `dig-input-records-sw-reset-cause`, `reset-kinds`, `reset-pad-inside-pair`, `pad-trigger-first`, `pad-trigger-occurrence`, `pad-trigger-never`, `poke-gpio-out`, `poke-gpio-enable`, `poke-gpio-out-sel`, `poke-gpio26-only`, `rise-after-select-no-refire`, `pad-deadline-at-bound-not-armed`, `schedule-limit-accepted`, `property-after-start-refused`, `poke-rmt-idle-level`, `poke-rmt-idle-enable`, `poke-rmt-end-marker-aborts-idle`, `poke-rmt-end-marker-continues`, `stall-lines-app-only`, `stall-lines-pro-only`, `stall-survives-other-cpu-reset`, `stall-released-by-own-cpu-reset`, `stall-both-dig-reset-releases-pro`, `stall-both-pro-reset-releases-pro-only`, `pad-rise-at-zero-does-not-fire`, `poke-out-sel-keeps-other-fields`, `poke-out-sel-input-only-refused`, `failure-and-bound-one-drain`, `rmt-idle-poke-keeps-cursor`, `failed-entry-then-bound-no-certificate`, `reset-dig-keeps-rtc-clears-gpio`, `rmt-idle-poke-sets-no-strobe`, `poke-rmt-end-marker-upper-half`, `rmt-end-marker-no-marker-ahead-refused`, `poke-rmt-gated-refused`, `poke-rmt-reset-held-refused`, `entry-due-at-bound-does-not-fire`, `rmt-end-marker-after-wrap`, `reset-poweron-whole-chip`, `nothing-fires-after-tap-failed`, `refused-second-entry`, `reset-refused-when-watchdog-requested`, `watchdog-request-after-entry-taken`, `bound-without-tap-after-refused-poke`, `bound-with-tap-refusal-at-edge`, `icount-auto-refused` and `poke-out-sel-keeps-unknown-neighbours`

## Patch 0014: no time skip before a reset is applied

This patch changes QEMU's instruction-counting clock (`accel/tcg/icount-common.c`, `system/runstate.c`), not an ESP32
device. With `-icount sleep=off`, as the launcher sets it, the virtual clock skips to the next timer when every CPU is
idle. The guest or a watchdog requests a reset, and QEMU's main loop applies it a little later. QEMU counted the CPUs as
idle in that time too, so the clock could skip ahead. Which of QEMU's threads came first decided whether it did, and runs
of one image could differ:

- A reset came late, at the next timer's deadline instead of its own time. The reset of a watchdog could take the place
  of one that firmware had asked for.
- The boot watchdog that a digital reset arms (timer group 0) could expire before the ROM ran its first instruction, so
  the chip reset a second time, 325 ms later.

With the patch the clock does not skip from the request until the CPUs run again. It still advances with the instructions
of a CPU that is running at the request, until the main loop pauses it, so the time of an `R` record can still differ
slightly between runs.

Test. The qtests run no guest code and do not see this. `reset-loop.py` runs in the test stage after them. It boots two
small programs through the ROM, one that lets a watchdog expire and one that asks for a software reset, and checks the
cause and the delay of every reset. Without the patch both fail.

## Patch 0015: ADC1 readings (`A` lines of the lab script)

Before this patch the SENS block (`0x3ff48800`) read zero. ESP-IDF waits for the done
bit of an ADC1 conversion inside a critical section, so a firmware that read ADC1
waited until the interrupt watchdog reset it.

The patch adds a device for the block (`hw/misc/esp32_sens.c`). It holds the five
registers that a single read under software control uses: SAR_READ_CTRL,
SAR_MEAS_WAIT2, SAR_START_FORCE, SAR_ATTEN1 and SAR_MEAS_START1, with the reset values
of ESP-IDF v4.4.7. Every other register of the block still reads zero and ignores
writes, without a record. ADC2, continuous (DMA) reads, the ULP, touch, hall and
temperature sensors are not modelled.

Voltages come from the lab script of patch 0013:

```text
A <time_ns> <gpio> <millivolts>
```

`gpio` is 32 to 39 and `millivolts` 0 to 3300. Live control uses a separate,
opt-in form described in patch 0032. A pin with an `A` line cannot have a `P`, `F` (as input) or `I` line; a
script that contradicts itself stops the start. When the voltage is applied, the event
stream gets the same line with the time of that moment. No reset changes a declared
voltage.

The code is the highest one whose voltage does not exceed the declared one, by
Espressif's characterisation of ADC1 with a reference of 1100 mV. The emulated eFuse
holds no calibration, so `esp_adc_cal` and Arduino's `analogReadMilliVolts` return the
declared voltage inside the range of the attenuation: up to 1039 mV at 0 dB, 1357 mV at
2.5 dB, 1877 mV at 6 dB and 3134 mV at 11 dB. Below 75, 78, 107 and 142 mV the code is
0, and these functions return that lower limit. This holds for 12-bit reads and for a
firmware built with Espressif's look-up table for 11 dB (`CONFIG_ADC_CAL_LUT_ENABLE`,
on by default). A narrower read loses its lower bits, and without the table the firmware
reports other values above 2462 mV, for example 3195 mV for 3000 mV. A real chip
deviates; its reference lies between 1000 and 1200 mV.

A conversion the model cannot answer completes with code 0, so that the firmware goes
on, and writes a `U` record of block `sens`. The converter delivers the inverted code, so
the register then holds 0 if the firmware has set SAR1_DATA_INV, as ESP-IDF does, and all
ones if not. The reasons are:

- the voltage of the pin is not known: none is declared yet, or the Hall sensor is
  powered, which adds its own voltage to GPIO36 and GPIO39 (once for each pin);
- not exactly one of the channels 0 to 7 is selected, the sample width differs from the
  output width, or the converter is stopped or forced off (once for each reason).

For this the patch also holds the two fields of RTC_IO_HALL_SENS in RTC IO, which read
zero before.

A declared voltage does not change the digital level of its pin: `GPIO_IN` reads what it
read before this patch.

The tests are in `tests/qtest/trace-esp32-sens-test.c`, under `/xtensa/trace/esp32/sens/`.

## Patch 0019: RMT memory written while a channel transmits

ESP-IDF's driver writes a channel's memory while the channel transmits whenever a frame fills
that memory, 64 items for each block, and the end-marker poke of patch 0012 does the same.
Before this patch the model reported those writes and stopped at the end of the channel's
memory. The patch models them, with the wraparound and the threshold interrupt, in
`hw/misc/esp32_rmt.c`.

Reading. The transmitter reads one 32-bit word when the previous one has been sent, and sends
its low entry, then its high entry (TRM 30.2.4). What a write does depends on where it lands:

| The write changes | The model | Record |
|---|---|---|
| a word that is read after the next one | sends the new value | none |
| the next word | sends the new value | `U`: the chip may have read it already |
| the entry still to come of the word being sent | sends the value it read | `U` |
| an entry already sent, or a word after the end of the transmission | changes nothing in this pass | none |

That the chip reads at most one word ahead is assumed. The driver stays far from that limit:
it replaces the half block that was just sent, 32 words before its turn. A write and a read at
the same virtual time take effect in the order the emulator runs them, which is the order of
the tap's records.

End markers follow from this. A transmission whose marker is removed in time goes on with the
words stored after it, and one that gets a new marker ends there.

Memory that was never written. The manual gives the memory no reset value, so the model keeps
track of the words written since the last reset of the block. When the transmitter reads
another one, the tap has `U <t_ns> rmt 1005 <offset>`, every pad routed to the channel reads
`X`, and no interrupt comes. Only a reset of the block ends that state; until then a start is
reported and ignored. The GPIO model takes an unknown level as a negative value on its
`matrix-level` input. A firmware's read of such a word is reported as well, `U <t_ns> rmt 1004
<offset>`: the firmware could act on the value, or write it back, and the word would count as
written. ESP-IDF's driver reads this memory only to receive.

Wraparound and threshold. With MEM_TX_WRAP_EN the first word of the channel's memory follows
the last one. TX_LIM counts 32-bit items: the threshold interrupt is raised when that many
have been sent, and again after as many more. The manual's register text counts "entries",
its word for the halves of an item. ESP-IDF counts items (v4.4.7, `driver/rmt.h`) or symbols
(v5.3.2, `rmt_ll.h`), and its refill works only with that unit; so does the refill in the
separate driver of Arduino-ESP32 1.0.6 (`esp32-hal-rmt.c`). The exact moment is assumed
and can be off by one item, which does not change what the pad shows while refills come in
time.

End of the memory. Without the wraparound, a transmitter that finds no marker reads an empty
memory. The error interrupt is raised and STATUS reads MEM_EMPTY, as documented. What the
output does then is not documented: the record of patch 0008 stays, and the pads read `X`.

End of a transmission. At the marker the state returns to idle, the output takes the idle level
and the end interrupt is raised, all at one virtual time. With IDLE_OUT_EN clear, the idle
level is the marker's. The manual ("defaults to end-mark 0") and ESP-IDF ("determined by EOF")
agree for a marker of level 0. A marker of level 1 is reported, and the pads read `X`.

Read-pointer reset. MEM_RD_RST resets the read address, and the manual says no more of it. The
model used to end a transmission at that write, with no end interrupt. Now the word being sent
is completed, and the first word of the memory is next. ESP-IDF v5.3.2 knows no immediate stop
for this chip either: its `rmt_tx_disable` puts a marker in the first word and waits for the end
event. So the pad does not return to idle when a firmware calls `rmt_tx_stop`, but when the word
being sent ends, up to 65534 ticks later. The write is reported where the chip may have read the
word that would have followed, and sending it would make a difference. A start after a completed
transmission, without a pointer reset, is reported as well: its position is uncertain by one word.

Evidence. The guest [`lab_rmt_stream`](../../../firmware/esp32_guest/lab_rmt_stream/README.md)
sends frames of 63 to 480 items on two channels with ESP-IDF's unmodified driver, and its
`run.py` compares every edge with a calculation made on the host. Its second build overruns a
stop word, refills too late and stops a frame in the middle, and must fail that comparison.

Limits. Receive mode, FIFO access, continuous transmission and carrier modulation are still
refused or reported, and so are changes of the divider, clock source, memory size, owner or
threshold limit during a transmission. Arduino-ESP32 1.0.6 sends more than 62 items with
continuous transmission, so its long frames are reported. In a networked run the host paces the
clock (`sleep=on`), and a refill can come too late for a long frame: that is reported too.
`models.json` states what follows if an assumption is wrong.

Tests. The cases are in `tests/qtest/trace-esp32-rmt-test.c`, under `/xtensa/trace/esp32/rmt/`, in
the groups `active`, `marker`, `unwritten`, `wrap`, `threshold`, `pointer`, `end` and
`idle/disabled-*`; in `esp32-faults-test.c`, `poke-rmt-end-marker-*`, `poke-rmt-idle-level-at-end`
and `rmt-end-marker-*`; and in `trace-esp32-gpio-test.c`, `matrix/unknown-level` and
`matrix/known-levels`. The patch also changes the cases of patches 0008 and 0012 that expected
the earlier behaviour; its message lists them.

## Patch 0020: chip enable and supply (`E` and `V` lines of the lab script)

Two lines of the lab script of patch 0013 describe the whole chip, so that a circuit
simulation can switch its power:

```text
E <time_ns> <0|1>   the chip enable, CHIP_PU; 1 from time 0 without a line
V <time_ns> <mv>    the supply on VDD3P3_RTC, 0 to 10000 mV, until the next line
```

They are not accepted on the live control stream. The event stream gets each line with the
time at which it was applied, 0 to 7 ns after its own time while a CPU runs. Lines of one
time are applied in the order of the script; when the supply collapses, write the `E` line
before the `V` line.

Low. The chip powers down (datasheet v5.3, section 2.5.3). The whole chip is reset with
cause POWERON, the RTC domain included, and is held there: no CPU executes, no watchdog
counts and no peripheral runs. Every pad's output is disabled, with the pull of the
datasheet's column "At Reset". The internal memories read zero afterwards. The flash keeps
its contents.

High. The chip boots from the beginning. The tap has one `R <t> f 1 1` record for the cycle,
at the fall, because that is when the pads change. The rise is in the event stream only.
`E 0 0` delays the first boot, and the initial block then shows the released pads.

Reported: an enable that is low for less than 50 µs, as `U <t> chip_pu 0 <ns>`, a change that the
flash may still be doing at the fall, and a use of the flash within 1.8 ms after the rise (both in
patch 0021). The datasheet asks for 50 µs to reset the
chip, and for 50 µs before the first rise for the supply to settle (table 2-4, tRST and tSTBL), so
the time counts from the start of the run too.
A scheduled fault that is due while the enable is low fails the run.

An edge of the enable comes from the lab's own timer, with no CPU in the middle of an
instruction. A reset that was requested before it, and not applied yet, is covered by it.

The tests are in `tests/qtest/trace-esp32-power-test.c`, under
`/xtensa/trace/esp32/power/`. `reset-loop.py` shows that no CPU executes while the enable is
low, and that each rise boots.

## Patch 0021: the brown-out detector

The detector compares the supply of the `V` lines with its level. Its output is the detect
bit of BROWN_OUT, high while the supply is lower. It follows the supply in both directions
(TRM v5.9, 9.3.5), and each change gives a line in the event stream:

```text
B <time_ns> <0|1> <threshold code>
```

The codes 0 to 7 select 2.43, 2.48, 2.58, 2.62, 2.67, 2.70, 2.77 and 2.80 V (Register 9.39).
These are nominal levels, and a chip's own is up to 50 mV off. To cover every chip, run the
script again with its voltages 50 mV lower and 50 mV higher. Without a `V` line there is no
supply to compare, and only the fault action `brownout` trips the detector.

| Setting | While the output is high | Basis |
|---|---|---|
| always | the raw interrupt bit is set; a clear lasts only once the supply is back | assumed, from boards that restart in a loop on a low battery |
| `RST_ENA` | after RST_WAIT cycles of the slow clock (6.82 ms for `0x3ff`), a reset of the whole chip: `R <t> f 15 15` | documented; the clock is assumed |
| `CLOSE_FLASH_ENA` | one suspend command to the flash, as the output goes high | documented |
| `PD_RF_ENA` | the WiFi sends and receives nothing | documented |

The suspend command. The register's name, and ESP-IDF v4.4.7, speak of closing the flash or of
taking its power. The TRM says since v4.1 that the bit "sends suspend command to flash", and
ESP-IDF v5.5 renamed its function to match. A flash that is not writing ignores the command
(GD25Q32C datasheet, 7.29). One that is writing stops, which gives a `spi_flash` record
([below](#the-commands-of-the-flash)).

The flash's supply. ESP-IDF's handler lies in the flash, and the flash is specified from 2.7 to
3.6 V (GD25Q32C). The levels 0 to 5 trip only below that. The flash also has to start up: it takes
no command for 1.8 ms from when its supply reaches 2.7 V (tVSL, section 8.1 there). It starts up:

- when it gets its power. The chip feeds it (VDD_SDIO), so that is at the start of a run, at a rise
  of the enable, and at a power-on reset by the fault action `reset=poweron`. The other resets
  leave the flash its power.
- when the supply comes back from below 2.5 V, where the flash may have stopped (VWI).

The model answers as if the flash always worked. It reports the first use of the flash while its
supply is out of the range or while it starts up:

```text
U <time_ns> flash_supply <0 for a cache, 1 for a command> <mv>
```

The voltage is the declared one, 0 without a `V` line. The next use is reported when the supply
leaves the range again, and after every reset that restarts the PRO CPU, because its start-up code
reads the flash. A reset of the APP CPU alone starts nothing new.

A use is a command of the flash's controller, a read of code or data through a cache, or a read of
the flash that fills a cache, also when the supply is back before anyone reads the cache. The model
does not tell hits from misses, and it fills a whole cache when that is switched on, unmasked or
flushed. So it may report a read that the chip does not make. Until the first use, reads through the
caches come to the model instead of to the memory behind them (`esp32_dport_watch_flash`), and a
fill announces itself (`esp32_cache_data_sync`).

Once the flash has started up, a supply that stays between 2.7 and 3.6 V gives no `flash_supply`
record, and nor does a dip in which nothing uses the flash. An ordinary start has none: the ROM's
first command to the flash comes 300.1 ms after the power. The three eFuse reads take 300 ms of
these (see [patch 0024](#patch-0024-rmt-transmissions-follow-the-apb-clock)). With reads below
0.56 ms every start would have the record.

So a brown-out that `V` lines describe fails the `modelled` check, unless a level above 2.7 V trips
and the supply stays there too. The fault action `brownout` (A8) declares no voltage and has no
such record. It shows what the firmware does when the detector trips, and nothing about the flash.

After a dip. Whether the radio works again without a new set-up is not documented. It stays
silent, and the first frame it loses gives `U <t> wifi <d20 sent, 88 received> <frame type>`.
A reset of the WiFi MAC, which every restart makes, ends that.

Also reported, because no reference says what the chip does: a supply that is back before
RST_WAIT is over and a RST_WAIT below 2 (`U <t> rtc_cntl d4 <register>`), and a chip that is on
outside 2.3 to 3.6 V (`U <t> supply 0 <mv>`).

A supply that stays low restarts the chip again and again with ESP-IDF's handler: the start-up
code enables the interrupt, and it comes at once. Boards on a weak supply do the same.

The guest [`lab_brownout`](../../../firmware/esp32_guest/lab_brownout/README.md) shows all of
this with ESP-IDF's unmodified handler and drivers. The tests are in
`tests/qtest/trace-esp32-brownout-test.c`, under `/xtensa/trace/esp32/brownout/`, and in
`esp32-faults-test.c`: `brownout-idf-detector-is-modelled`, `brownout-reset-after-the-wait`,
`brownout-ends-with-a-restart` and `brownout-wait-ends-with-a-restart`. The patch replaces the
cases of patch 0011 that expected a latched detect bit, a refused reset and unmodelled effects; its
message says why.

### The commands of the flash

The emulated flash is QEMU's `m25p80`, part `gd25q32`, for an image of 4 MB. It answers at
once and at every supply. A record marks the moment from which a real one may hold something else,
or answer in another way:

```text
U <time_ns> spi_flash <opcode> <longest time in µs that a change may still take, 0 if none began>
```

It has one of three reasons:

1. In doubt: a command that does not only read comes while the flash is out of its range or starts
   up. Nobody knows what the chip makes of it, or what it missed before.
2. Cut: a change may still have been running when the supply left the range, when the chip lost its
   power, when the detector suspended the flash, or when the guest reset the flash (66, 99). The
   record has the opcode of the change.
3. Not like the chip: a command comes that the emulated flash does not carry out like the chip, or
   may not. This holds at every supply.

The doubt lasts to the end of the run, over every reset. The GigaDevice GD25Q32C has 41 commands
(datasheet rev. 4.1, table 2, in its order here). Each is in one of three groups:

- **reads**: it only reads, and gives no record.
- **followed**: the emulated flash does what the chip does. Only the reasons 1 and 2 give a record.
- **not followed**: it gives a record every time. So does every opcode that the chip does not have,
  such as B7.

The first two groups hold for the form in the table. A read with other mode bits, a followed command
with more bytes, and one that sets other bits count as not followed.

The table has been compared with this one part only. For images of 2, 8 and 16 MB QEMU takes a
`w25x16`, a `gd25q64` and an `is25lp128`. The table judges their commands too, but no write with 01
or 31, since other chips keep quad enable elsewhere. So a missing record proves nothing there.

| Opcode | Command | Form after the opcode | Group | Reason, and what is different |
|---|---|---|---|---|
| 06 | Write Enable | nothing | followed | |
| 04 | Write Disable | nothing | followed | |
| 50 | Write Enable for Volatile Status Register | nothing | not followed | QEMU's flash does not have it |
| 05 | Read Status Register-1 | read | reads | never shows a busy flash |
| 35 | Read Status Register-2 | read | reads | only quad enable, and 00 from the second byte on, where the chip repeats the first |
| 15 | Read Status Register-3 | read | reads | 00; the chip's default is 20, for the drive strength |
| 01 | Write Status Register-1 | 1 byte, S7 to S2 are 0 | followed | up to 30 ms. With these bits the chip protects its memory. The emulated flash does not do that like the chip, nor show all of them. |
| 31 | Write Status Register-2 | 1 byte, S14 to S11 and S8 are 0 | followed | up to 30 ms. S9 is quad enable. With the bits that have to be 0 the chip locks registers or turns the protection around. |
| 11 | Write Status Register-3 | 1 byte | not followed | QEMU's flash does not have it |
| 03 | Read Data | 3 address, read | reads | |
| 0B | Fast Read | 3 address, 1 dummy, read | reads | |
| 3B | Dual Output Fast Read | 3 address, 1 dummy, read | reads | |
| BB | Dual I/O Fast Read | 3 address, 1 mode (M5-4 are not 1, 0), read | reads | with 1, 0 the chip takes the next transaction without an opcode (continuous read mode, 7.10) |
| 6B | Quad Output Fast Read | 3 address, 1 dummy, read | reads | works without quad enable too |
| EB | Quad I/O Fast Read | 3 address, 1 mode (M5-4 are not 1, 0), 2 dummy, read | reads | as BB (7.11); works without quad enable too |
| E7 | Quad I/O Word Fast Read | 3 address, 1 mode, 1 dummy, read | not followed | QEMU's flash does not have it, and it has the same mode bits |
| 02 | Page Program | 3 address, 1 to 256 of data | followed | up to 2.4 ms. Of more data the chip keeps the last 256 bytes (7.14). The controller sends 64 at most, [see below](#the-registers-of-the-flashs-controller). |
| 32 | Quad Page Program | 3 address, 1 or more of data | not followed | needs quad enable and the data on four lines; the emulator does not see lines, and carries it out. Its record has no time of its own. |
| F2 | Fast Page Program | 3 address, 1 or more of data | not followed | QEMU's flash does not have it |
| 20 | Sector Erase, 4 KB | 3 address | followed | up to 0.3 s |
| 52 | Block Erase, 32 KB | 3 address | followed | up to 1.6 s |
| D8 | Block Erase, 64 KB | 3 address | followed | up to 2 s |
| C7 | Chip Erase | nothing | followed | up to 30 s |
| 60 | Chip Erase | nothing | followed | up to 30 s |
| 66 | Enable Reset | nothing | followed | |
| 99 | Reset | nothing | followed | after 66 it can cut a change |
| 77 | Set Burst with Wrap | 3 dummy, 1 of wrap bits | not followed | QEMU's flash does not have it |
| 75 | Program/Erase Suspend | nothing | not followed | the emulated flash is never busy |
| 7A | Program/Erase Resume | nothing | not followed | as 75 |
| AB | Release from Deep Power-Down, Read Device ID | nothing, or 3 dummy, read | followed | the identifier reads 00; the chip's is 15 |
| B9 | Deep Power-Down | nothing | not followed | the emulated flash goes on working |
| 90 | Read Manufacturer/Device ID | 3 address, read | reads | 00; the chip answers C8 15 |
| 92 | the same by Dual I/O | 3 address, 1 mode, read | not followed | has mode bits like BB (note 10 of the table there) |
| 94 | the same by Quad I/O | 3 address, 1 mode, dummies, read | not followed | has mode bits like EB (the same note) |
| 9F | Read Identification | read | reads | C8 40 16, then 00 |
| 4B | Read Unique ID | 3 address, 1 dummy, read | reads | 00 |
| A3 | High Performance Mode | 3 dummy | not followed | QEMU's flash does not have it |
| 5A | Read Serial Flash Discoverable Parameter | 3 address, 1 dummy, read | reads | 00 |
| 44 | Erase Security Registers | 3 address | not followed | QEMU's flash does not have them |
| 42 | Program Security Registers | 3 address, 1 or more of data | not followed | as 44 |
| 48 | Read Security Registers | 3 address, 1 dummy, read | reads | 00 |

The guests of this repository send nothing that is not followed, and nor do the start-up code in ROM
and ESP-IDF v4.4.7 for this chip, with one exception. `esp_rom_spiflash_unlock` writes two bytes with
01, since it sets SPI_WRSR_2B in the controller. Only `esp_rom_spiflash_erase_area` calls it, and
ESP-IDF itself uses neither. It has code for 77, B9 and others, but only for other chips.

The times are the longest that the datasheet gives, and only followed commands have one. They add
up, since the guest does not wait, and stop at the largest 32-bit value. Only the time ends the doubt
about a change: a guest that read the status register need not have waited. The flash tells of a
command when it is deselected, with the bytes as it got them, so it does not matter which part of a
transaction carried them.

What no record tells of:

- The emulated flash is never busy. A guest that does not wait for the end of a change is not found,
  and a command that a busy chip ignores is carried out.
- It keeps write enable after a change, where the chip clears it. So a guest that forgets a write
  enable is not found. It is also why ESP-IDF's bootloader writes the status register at the first
  restart after a change.
- Every reset of the ESP32 but a CPU reset also resets the emulated flash. A real one keeps quad
  enable, and also write enable as long as it has power. Here both are off then. So a guest with
  quad reads sets quad enable again as it starts: four more commands (05, 35, 06, 31), after which
  its pads change 5 to 20 µs later, in one case by a tick of FreeRTOS (1 ms). ESP-IDF's brown-out
  handler resets only the CPUs, and there nothing differs.
- Some reads have another answer than on the chip. The table says which.
- It gets whole bytes from the model of the controller (`hw/ssi/esp32_spi.c`). That one rounds the
  length of a phase up, where the chip refuses a command that does not end with a whole byte. It
  sends the opcode also with SPI_USR_COMMAND at 0 if its length is set, and it raises the select
  after every transaction, also with SPI_CS_KEEP_ACTIVE. The number of lines, the order of the bits
  and the clock are not checked. A mode byte that the guest leaves to the dummy phase is 00. If one
  transaction both sends and receives data, the received data can be wrong.

Patch 0021 also changes QEMU's flash itself where the datasheet leaves no doubt. It takes one
command each time it is selected. An erase takes the whole sector or block around its address (7.17
to 7.19). A write of the status register without data does nothing (7.5). These three hold for every
chip of QEMU's model. A program that goes beyond the end of its page goes on at the start of the
page (7.14), and quad enable outlasts the flash's own reset (7.34 and section 6): these two hold for
GigaDevice chips only.

A start in a dip has `spi_flash` records for `ab`, from the ROM, and `4`, a write disable, and the
first one after a change also for `6`, `1` and `4`. The decoder of `tracecad` refuses a tap with
more than 1024 `U` records, so a run with more of them in a dip fails.

#### The registers of the flash's controller

SPI1 has 4 bytes of registers for an address in the model, and 64 for data. A guest can ask for a
longer phase, with its own transactions as with the controller's commands. The model cuts it there
and says so:

```text
U <time_ns> spi1 <20 for an address, 28 for data sent, 2c for data received> <bytes asked for>
```

The offset is that of the register which sets the length: SPI_USER1, SPI_MOSI_DLEN, SPI_MISO_DLEN. A
program by the controller's own command counts as data sent too, though the top byte of SPI_ADDR sets
its length. If a dummy phase follows a cut address, the flash gets 00 for what is missing.

The manual allows 64 bytes in one burst without DMA (TRM v5.9, 20.3). "If the data length is over 64
bytes, the extra part will be written from SPI_W0_REG", it says of received data (20.3.4). The rest
of a longer address comes from SPI_SLV_WR_STATUS_REG (register 20.13). Nobody has checked here in
which order a chip does that, so the model does not imitate it. Before patch 0021 it sent what lay
behind the registers in the memory of the host, and wrote a longer answer there.

The other controllers have the same limit without a record. They have no device in the lab, and with
DMA, which the model does not have, a longer phase is ordinary there. Before patch 0021, 4 KB on SPI2
ended the emulator with a segmentation fault.

## Patches 0022 and 0023: the same records at every run

QEMU runs both CPUs in one host thread and counts their instructions as time. Two of its
rules made the records of one script differ, between runs and when a script got one more event:

- The time to the next timer was divided among the CPUs. A timer in the future therefore
  decided how two busy CPUs interleave now: one more `V` line, without any effect, moved an
  earlier record by 18 ms. An interrupt from one CPU to the other also waited for the end of
  that slice.
- When every CPU is idle the clock steps to the next timer. It could do so before the last
  instructions were counted, and the timer then came that much late, 976 ns in one case.

With patch 0022 the CPUs take turns on the virtual clock itself: slot n of 10 µs belongs to CPU
n modulo 2, an idle CPU leaves its slot to the other one, and waking the other CPU ends the
slot. With patch 0023 the clock steps only when every instruction is counted. A circuit
simulation can now add events to a script and run it again, and the past stays as it was.

Every guest boots faster than on older images, because a CPU that waits for the other one is
served at once: 346 ms to the `setup()` of the diagnostic guest instead of 801 ms. Times recorded
on older images do not carry over. `reset-loop.py` keeps both CPUs busy and checks that one more
event moves no record.

This holds for what was tried: the ESP32 guests of this project, one instruction in 8 ns and
`sleep=off` (120 runs of one script, six at a time, and 44 scripts with a later event). A networked
run follows the clock of the host (`sleep=on`), and its records come at other times in each run.
Record and replay keep the schedule of QEMU, and no other machine was tried.

A boot repeats an earlier one to the nanosecond when the flash holds the same and the two rises
of the enable are a multiple of 20 µs apart, one turn of each CPU. With another distance it has
the same records, but some come up to 0.3 ms earlier or later (7 distances, two guests), because
the CPUs meet their turns elsewhere. The first boot of an Arduino guest marks the application as
valid and formats NVS, so the second differs from it, by up to 20 µs, and the third equals the
second.

## Patch 0024: RMT transmissions follow the APB clock

A channel that runs on the APB clock counts that clock (TRM 30.2.3), and the APB clock drops
from 80 to 40 MHz while the crystal clocks the CPU (table 7.2-4). ESP-IDF does that at every
restart and leaves the RMT running, so a pulse that is being sent goes on more slowly until the
bootloader selects the PLL again. Before this patch the channel kept its first clock, and the
change was reported with tag `1000`. Now the cycles before the change are counted, and the rest
of the pulse is timed at the new frequency. A channel on REF_TICK keeps its timing, because its
divider is set for each clock source.

A relay pulse that a brown-out interrupts therefore does not stop at the restart. It ends in one
of two ways:

- By itself, later than programmed by half of the time at 40 MHz. That time is the ROM's part of
  the start, 301 ms in the emulator, where each of the ROM's three eFuse reads takes 100 ms. Boot
  logs of boards show the bootloader's first line 28 to 60 ms after the reset, which makes 14 to
  30 ms.
- Cut by ESP-IDF's start-up code. At every start, before the application's own code, it switches
  off the clock of the RMT and resets the block (`esp_perip_clk_init` in ESP-IDF v4.4.7,
  `components/esp_system/port/soc/esp32/clk.c`). The tap then has `U <t> rmt 1001` and
  `U <t> rmt 1002`.

So the result of fault case A8, a brown-out half way through a 250 ms relay pulse, depends on how
long the start takes. **A8 passes only because the emulator starts slowly. With the two faster
starts of this table it fails `modelled`:**

| eFuse read | Emulator | RMT reset, after the restart | First closure of GPIO25 | A8 |
|---|---|---|---|---|
| 100 ms | as shipped | 335 ms | 374.978 ms, ends by itself | passes |
| 10 ms | modified build | 65 ms | 189.899 ms, cut | fails `modelled`: `U rmt 1001`, `U rmt 1002` |
| 1 ms | modified build | 38 ms | 162.899 ms, cut | fails `modelled`: the same two records |

The 335 ms are calculated from the rows below, because the reset of an idle block leaves no
record. All three rows are from patches 0001 to 0026 as of 24 December 2026, with three equal runs
of A8 each. The modified emulators were built as described below.

The emulator keeps the 100 ms, although the comment in its source says 10 ms, because the total is
what counts here. The application's first output comes 347 ms after the reset, and 77 ms with
reads of 10 ms. The one measured start at hand took 326 ms from the reset pin to the first output
of a small program ([source](https://oit.cloud/posts/2020-02-13-esp32-startup-time)). On a board
the rest of such a pulse takes 139 to 155 ms from the restart, so that start speaks for a pulse
that ends by itself after 264 to 280 ms. Only a measurement on the board settles it.

To repeat the check, build the emulator with another read time. It is `interval_ns` in
`esp32_efuse_op_timer_start`, in `hw/nvram/esp32_efuse.c` of the pinned base, and no patch of the
series changes it.

1. In a copy of `docker/Dockerfile`, add this line below the one that runs `apply-series.sh`:

   ```dockerfile
   RUN sed -i 's/interval_ns = 100000000;/interval_ns = 10000000;/' hw/nvram/esp32_efuse.c
   ```

2. Build the copy from the repository root:

   ```sh
   docker build -f <copy> --target emulator -t trace-emulator:efuse-10ms .
   ```

3. Run the [fault command](../../../docs/esp32-lab.md#the-fault-command) with
   `--image trace-emulator:efuse-10ms --case A8`. Its blockers then name
   `Scenario A8 check modelled is fail.`

The record of such a run is not evidence. It names the shipped patch series, although its binary
is another one.

The tests are `apb-changes-while-active`, `apb-change-in-mid-cycle` and `apb-change-and-ref-tick`
in `tests/qtest/trace-esp32-rmt-test.c`, under `/xtensa/trace/esp32/rmt/`. They replace
`apb-change-active`, which expected the report.

## Patches 0025 and 0026: a runaway CPU does not stop the emulator

The fault action `reset=mwdt0-cpu` resets the PRO CPU alone, and the APP CPU goes on with its
program. The ROM then loads the bootloader over a part of that program, and the bootloader
switches off the flash cache of the APP CPU too (`bootloader_reset_mmu` in ESP-IDF v4.4.7). From
there on the APP CPU executes what the memory holds. Its exceptions nest, and its stack runs down
through the RAM and into the peripheral registers. Two defects of the base ended such a run:

- A store to a word with a data watchpoint, while debug exceptions were masked, was made again
  without end, and the virtual clock stood still. ESP-IDF sets such a watchpoint at the end of each
  task's stack. These exceptions are disabled at that interrupt level (Xtensa ISA Reference
  Manual, 4.7.6.4), so the store now goes on.
- A store to the random number register crashed the emulator. The register is read-only (TRM
  register 18.1), so the store is ignored.

The run now ends, and the tap shows what the runaway CPU did: `U` records for the writes that the
model does not implement, and pads that read `X`. The program `watch` of `reset-loop.py` tests
the first patch, and `esp32/rng/write-is-ignored` in `tests/qtest/esp-machine-test.c` the second.

A few writes can still stop the emulator, and no scenario makes them: a start of the AES unit
before its mode is set, a start of the RSA unit in a mode that does not exist, and a prescaler of
zero for a timer group's watchdog. Such a run ends with an error or at its time limit. It does
not pass.

## Patch 0027: the virtual time in a file, and long lab runs

A program outside QEMU can follow a run with the `lab-clock` property of the GPIO block:

```text
-global driver=esp32.gpio,property=lab-clock,value=<file>
```

QEMU creates the file, 8 bytes, and keeps the virtual time in it: nanoseconds, little-endian,
replaced in one step. The value never falls. It starts at 0, never exceeds `trace-end-ns`, and is
equal to it when the run has ended there. QEMU does not start if it cannot create the file.

What a reader may rely on: when the file shows T, every line of the tap and of the lab's event
stream with a time before T, and all serial output from before T, is already in its file. So read
the clock first, then the files. A line with exactly the time T can still follow.

The time is stored where the CPUs change turns, 10 µs apart at most while both have work, where the
clock skips idle time, and after each line of the tap and the event stream. While only one CPU has
work its turn lasts until the next timer, usually the 1 ms tick of FreeRTOS. No timer is added, so
the file does not change what the guest does. A run without `-icount` stores the time only with
the lines.

With `sleep=on` the emulator waits in real time while both CPUs are idle. With `lab-clock` it
waits in steps of 50 ms, so that the time goes on.

These limits hold only without `lab-clock`:

| | without | with |
|---|---|---|
| `trace-end-ns` | 900 s | 2^53 - 1 ns, about 104 days |
| times and delays in the lab script | 60 s | 2^53 - 1 ns |
| lines of the event stream | 10,001 | none |
| edges that wait for their time | 10,000 | the memory of the host |

The times in `trace-faults` stay at 900 s at most in both cases.

The tests are in `tests/qtest/esp32-lab-clock-test.c`, under `/esp32/lab-clock/`.

## Patch 0031: no time skip while a timer is being served

This patch changes QEMU's timers and its instruction-counting clock (`util/qemu-timer.c`,
`accel/tcg/icount-common.c`), not an ESP32 device. QEMU takes a timer out of its list before it
calls the timer's function. With `-icount sleep=off` and every CPU idle, arming another timer in that
function skipped the clock to the first timer still in the list, although the function had not yet
armed its own timer again.

A UART burst of the lab script showed it. Each byte (`U` line) arms the receive timeout of UART0, and
only then does the script's timer get the time of the next byte. If the CPUs slept and no other
timer came first, the clock skipped to the end of the timeout, and the bytes in between came late
together. In the program `burst` of `reset-loop.py`, which sends 21 bytes at 115200 baud with a
timeout of 48 bit times, 20 of the bytes came 69 to 1649 us late.

With the patch the clock waits until every due timer of `QEMU_CLOCK_VIRTUAL` has been served, also
when one of their functions serves timers itself, and then skips to the first timer that is left.
Two cases keep the old order: record and replay, whose logs hold the skips, and timers that an
iothread serves without QEMU's global lock. The lab uses neither.
There is a third limit: a virtual-timer callback that itself waits in a nested event loop for a
*later* virtual timer no longer triggers a clock skip until it returns, so with `sleep=off` and
every CPU idle that wait would stall; the ESP32 lab has no such callback.

Test. The qtests move the clock themselves and do not see this. `burst` checks that each byte arrives
at most 7 ns after its time. Without the patch it fails.

## Model rules

`tools/esp32/qemu/models.json` lists each model with its rules, and each rule
has an identifier, a basis, a reference and a text. An evidence record carries each
model's name and version, and each rule's identifier and basis. The reference and
text are read from the file.

In this series the basis is one of two values. `documented` means the vendor manual, or an
ESP-IDF file at tag v4.4.7, states the rule. `assumed` means the project chose it;
its text says what follows if the choice is wrong. The schema's third value,
`observed-on-silicon`, is used by no rule, because nothing in this project has
been measured on silicon. Rules about the
emulator's own timing, such as the virtual-time bound, are `assumed`, because their
basis is the emulator and not the chip.

## Patch 0032: Live ADC1 voltages on lab-control

Live voltage updates are disabled by default. Enable them with
`-global driver=esp32.gpio,property=lab-live-analog,value=on`; the `lab-control`
stream then accepts `A <gpio> <millivolts>` lines for GPIO32–39 and voltages
from 0 to 3300 mV. Each update applies at the current virtual time and emits
`A <time_ns> <gpio> <millivolts>` to `lab-events`. A pin may be seeded by
scripted analog lines, but cannot also have a pull, digital script or feedback
source. Live digital input is likewise rejected on an analog pin.

The ADC1 model remains an approximation, not a measurement of hardware.

## Licensing and source

QEMU is distributed under GPL-2.0 (and contains components under other
licences); its source archive contains the authoritative licence notices and
the image contains QEMU's `COPYING` texts under
`/usr/local/share/licenses/qemu`. Patches in this directory are
GPL-2.0-or-later, not covered by this repository's MIT
licence. Debian runtime libraries have their own licences; their source and
licence information is available from the pinned Debian snapshot.

This image is built locally and is not cleared for redistribution. The
redistribution terms of the ESP32 ROM files are not established. A publisher
would need to provide the corresponding source bundle, including these build
files and the fetched archives, and the Debian source packages for bundled
libraries; they would also need established ROM redistribution terms or a
user-supplied ROM path. Installed package versions are recorded in
`/usr/local/share/qemu-packages.txt`.
