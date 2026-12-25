# Contributing to Trace

Use synthetic designs and credentials in tests. Do not commit tokens, local
stores, firmware binaries, generated outputs or private deployment details.
Open pull requests against `development`.

## Docker development

When upgrading an existing dev stack from the `identity-db` service to `db`,
first use the **old** dev Compose file and the same project name to run
`docker compose -f docker/docker-compose.dev.yml down` without `-v`. Do this
once for each existing dev project, including the `trace-dev` project shared
by worktrees, before starting the renamed service. Coordinate with other
worktrees so none restarts the old stack. Before starting the new stack, check
that no container still uses the dev database volume; never run both database
containers against the same volume.

With Docker Compose 2.32 or newer, run **Start Development Stack** from the VS
Code tasks or OpenChamber actions, or run this from the repository root:

```sh
docker compose -f docker/docker-compose.dev.yml up --build --watch
```

Create the first administrator with the VS Code **Create Administrator** task
or, in another terminal:

```sh
docker compose -f docker/docker-compose.dev.yml exec web tracecad accounts bootstrap you@example.com
```

Open http://localhost:8300. Vite reloads UI changes; Compose restarts web and
worker for Python or example changes and rebuilds them when dependencies change.
Stop it with the corresponding task or
`docker compose -f docker/docker-compose.dev.yml down`; adding `-v` deletes its
data.

All worktrees share the `trace-dev` project and its database, so a branch with a
new account migration also upgrades it for the others. For a separate stack,
export `COMPOSE_PROJECT_NAME=trace-dev-<name>` and another `PORT` in your
shell. The stack doesn't read the root `.env`, and the OpenChamber action always
opens port 8300.

If port 8300 is taken, stop native serving or a stack started from the earlier
root Compose file. Find that one with `docker compose ls -a` and remove its
containers with `docker compose -p <name> down`, without `-v` to keep its data.

Edit `.env.example` or `docker-compose.yml`, not their README snippets. For PRs
from branches in this repository, a workflow commits refreshed snippets; fork
contributors should run `bash tests/check_readme_sync.sh --write`.

## Native development

Install Python 3.12+, uv, Node.js 22.12+, and KiCad 10 with footprint libraries.
ngspice enables supported simulations. From the repository root:

```sh
uv sync --frozen
npm --prefix apps/web ci
npm --prefix apps/web run build
uv run tracecad demo
uv run tracecad worker
```

In another terminal run `uv run tracecad serve`. The default local store is
`.trace`; set `TRACE_HOME` consistently for all processes to use another
store. The demo skips projects already present in the store.
For custom KiCad installations set `KICAD_CLI`, `KICAD10_FOOTPRINT_DIR`,
`KICAD10_3DMODEL_DIR` and `KICAD10_SYMBOL_DIR` as needed. The symbol directory
lets offline part lookup read KiCad's symbol libraries; without it, lookup finds
no KiCad parts. Missing footprints produce approximate review
pads; installing libraries later requires a new revision. After running the demo,
open http://127.0.0.1:8300/#/projects/led-circuit, wait for the preview, and
inspect **PCB**, **Checks** and **Files**. A partial job can contain useful
exports, but check its findings before relying on them.

To hot-reload the browser UI, serve the API on port 8301 and let Vite take port
8300. Restart the API to pick up Python changes.

```sh
uv run tracecad serve --port 8301
npm --prefix apps/web run dev
```

`tracecad/` contains the Python backend and CLI, `apps/web/` the browser UI,
`tools/` the local firmware adapters, and `examples/` the sample designs. MCP
is available over stdio via `uv run tracecad mcp`; no editor-specific agent
configuration is required.

## Checks

```sh
uv run pytest
uv run ruff check
npm --prefix apps/web test
npm --prefix apps/web run build
```

CI runs the test suite in four parts side by side. `uv run pytest --shard 1/4`
runs the first one. If the parts take very different times, update the measured
times in `tests/shards.py`. Every part lists its slowest tests at the end.

