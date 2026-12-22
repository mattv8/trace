# ESP32 QEMU

This image builds the Espressif QEMU fork at commit
`fe9e6cc460eef0358d409614ceeebf67bf96846c`, the head of unmerged
[Espressif PR 214](https://github.com/espressif/qemu/pull/214). The archive is
addressed by commit, not a moving branch or PR ref, but the fork and its
unmerged commit could still disappear. `source.lock` records the source and
Meson subproject URLs, commits and SHA-256 hashes. The Debian base image is
digest-pinned and packages come from the 2026-12-01 Debian snapshot.
Only the classic `esp32` machine is supported by this image, even if other
machines appear in QEMU's machine list.

The S1a scratch investigation booted unmodified firmware with 4, 8 and 16 MiB
flash, both cores and watchdogs enabled, through `net::begin()` and eight
`loop()` entries. It did not establish determinism, networking, peripheral
behaviour, relay pulses or physical hardware behaviour. The pinned base has no RMT
or IO_MUX model. An emulation result is not hardware evidence.

## Build and run

```sh
docker build -t trace-esp32-qemu:local tools/esp32/qemu
docker build --target test -t trace-esp32-qemu:test tools/esp32/qemu
docker run --rm --network none trace-esp32-qemu:local qemu-system-xtensa --version
docker run --rm --network none trace-esp32-qemu:local timeout 2 qemu-system-xtensa -machine esp32 -display none -serial none -monitor none
```

The startup smoke check exits with status 124 when the machine remains running
until the timeout.

The runtime base installs packages from the snapshot, and the source stage
downloads and verifies inputs. All subsequent build and test commands use
BuildKit `RUN --network=none`; the runtime can be run
with `--network none`. `qtests.txt` lists the qtests that the test stage builds
and runs, one name per line; a failing qtest fails the build. `unittests.txt`
lists the QEMU unit tests the test stage builds with `ninja` and runs with the
build's own `meson test`, one name per line, in the same format. The file is
optional: a missing or empty `unittests.txt` runs no unit tests.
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
(`hw/net/esp_wifi_ap.c`, `hw/net/esp_wifi_wpa.c`). The passphrase is read from a
file named by the `passphrase-file` property of `esp32_wifi`: 8 to 63 printable
ASCII characters, with one trailing newline allowed. The property is the only
switch. Unset, the access point is open and the beacon and probe response bytes
are unchanged. A malformed file is a start-up error (exit status 1). Pass the
passphrase as a file, never on the command line.

What is real on both sides: the four-way handshake, with the checks the model
makes. The PMK is PBKDF2-HMAC-SHA1 of the passphrase and SSID (4096 iterations,
256 bits); the PTK is PRF-384; the EAPOL-Key MIC is HMAC-SHA1 truncated to 16
bytes; the group key is wrapped with RFC 3394. Message 2 must match the replay
counter of message 1, carry a valid MIC and carry an RSN element whose version,
group cipher, pairwise suite and AKM suite match the advertised one; capabilities
are not compared. Message 4 must match the replay counter of message 3 and carry
a valid MIC. The Error, Request and Encrypted key-info bits must be clear in both.
Message 4 is accepted only after message 3 was sent, and only with keys derived
for that session. The ANonce and group key are drawn fresh at each association
from the emulator's guest random source. Every received frame is bounds-checked
before it is read.

What is substituted: frame protection. The MAC hardware would encrypt and decrypt
data frames with CCMP; this model does not run CCMP. Access-point-to-station data
carries a CCMP header with an incrementing packet number and an all-zero MIC.
Station-to-access-point data is decapsulated without a MIC check. The model's
two ends are both this model, so the join does not exercise a real cipher. Each
substitution is marked SUBSTITUTED in the code.

It is based on the base's crypto library, which supplies every primitive, and on
the firmware's observed handshake. The firmware sends message 2 with Key Length
0, where CCMP's length is 16. The parser does not check that field, and the
EAPOL-Key MIC covers it.

Not reproducible by seed: the ANonce and group key come from the emulator's guest
random source. They were observed to differ between runs with the same `-seed`,
so a same-seed repeat is not an acceptance check.

Simplifications: a single station (a second station that authenticates takes over
the association); no rekeying and no group-key handshake; no PMF, TKIP or WPA3;
no fragmentation, A-MSDU or power save. Unprotected null-function frames from the
station are dropped. There is no message 3 retransmit timer, so a lost message 4 is
recovered only when the station repeats message 2. Re-association and
deauthentication reset the session and remove the old session's EAPOL frames from
the transmit queue. Key material is wiped at device reset and when the device
object is finalised.

Two unit tests run in the test stage through `meson test`: `test-esp32-wifi-wpa`
(known-answer and malformed-input tests of the primitives) and
`test-esp32-wifi-ap-wpa` (device-level tests of the handlers, including the
open-default and WPA2 beacon and probe response bytes).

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
stays `X` until the firmware sets its pull-down. Function 0 reads `X` with source `iomux0`,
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
0004. The tap writes one line per record, in the format below, with times in virtual
nanoseconds. Attach it with:

```
-chardev file,id=tap,path=<tap-file> -global driver=esp32.gpio,property=tap,value=tap
```

Without the chardev, nothing is written and the machine behaves as before. The
first line is `trace-tap 1`. The records are:

```
P <t_ns> <gpio> <H|L|Z|X> <N|U|D|X> <source> <p|c>
W <t_ns> <gpio> <out|enable|out_sel|pin|iomux|rtcio|rmt>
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
reset has mask `7`, a system reset mask `f`, and a CPU reset mask `1` or `2`. The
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
identifies the action. The tap writes these records when a caller asks it to. No
caller in this series schedules a fault; the fault device that makes the calls is
not in this series yet.

`W` is written for every guest write that configures a pad, including a write of
the same value, and it is written before the write's `U` check. The writes that give
`W` are: a write to the GPIO output or enable registers (a whole-register write
addresses every pad of the bank; a set or clear register addresses the bits written
as 1; a narrow write addresses only the pads of its byte lanes); a write to PIN or
FUNCn_OUT_SEL (`pin`, `out_sel`); a write to an IO_MUX pad register (`iomux`); a
write to an RTC IO pad register (`rtcio`, for the pad that register serves); a
write to an RTC GPIO pin register (`rtcio`, for the GPIO of its RTC channel), or to
TOUCH_PAD8 or TOUCH_PAD9 (`rtcio`, for GPIO 33 or 32); and a write to DIG_PAD_HOLD
(`rtcio`, for each pad whose hold bit the write addresses). No `W` is written for
IO_MUX_PIN_CTRL, the matrix input select registers, or the sleep fields.

`rmt` records come from a call to the signal-configuration function, for each pad
whose matrix selector names the signal and whose selector bits are all known. The
record is a conservative audit: it does not show that the signal reached the pad.
The test-only property makes that call here; no device in this series makes it.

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
  lane it addresses.
- DIG_ISO (offset 0x88): a write that sets DG_PAD_FORCE_ISO (bit 13),
  DG_PAD_FORCE_HOLD (bit 15) or DG_PAD_AUTOHOLD_EN (bit 11), in a byte lane it
  addresses.
- RTC_CNTL_STATE0 (offset 0x18): a write that sets SLEEP_EN (bit 31), in a byte lane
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
the caller supplies. It has no effect at or after the bound or on a sealed tap. No
caller in this series makes this call yet: the fault device that will make it is
not in this series.

The `trace-test` property is for the qtests only. Outside the qtest accelerator it
is refused at start-up with `trace-test is only for qtest`, and the emulator does
not start. Its arguments are parsed exactly: a signal is 0 to 255, and a fault
index is 0 to 255.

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
