# Release image tools

The release image runs as UID/GID 10001. `/data` is its writable application
directory; the image contains no user firmware, credentials, or Docker client
or socket. Native emulators execute trusted inputs only and are not a security
sandbox. Run the worker and the emulator without networking and with resource limits.

Tools on `PATH` include `tracecad`, `kicad-cli`, `ngspice`
(`/opt/ngspice/bin/ngspice`), `node`, `c++`,
`renode` (`/opt/renode/renode`), and the patched QEMU
`/opt/qemu/bin/qemu-system-xtensa`. The patched QEMU provides the `esp32` and
`esp32s3` machines; its ROM files are in `/opt/qemu/share/qemu`. It replaces
Espressif's stock build, which the image no longer contains. The MCU Node
adapters are under `/app/tools/mcu`, the native Renode adapter is
`/app/tools/renode/adapter.py`, and the local RMT host harness is
`/app/firmware/rmt_host`. The harness needs separately supplied trusted firmware
source; it is not included in the image.

The `emulator` containers of `docker-compose.yml` run this same image with
`python -m tracecad.firmware.emulator_service`. `TRACE_EMULATORS` in `.env` says how many
there are; Compose passes it to `firmware-worker` too. Each one has a single run at a time and keeps
the files of that run in a `tmpfs` of its own container, which `TRACE_EMULATOR_FILES` names.
`firmware-worker` reads and writes them through open file descriptors that the emulator hands over.
`TRACE_EMULATOR_DIR` is the folder with the sockets between them. All emulators share it
and mount it read-only.
[Hosting](../docs/hosting.md#what-works-at-the-same-time) says which emulator takes which runs.

QEMU and kisi run in there without the right to open a socket. If the computer can't
enforce that, the emulator doesn't start. The exception is the amd64 image
[on an ARM computer](../docs/hosting.md#arm-computers): there the emulator starts, but only
waits and runs nothing.

One of the emulators also runs kisi, which calculates the impedance
of traces, differential pairs and crosstalk. `firmware-worker` hands over two copies of the
board, the layer stack and the net names and asks for one
calculation; `tracecad/firmware/kisi.py` holds its limits: 120 s, 480 MiB and
6 MiB of output per start. kisi runs under Node's permission model and can read
only its own file and the folder of its run. With six or more emulators it has one of its own.
With two to five it shares one with qualification runs, and with a single one it waits
until no firmware run works. It gives up after 5 minutes of waiting.

KiCad footprints and stock 3D models are installed at
`/usr/share/kicad/footprints` and `/usr/share/kicad/3dmodels` respectively,
and the KiCad 10 environment variables point there. These libraries make the
image large.

KiCad symbol libraries are installed at `/usr/share/kicad/symbols`, and
`KICAD10_SYMBOL_DIR` points there. Trace reads them for offline part lookup.
They are licensed CC-BY-SA 4.0 with KiCad's design exception
(https://www.kicad.org/libraries/license/), unmodified from
https://gitlab.com/kicad/libraries/kicad-symbols. The stamp file
`trace-library.json` in that directory is Trace's own; it records the library
version and build date and is not part of KiCad.

The patched QEMU is built from the recipe in this Dockerfile's `emulator-*`
stages, from the Espressif QEMU fork at commit
`fe9e6cc460eef0358d409614ceeebf67bf96846c` with the patches in
`tools/esp32/qemu/patches`. The archive is fetched from a copy published in
this repository's release `emulator-source-1` and checked against the SHA-256
in `tools/esp32/qemu/source.lock`; the original fork is the fallback. The build
stages are on the Debian bookworm base; the binary runs on the Ubuntu 24.04
image, as the smoke test checks.

ngspice 45.2 is built in the `solver-*` stages on the same pinned Debian
bookworm snapshot from the official upstream archive, checked against the
input SHA-256 in `tools/ngspice/source.lock`, with three small patches of Trace from
`tools/ngspice/patches`. They only avoid calculating the same formula several times.
The finished files are checked against `tools/ngspice/digests.lock`. `ngspice --version`
still says 45.2; the SHA-256 of the executable tells the patched program from the
official one. CI compares the results of both to the byte. [How to change a
patch](../.agents/simulation.md#solver-builds-and-none-stands-for-the-others).
`/opt/ngspice` carries the executable, XSPICE code models, `spinit` and pinned
runtime libraries so CI and the Ubuntu 24.04 release image run the same files;
KiCad keeps Ubuntu's `libngspice0` package for itself.

Renode 1.16.1 is pinned by SHA-256 to its upstream archives for both amd64 and
arm64; its notices are in `/opt/renode/licenses`. The patched QEMU's GPL and LGPL
texts are in `/opt/qemu-licenses`, next to `source.lock` and the `patches`
directory that describe its source. ngspice's licence texts, `source.lock`,
`digests.lock`, the applied `patches`, the Debian copyright notices of its bundled
runtime libraries and the GPL and LGPL texts that they refer to are in
`/opt/ngspice-licenses`. kisi 0.3.5 is the unmodified `kisi.mjs`
of its release, a separate program under GPL-3.0-only. It is fetched from a copy
published in this repository's release `kisi-source-1`; kisi's own release is the
fallback. Both are checked against the SHA-256 in the Dockerfile, which
`tracecad/firmware/kisi.py` checks again. `/opt/kisi/LICENSE` is its licence, taken
from Ubuntu's identical copy, and `/opt/kisi/SOURCE` says where its complete source
is: in the same release, then on kisi's page. System package notices are in
`/usr/share/doc`, and Node dependency notices in the respective
`/app/tools/mcu/node_modules` packages. Trace's license is `/app/LICENSE`.
Renode's pre-extracted .NET bundle is in `/opt/renode/bundle`; its ARM
translation library is in `/opt/renode/tlib`. The compatibility loader is
`/opt/renode/librenode_noexec.so`, and `/opt/renode/renode-runtime.json`
records file digests and the bundle file count and digest. The bundle digest
hashes sorted `bundle/`-relative-to-`/opt/renode` paths, a space, each file's
SHA-256 and a newline. These files are not writable by the
runtime user.
Upstream source: https://github.com/renode/renode/tree/v1.16.1,
https://github.com/fipsi7/esp_qemu (commit above, the Espressif fork),
https://sourceforge.net/projects/ngspice/files/ng-spice-rework/old-releases/45.2/
(ngspice 45.2, mirrored by Fedora's lookaside archive in `tools/ngspice/source.lock`,
with Debian runtime packages from http://snapshot.debian.org/archive/debian/20261201T000000Z/
and http://snapshot.debian.org/archive/debian-security/20261201T000000Z/), and
https://github.com/mattv8/trace/releases/tag/kisi-source-1 (kisi's source, from
https://github.com/riehlies/kisi/tree/v0.3.5).

Build locally from the repository root and check the image without network access:

```sh
docker build -f docker/Dockerfile -t trace:local .
docker run --rm --network none --entrypoint sh trace:local /app/docker/scripts/smoke.sh
```

The smoke test starts the patched emulator for a few seconds on a blank flash
image. It checks the ROM banner and the invalid-header line that the ROM prints
with no firmware, and that the bound ended the run. It also checks ngspice 45.2's
pinned digests and library bindings, solves a small circuit, and asks the
installed kisi for the impedance of `examples/interconnect/plane-feed`. This is
a presence and startup check, not a firmware or circuit validation.

To build only the emulator (with its device and unit tests) or only the circuit
solver:

```sh
docker build -f docker/Dockerfile --target emulator -t trace-emulator:local .
docker build -f docker/Dockerfile --target emulator-test -t trace-emulator:test .
docker build -f docker/Dockerfile --target solver -t trace-solver:local .
```

Without the image, for development, put the same `kisi.mjs` anywhere and set
`TRACE_KISI` to its path. With Node.js 22.13 or newer, Trace then starts the same
commands with the same limits as child processes. Without it, impedance requests
are refused with "kisi is not installed".

To run Renode directly without networking:

```sh
docker run --rm --network none --read-only --tmpfs /tmp:size=1g --cap-drop ALL \
  --security-opt no-new-privileges:true --memory 2g --cpus 2 --pids-limit 256 \
  trace:local renode --help
```
