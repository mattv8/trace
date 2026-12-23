# Trace

Trace turns a versioned circuit description into editable KiCad projects. A
browser workspace shows schematic and PCB previews, checks, simulation results
and downloadable files. An MCP server lets compatible clients inspect and edit
designs.

## Quick Start

### Prerequisites

Install Docker with Docker Compose 2.23.1 or newer (check with
`docker compose version`). The image is several gigabytes and built for
linux/amd64; other processors have to emulate it, which is slower.

### Setup

The blocks below are generated from [`.env.example`](.env.example) and
[`docker-compose.yml`](docker-compose.yml).

1. Create `.env` in a new directory:

   <details>
   <summary>Click to expand .env template</summary>

   ```bash
   # =============================================================================
   # Trace - Environment Configuration
   # =============================================================================
   # Copy this file to .env beside docker-compose.yml. Only POSTGRES_PASSWORD is required.

   # -----------------------------------------------------------------------------
   # Database
   # -----------------------------------------------------------------------------
   # Generate with: openssl rand -hex 32
   # Changing this later does not change the password of an existing database.
   POSTGRES_PASSWORD=

   # -----------------------------------------------------------------------------
   # Access
   # -----------------------------------------------------------------------------
   # By default only this computer can open Trace, at http://localhost:8300.
   # To serve it at your own address, use an HTTPS reverse proxy that keeps the
   # Host header, and set both names. The URL must match the browser's exactly.
   # TRACE_HOST=trace.example.com
   # TRACE_PUBLIC_URL=https://trace.example.com

   # Set the bind address when the proxy runs on another machine. This also exposes
   # unencrypted HTTP on that address; signing in works only at TRACE_PUBLIC_URL.
   # TRACE_BIND_IP=127.0.0.1
   # TRACE_PORT=8300

   # -----------------------------------------------------------------------------
   # Image
   # -----------------------------------------------------------------------------
   # Stay on one release instead of following the latest. The docker-compose.yml that
   # comes with a release needs that release or a later one: older images have no
   # emulator service, so `docker compose up -d --wait` fails with them.
   # TRACE_IMAGE=hub.docker.visnovsky.us/library/trace:vX.Y.Z

   # -----------------------------------------------------------------------------
   # Logging (optional)
   # -----------------------------------------------------------------------------
   # Set to true to show polling requests and debug messages in docker compose logs.
   # Affects logging only. Apply with docker compose up -d.
   # TRACE_DEBUG=true

   # -----------------------------------------------------------------------------
   # Password reset email (optional)
   # -----------------------------------------------------------------------------
   # Without a host, an administrator issues reset links.
   # TRACE_SMTP_HOST=smtp.example.org
   # TRACE_SMTP_FROM=no-reply@example.org
   # TRACE_SMTP_SECURITY=starttls
   # TRACE_SMTP_PORT=587
   # TRACE_SMTP_DOMAIN=example.org
   # TRACE_SMTP_AUTHENTICATION=auto
   # TRACE_SMTP_USERNAME=no-reply@example.org
   # TRACE_SMTP_PASSWORD_FILE=/etc/trace/smtp-password

   # -----------------------------------------------------------------------------
   # Part suppliers (optional)
   # -----------------------------------------------------------------------------
   # Trace finds parts in KiCad's libraries without any key. A supplier is used as
   # soon as its keys are set. See docs/hosting.md#connect-part-suppliers.
   # Digi-Key needs both the client ID and the secret.
   # TRACE_DIGIKEY_CLIENT_ID=
   # TRACE_DIGIKEY_CLIENT_SECRET=
   # TRACE_DIGIKEY_ACCOUNT_ID=
   # TRACE_MOUSER_API_KEY=
   ```
   </details>

2. Set `POSTGRES_PASSWORD` in `.env` to a hex password generated with
   `openssl rand -hex 32`. Restrict the file with `chmod 600 .env`.

