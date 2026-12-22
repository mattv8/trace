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
behaviour, relay pulses or physical hardware behaviour. This base has no RMT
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
power-on, the machine writes `trace-end-ns reached N` and a newline to standard
error, then requests an orderly shutdown. The exit status is 0. If the line cannot
be written, the status is 1, so status 0 implies the line was written. Without the
property there is no timer and no output.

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
