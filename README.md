# Trace

Trace turns a versioned circuit description into editable KiCad projects. A
browser workspace shows schematic and PCB previews, checks, simulation results
and downloadable files. An MCP server lets compatible clients inspect and edit
designs.

## Quick Start

### Prerequisites

Install Docker with Docker Compose 2.23.1 or newer (check with
`docker compose version`). The image is several gigabytes and built for
linux/amd64; other processors have to emulate it, which is slower. An ARM computer
can't run firmware with this image: its `emulator` containers don't become healthy,
and Trace says that firmware runs are not available. See
[ARM computers](docs/hosting.md#arm-computers).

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
   # By default plaintext HTTP listens on all IPv4 addresses on port 8300.
   # To serve it at your own address, use an HTTPS reverse proxy that keeps the
   # Host header. The URL must match the browser's exactly.
   # TRACE_PUBLIC_URL=https://trace.example.com

   # Restrict plaintext HTTP to loopback when the proxy runs on this machine.
   # TRACE_BIND_IP=127.0.0.1
   # PORT=8300

   # Optional GitHub OAuth App. Register the authorization callback at
   # TRACE_PUBLIC_URL/api/auth/github/callback. Mount the secret from outside Git.
   # TRACE_GITHUB_CLIENT_ID=
   # TRACE_GITHUB_CLIENT_SECRET_FILE=/etc/trace/github-client-secret

   # -----------------------------------------------------------------------------
   # Emulators for firmware runs (optional)
   # -----------------------------------------------------------------------------
   # How many emulators work side by side: a whole number from 0 to 16, or 7 if unset.
   # Each may use 512 MiB of memory and two processors. 0 turns firmware runs and
   # impedance off. Apply with docker compose up -d; runs that are working then end.
   # TRACE_EMULATORS=7

   # -----------------------------------------------------------------------------
   # Logging (optional)
   # -----------------------------------------------------------------------------
   # Set to DEBUG to show polling requests and debug messages in docker compose logs.
   # Affects logging only. Apply with docker compose up -d.
   # LOG_LEVEL=INFO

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
   # Upgrading from the old identity-db service requires the matching new Trace release
   # and the migration procedure in the hosting guide; do not start both databases.

   services:
     db:
       image: postgres:16
       restart: unless-stopped
       environment:
         POSTGRES_USER: postgres
         POSTGRES_DB: trace
         POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD to a hex password}
       volumes:
         - identity-data:/var/lib/postgresql/data
       configs:
         - source: trace-init
           target: /docker-entrypoint-initdb.d/trace.sql
           mode: 0444
       networks: [trace]
       healthcheck:
         test: ["CMD-SHELL", "pg_isready -h 127.0.0.1 -U trace -d trace"]
         interval: 5s
         timeout: 5s
         retries: 12

     web:
       image: hub.docker.visnovsky.us/library/trace:latest
       restart: unless-stopped
       # Applies pending account migrations, so an update is only pull and up.
       command: ["sh", "-c", "tracecad accounts migrate && exec tracecad serve --host 0.0.0.0 --port 8300"]
       environment:
         TRACE_IDENTITY_DB: postgresql://trace:${POSTGRES_PASSWORD:?Set POSTGRES_PASSWORD to a hex password}@db/trace
         TRACE_PUBLIC_URL: ${TRACE_PUBLIC_URL:-http://localhost:${PORT:-8300}}
         LOG_LEVEL: ${LOG_LEVEL:-INFO}
         TRACE_GITHUB_CLIENT_ID: ${TRACE_GITHUB_CLIENT_ID:-}
         TRACE_GITHUB_CLIENT_SECRET_FILE: ${TRACE_GITHUB_CLIENT_SECRET_FILE:+/run/secrets/github-client-secret}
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
         - "${TRACE_BIND_IP:-0.0.0.0}:${PORT:-8300}:8300"
       networks: [default, trace]
       depends_on:
         db:
           condition: service_healthy
       volumes:
         - trace-data:/data
         - type: bind
           source: ${TRACE_GITHUB_CLIENT_SECRET_FILE:-/dev/null}
           target: /run/secrets/github-client-secret
           read_only: true
           bind:
             create_host_path: false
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
       image: hub.docker.visnovsky.us/library/trace:latest
       restart: unless-stopped
       command: ["tracecad", "worker"]
       environment:
         LOG_LEVEL: ${LOG_LEVEL:-INFO}
         TRACE_EMULATOR_DIR: /run/trace-emulator
         TRACE_EMULATORS: ${TRACE_EMULATORS:-7}
       # Workers execute project tools without network access.
       network_mode: none
       volumes:
         - trace-data:/data
         - emulators:/run/trace-emulator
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

     # Runs firmware. For more or fewer emulators, set TRACE_EMULATORS in .env and run docker compose up -d.
     emulator:
       image: hub.docker.visnovsky.us/library/trace:latest
       # The service ends after each run on purpose, so every run gets a fresh container.
       restart: unless-stopped
       deploy:
         replicas: ${TRACE_EMULATORS:-7}
       # No network, no project data.
       command: ["python", "-m", "tracecad.firmware.emulator_service"]
       network_mode: none
       environment:
         TRACE_EMULATOR_DIR: /run/trace-emulator
         TRACE_EMULATOR_FILES: /run/trace-run
       volumes:
         # All emulators share this folder, so they may only read it.
         - emulators:/run/trace-emulator:ro
       read_only: true
       tmpfs:
         - /tmp:size=16m,noexec,nosuid
         # The files of a run stay inside its own container.
         - /run/trace-run:size=64m,nr_inodes=64,mode=0700,uid=10001,gid=10001,nosuid,nodev,noexec
       cap_drop: [ALL]
       security_opt:
         - no-new-privileges:true
       mem_limit: 512m
       cpus: 2
       pids_limit: 128
       stop_grace_period: 15s
       healthcheck:
         # closed-python is a Python that this user can run but not read, so a run cannot look into the check.
         test: ["CMD", "closed-python", "-I", "-S", "/app/tracecad/firmware/emulator_health.py"]
         interval: 30s
         timeout: 5s
         retries: 3
         start_period: 30s

   volumes:
     trace-data:
     identity-data:
     # Where the worker and the emulators reach each other. No files of a run.
     emulators:
       driver: local
       driver_opts:
         type: tmpfs
         device: tmpfs
         o: "size=1m,nr_inodes=256,mode=0770,uid=0,gid=10001,nosuid,nodev,noexec"

   networks:
     trace:
       internal: true

   configs:
     trace-init:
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
Follow the [upgrade instructions](docs/hosting.md#update), including the
one-time database service transition when upgrading an older Compose file, and
the one-time `--remove-orphans` if yours has no `TRACE_EMULATORS` yet.
The Compose file follows the latest release, so take the Compose file from the
newest release, replace yours with it, and then pull. Keep the old file, image
and backup together for rollback.

## Work with a design

Use `tracecad mcp` for a local stdio MCP server, or connect a compatible client
to `https://your-host/mcp` using Streamable HTTP and OAuth.
[Hosted accounts](docs/accounts.md) support invitations and optional
administrator-approved GitHub sign-in. New projects
are private until the owner shares them. Use `design_schema` before `project_create`.
Edits require the current revision ID as `expected`; on conflict, inspect the
new head and reapply the intended change. `project_restore` creates a new head
from an earlier revision, `project_evidence` records decisions, sources and
unresolved questions, and `project_rules` replaces the [rules a design states
for itself](docs/pcbway.md#rules-a-design-states-for-itself). `project_notes`
reads and `project_note` writes the project's notes: hand-offs, failed attempts
and their reasons, shared by agents and people in the **Notes** tab. Notes do
not change the design or save a revision. Facts about the board itself belong
in the design's `notes`, shown as **Board notes** on Checks. For client
configurations, read-only connection checks, and the difference between local
`TRACE_HOME` and hosted `/mcp` setup, see [Connect an AI harness](docs/byoh.md).

Your **system notes** hold for all your projects: the parts you have, the
connectors you use and how you like boards made. Trace asks connected agents to
read them when they start work on a project and offer to set them up; clients may not follow
that guidance. Send your agent a photo of your parts to start, or
write the notes under **Settings…** in the app menu. See
[System notes](docs/system-notes.md).

Download the `.kicad_pro`, `.kicad_sch` and `.kicad_pcb` files together to open
the project in KiCad. Work on a copy: Trace regenerates from `design.json` and
does not import manual KiCad edits. Back up the entire store with writers
stopped.

For a new active circuit, declare `simulation_spec` in the design. The **Lab**
tab has two parts. **Circuit** shows model coverage, testbenches, operating
corners, waveforms and checks; try the [amplifier example and simulation
workflow](docs/simulation.md). **Firmware** runs uploaded firmware on a virtual
device and shows its serial output, pins and lamps; see [Firmware Lab](docs/firmware-lab.md).

A simulation may take as long as you allow, 10 minutes by default. It waits for its turn,
shows how far it is, can be stopped, and goes on when you close the page; see
[long simulations](docs/simulation.md#long-simulations). The same holds for
[firmware runs](docs/firmware-lab.md#time-limit-progress-and-stop), except
qualifications, which keep their fixed 2 minutes.

Each Lab run of a general circuit on a routed board also starts a calculation of
the voltages, currents and [fields on its copper](docs/fields.md). It runs in the
worker after waiting previews, checks and manufacturing files, one at a time, and
only the newest request of a project waits, besides those of simulations that took
more than a minute. Agents read the ranked places with
`lab_fields` and restart with their own mesh, stack or connections through
`lab_fields_run`. On the command line,
`tracecad fields PROJECT [--result ID] [--options JSON] [--stop]` prints them; with
`--options` it calculates first, also without a running worker, and `--stop` ends the
calculation. A project keeps
up to 128 MiB of field data, oldest removed first, and loses it with its Lab
result. Fields are calculated, never measured, and are no qualification evidence.

The included Garage Controller is one example with a built-in circuit model; it runs **Lab**
scenarios with ngspice at three corners. Other designs can declare general simulations with a `simulation_spec`.
Lab results are approximations, not hardware measurements. Local
firmware adapters are documented for [AVR and RP2040](docs/mcu.md),
[STM32/Renode](docs/renode.md), and [ESP32/QEMU](docs/esp32-lab.md); what firmware evidence is worth is
described in [firmware evidence](docs/firmware-evidence.md).
Run only trusted firmware and emulator executables.

For revision-bound MCU qualification, see [Firmware Lab](docs/firmware-lab.md).
It needs a separate firmware worker and records modeled digital evidence, not
physical hardware proof.

To commit a pinned board revision alongside firmware sources, see
[Tracking a Trace revision in Git](docs/git-tracking.md).

In **Files → PCBWay package**, select **Run checks and build package**. Agents
can call `manufacturing_export` and inspect `job_status.gate`. The worker runs
KiCad and simulation on the selected revision. A blocked result lists the
reasons in `pcbway-checklist.md`; `pcbway-review.zip` is for inspection only.
See [PCBWay package requirements](docs/pcbway.md) for the operator review.

## Engineering limits

Generated schematic pins are passive, so ERC cannot establish correct pin
types. Two- and four-layer routing can connect nets with more than two pads
and use through vias, on boards up to 60 mm wide and high with at most 300
pads. Dense boards can keep open nets. On larger two-layer boards it handles
only simple two-pad front-layer nets. Routing does not design reference planes or impedance-controlled pairs, and a
two-layer board gets no ground plane. Inspect unrouted nets and
run DRC after manual layout changes. Verify footprints, pin mappings,
electrical ratings, layout and manufacturing outputs independently. Previews,
simulations and exports are not safety certification.

The included garage controller is a draft: **do not fabricate or energize it**.
Its power, USB, contacts, RF clearance, placement and routing require review.
The [converter models](docs/buck-model.md) are checked against an exact solver
and published curves, the [power transient models](docs/power-transients.md)
against separate solvers and datasheets. Neither is checked against this board.
[How far to trust the Lab's simulations](docs/lab-fidelity.md) lists the
evidence for each kind of model and what does not pass.

## More information

- [Contributing and development](CONTRIBUTING.md)
- [Hosting and storage](docs/hosting.md)
- [Connect an AI harness](docs/byoh.md)
- [System notes](docs/system-notes.md)
- [MIT license](LICENSE); the bundled
  [Espressif footprint](tracecad/footprints/README.md) retains its upstream
  CC BY-SA 4.0 license and electronic-design exception.