3. Create `docker-compose.yml` in the same directory:

   <details>
   <summary>Click to expand docker-compose.yml</summary>

   ```yaml
   # =============================================================================
   # Trace - Self-Hosted Docker Compose
   # =============================================================================
   # Usage:
   #   1. Save this file and .env in one directory and set POSTGRES_PASSWORD in .env
   #   2. docker compose up -d --wait
   #   3. docker compose exec web tracecad accounts bootstrap you@example.com
   #   4. Open http://localhost:8300
   # This file needs a Trace release that has the emulator service.

   services:
     identity-db:
       image: postgres:16
       restart: unless-stopped
       environment:
         POSTGRES_USER: postgres
         POSTGRES_DB: trace
         POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD to a hex password}
       volumes:
         - identity-data:/var/lib/postgresql/data
       configs:
         - source: identity-init
           target: /docker-entrypoint-initdb.d/identity.sql
           mode: 0444
       networks: [identity]
       healthcheck:
         test: ["CMD-SHELL", "pg_isready -h 127.0.0.1 -U trace -d trace"]
         interval: 5s
         timeout: 5s
         retries: 12

     web:
       image: ${TRACE_IMAGE:-hub.docker.visnovsky.us/library/trace:latest}
       restart: unless-stopped
       # Applies pending account migrations, so an update is only pull and up.
       command: ["sh", "-c", "tracecad accounts migrate && exec tracecad serve --host 0.0.0.0 --port 8300"]
       environment:
         TRACE_IDENTITY_DB: postgresql://trace:${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD to a hex password}@identity-db/trace
         TRACE_HOST: ${TRACE_HOST:-localhost}
         TRACE_PUBLIC_URL: ${TRACE_PUBLIC_URL:-http://localhost:${TRACE_PORT:-8300}}
         TRACE_DEBUG: ${TRACE_DEBUG:-}
         # Optional password reset email; leave TRACE_SMTP_HOST unset to disable it.
         TRACE_SMTP_HOST: ${TRACE_SMTP_HOST:-}
         TRACE_SMTP_PORT: ${TRACE_SMTP_PORT:-}
         TRACE_SMTP_SECURITY: ${TRACE_SMTP_SECURITY:-starttls}
         TRACE_SMTP_FROM: ${TRACE_SMTP_FROM:-}
         TRACE_SMTP_DOMAIN: ${TRACE_SMTP_DOMAIN:-}
         TRACE_SMTP_AUTHENTICATION: ${TRACE_SMTP_AUTHENTICATION:-auto}
         TRACE_SMTP_USERNAME: ${TRACE_SMTP_USERNAME:-}
         TRACE_SMTP_PASSWORD_FILE: ${TRACE_SMTP_PASSWORD_FILE:+/run/secrets/smtp-password}
         # Optional part suppliers; leave unset to use KiCad's libraries only.
         TRACE_DIGIKEY_CLIENT_ID: ${TRACE_DIGIKEY_CLIENT_ID:-}
         TRACE_DIGIKEY_CLIENT_SECRET: ${TRACE_DIGIKEY_CLIENT_SECRET:-}
         TRACE_DIGIKEY_ACCOUNT_ID: ${TRACE_DIGIKEY_ACCOUNT_ID:-}
         TRACE_MOUSER_API_KEY: ${TRACE_MOUSER_API_KEY:-}
       ports:
         - "${TRACE_BIND_IP:-127.0.0.1}:${TRACE_PORT:-8300}:8300"
       networks: [default, identity]
       depends_on:
         identity-db:
           condition: service_healthy
       volumes:
         - trace-data:/data
         - type: bind
           source: ${TRACE_SMTP_PASSWORD_FILE:-/dev/null}
           target: /run/secrets/smtp-password
           read_only: true
           bind:
             create_host_path: false
       read_only: true
       tmpfs:
         - /tmp:size=1g
       cap_drop: [ALL]
       security_opt:
         - no-new-privileges:true
       mem_limit: 2g
       cpus: 2
       pids_limit: 256
       healthcheck:
         test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8300/api/health/ready', timeout=3).read()"]
         interval: 5s
         timeout: 5s
         retries: 12
         start_period: 5s

     worker:
       image: ${TRACE_IMAGE:-hub.docker.visnovsky.us/library/trace:latest}
       restart: unless-stopped
       command: ["tracecad", "worker"]
       environment:
         TRACE_DEBUG: ${TRACE_DEBUG:-}
         TRACE_EMULATOR_DIR: /run/trace-emulator
       # Workers execute project tools without network access.
       network_mode: none
       volumes:
         - trace-data:/data
         - firmware-runs:/run/trace-emulator
       read_only: true
       tmpfs:
         - /tmp:size=1g
       cap_drop: [ALL]
       security_opt:
         - no-new-privileges:true
       mem_limit: 2g
       cpus: 2
       pids_limit: 256
       healthcheck:
         test: ["CMD", "python", "-c", "import os, shutil; assert shutil.which('kicad-cli') and shutil.which('ngspice') and os.access('/data', os.W_OK)"]
         interval: 5s
         timeout: 5s
         retries: 12
         start_period: 5s

     emulator:
       image: ${TRACE_IMAGE:-hub.docker.visnovsky.us/library/trace:latest}
       # The service ends after each run on purpose, so every run gets a fresh container.
       restart: unless-stopped
       # Runs firmware in the patched emulator. No network, no project data, one run at a time.
       command: ["python", "-m", "tracecad.firmware.emulator_service"]
       network_mode: none
       environment:
         TRACE_EMULATOR_DIR: /run/trace-emulator
       volumes:
         - firmware-runs:/run/trace-emulator
       read_only: true
       tmpfs:
         - /tmp:size=16m,noexec,nosuid
       cap_drop: [ALL]
       security_opt:
         - no-new-privileges:true
       mem_limit: 512m
       cpus: 2
       pids_limit: 128
       ulimits:
         fsize: 16777216
       healthcheck:
         test: ["CMD", "python", "-m", "tracecad.firmware.emulator_service", "--check"]
         interval: 5s
         timeout: 5s
         retries: 12
         start_period: 5s

   volumes:
     trace-data:
     identity-data:
     firmware-runs:
       driver: local
       driver_opts:
         type: tmpfs
         device: tmpfs
         o: "size=64m,nr_inodes=64,mode=0700,uid=10001,gid=10001,nosuid,nodev,noexec"

   networks:
     identity:
       internal: true

   configs:
     identity-init:
       content: |
         -- Only the dedicated application role needs password access over the network.
         \getenv app_password POSTGRES_PASSWORD
         CREATE ROLE trace LOGIN PASSWORD :'app_password';
         ALTER DATABASE trace OWNER TO trace;
         ALTER ROLE postgres PASSWORD NULL;
   ```
   </details>