Set `TRACE_TEST_DATABASE_URL` to a disposable PostgreSQL 16 database to run
the account integration tests. The test role needs permission to create and
drop schemas. CI provides its own service. Never point tests at hosted data.
Set `KICAD_CLI` and `KICAD10_FOOTPRINT_DIR` to include native KiCad tests.
Adapter-specific prerequisites and checks are in [MCU](docs/mcu.md),
[Renode](docs/renode.md) and [ESP32](docs/esp32-lab.md). For browser checks,
serve the seeded store on port 18300 and run
`uv run --with playwright==1.66.0 python tests/browser_smoke.py` with matching
Chromium and WebKit installations.

To run the firmware stack test locally, install `jq`, build a local image and run
`STACK_IMAGE=local-image tests/stack/run.sh FIRMWARE_DIRECTORY`. The
directory must contain `lab-diagnostic`, `lab-analog` and `lab-analog-16mb`
subdirectories with the built `bootloader.bin`, `partitions.bin` and
`firmware.bin` files.

Before you change a part model, the compiler, the closed loop of firmware and
circuit, or a test that runs ngspice, read
[what the code does not show](.agents/simulation.md). Ideas for more speed are in
the [hand-over on performance](.agents/simulation-performance.md).

Report which checks ran and distinguish simulated results from native tool and
physical hardware evidence. See the [hosting reference](docs/hosting.md) for
storage and deployment considerations.

## Merging

Changes reach `development` only through a pull request whose `required` check has
passed on an up-to-date branch. Turn on auto-merge and **Merge serializer** updates
waiting pull requests one at a time, oldest first. Pull requests from forks and
those with conflicts need a manual update.

The workflow is generated from the merge serializer template in the private
`homelab-ops` repository; change it there. It needs the `PR_AUTOMATION_TOKEN` secret
and an Actions policy that allows `pull_request_target` for this workflow.

## Releases

Every merge to `development` is released once its CI passes: **Tag release** tags
the commit with the next minor version, and the tag starts **Release**, which
publishes to Harbor. Releases build one at a time, and `latest` only moves
forward. If a later merge passes CI first, its release also covers the earlier one.

For a patch or major version, push that `v*` tag yourself to a commit on
`development` whose CI has passed. Automatic versions continue from the highest tag.

If no tag appeared, rerun **Tag release**. If the tag exists but its release
failed, rerun **Release**; it reuses an image it already signed. The build needs
the `HARBOR_USERNAME` and `HARBOR_PASSWORD` secrets. Tagging and README sync share
the `README_SYNC_DEPLOY_KEY` deploy key. The tag rulesets let that key create `v*`
tags, but not move or delete them.

## Transactional email

Keep rendering in `tracecad/emails/` and SMTP delivery in
`tracecad/identity/mail.py`. For a new message, add matching HTML and plain-text
templates under `tracecad/emails/templates/` and a typed rendering function
alongside `password_reset`. Have that function call
`render_message("notice", subject, url=url)` for `notice.html` and `notice.txt`.
Pass the resulting `Message` to `send_message(settings, recipient, rendered)`.
Choose template names in application code, never from a request.
Extend the shared HTML layout and import reusable
macros from `components/`. Keep dynamic values escaped and essential styling inline.
Use the same destination and expiry in both alternatives.

For example, a message can reuse the same action button as password recovery:

```jinja
{% extends "base.html" %}
{% from "components/button.html" import button %}
{% block content %}
  {{ button(url, "Open Trace") }}
{% endblock %}
```

With the web app built, Chromium installed and `TRACE_TEST_DATABASE_URL` set
as above, exercise recovery against an isolated STARTTLS relay:

```sh
TRACE_TEST_SMTP=1 uv run --frozen --with playwright==1.66.0 --with aiosmtpd==1.4.6 python tests/browser_accounts.py
```
