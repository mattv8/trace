# Release image tools

The release image runs as UID/GID 10001. `/data` is its writable application
directory; the image contains no user firmware, credentials, or Docker client
or socket. Native emulators execute trusted inputs only and are not a security
sandbox. Run the worker without networking and with resource limits.

Tools on `PATH` include `tracecad`, `kicad-cli`, `ngspice`, `node`, `c++`,
`renode` (`/opt/renode/renode`), and Espressif's QEMU
`/opt/qemu/bin/qemu-system-xtensa`. The MCU Node adapters are under
`/app/tools/mcu`, the native Renode adapter is `/app/tools/renode/adapter.py`,
and the local RMT host harness is `/app/firmware/rmt_host`. The harness needs
separately supplied trusted firmware source; it is not included in the image.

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

Emulator releases are pinned by SHA-256 in the Dockerfile to the upstream
Renode 1.16.1 and Espressif QEMU esp-develop-9.2.2-20261109 archives for both
amd64 and arm64. Renode's notices are in `/opt/renode/licenses`, QEMU's GPL
and LGPL texts in `/opt/qemu-licenses`, system package notices in
`/usr/share/doc`, and Node dependency notices in the respective
`/app/tools/mcu/node_modules` packages. Trace's license is `/app/LICENSE`.
Upstream source: https://github.com/renode/renode/tree/v1.16.1 and
https://github.com/espressif/qemu/tree/esp-develop-9.2.2-20261109.

Build locally and check the image without network access:

```sh
docker build -f docker/Dockerfile -t trace:local .
docker run --rm --network none --entrypoint sh trace:local /app/docker/scripts/smoke.sh
```

This is a presence and startup check, not a firmware or circuit validation.

To run the emulator directly without networking:

```sh
docker run --rm --network none --read-only --tmpfs /tmp:size=1g --cap-drop ALL \
  --security-opt no-new-privileges:true --memory 2g --cpus 2 --pids-limit 256 \
  trace:local renode --help
```