4. Start the stack:

   ```bash
   docker compose up -d --wait
   ```

5. Create the first administrator with your own email address. The command asks
   for a password. Then sign in at [localhost:8300](http://localhost:8300):

   ```bash
   docker compose exec web tracecad accounts bootstrap you@example.com
   ```

To open Trace from other devices, set up an HTTPS proxy as described in
[Hosting](docs/hosting.md#install).

### Updating

[Back up both volumes](docs/hosting.md#back-up-and-restore-both-volumes) first.
Replace `docker-compose.yml` with the one from the release you install, keep
`.env`, then pull and start the new image:

```bash
docker compose pull
docker compose up -d --wait
```

The firmware emulator is a service of its own, so updating only the image does
not add it. Without the new `docker-compose.yml`, the other services keep working
and firmware runs are refused. The new file needs the first release that includes
the emulator service or a later one; `TRACE_IMAGE` in `.env` must name such a release.

## Work with a design

Use `tracecad mcp` for a local stdio MCP server, or connect a compatible client
to `https://your-host/mcp` using Streamable HTTP and OAuth or a personal bearer
token. [Hosted accounts](docs/accounts.md) are invitation-only. New projects
are private until the owner shares them. Use `design_schema` before `project_create`.
Edits require the current revision ID as `expected`; on conflict, inspect the
new head and reapply the intended change. `project_restore` creates a new head
from an earlier revision, `project_evidence` records decisions, sources and
unresolved questions, and `project_rules` replaces the [rules a design states
for itself](docs/pcbway.md#rules-a-design-states-for-itself). For client configurations, read-only connection
checks, and the difference between local `TRACE_HOME` and hosted `/mcp` setup,
see [Connect an AI harness](docs/byoh.md).

Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` files together to open
the project in KiCad. Work on a copy: Trace regenerates from `design.json` and
does not import manual KiCad edits. Back up the entire store with writers
stopped.

For a new active circuit, declare `simulation_spec` in the design. **Lab**
shows model coverage, testbenches, operating corners, waveforms and checks.
Try the [amplifier example and simulation workflow](docs/simulation.md).

The included Garage Controller runs **Lab** scenarios with an ngspice circuit
model at three corners. Lab results are approximations, not hardware measurements. Local
firmware adapters are documented for [AVR and RP2040](docs/mcu.md),
[STM32/Renode](docs/renode.md), and [ESP32/QEMU](docs/esp32-lab.md); what firmware evidence is worth is
described in [firmware evidence](docs/firmware-evidence.md).
Run only trusted firmware and emulator executables.

For revision-bound MCU qualification, see [Firmware Lab](docs/firmware-lab.md).
It needs a separate firmware worker and records modeled digital evidence, not
physical hardware proof.

In **Files → PCBWay package**, select **Run checks and build package**. Agents
can call `manufacturing_export` and inspect `job_status.gate`. The worker runs
KiCad and simulation on the selected revision. A blocked result lists the
reasons in `pcbway-checklist.md`; `pcbway-review.zip` is for inspection only.
See [PCBWay package requirements](docs/pcbway.md) for the operator review.

## Engineering limits

Generated schematic pins are passive, so ERC cannot establish correct pin
types. Two-layer routing handles simple two-pad front-layer nets. Four-layer
routing can connect multiple pads with through vias, but does not design
reference planes or impedance-controlled pairs. Inspect unrouted nets and
run DRC after manual layout changes. Verify footprints, pin mappings,
electrical ratings, layout and manufacturing outputs independently. Previews,
simulations and exports are not safety certification.

The included garage controller is a draft: **do not fabricate or energize it**.
Its power, USB, contacts, RF clearance, placement and routing require review.
The [buck model note](docs/buck-model.md) describes a failed compatibility
test, not a validated converter simulation.

## More information

- [Contributing and development](CONTRIBUTING.md)
- [Hosting and storage](docs/hosting.md)
- [Connect an AI harness](docs/byoh.md)
- [MIT license](LICENSE); the bundled
  [Espressif footprint](tracecad/footprints/README.md) retains its upstream
  CC BY-SA 4.0 license and electronic-design exception.
