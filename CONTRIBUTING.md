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
all worker roles for Python or example changes and rebuilds them when dependencies change.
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

## User guides

When you change a user-facing feature, update its [guide](docs/content) in
the same PR. Follow the [guide and screenshot conventions](.agents/docs-style-guide.md).
The files directly under `docs/` are technical references. Only the index and
pages listed in `docs/nav.json` appear on the public site.

```sh
npm --prefix docs ci
npm --prefix docs test
npm --prefix docs run build
python3 -m http.server 8030 --bind 127.0.0.1 --directory docs/dist
```

Open [the local guides](http://127.0.0.1:8030/docs/). Check the affected
walkthroughs in both themes at desktop and phone widths. Keep build output
out of Git. The [guides host](docker/docs/README.md) serves the signed
archive from each release independently of the user Compose stack. The app
and guides ship together, so a failed build of either blocks publication.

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

CI runs the test suite in six parts side by side. `uv run pytest --shard 1/6`
runs the first one. If the parts take very different times, update the measured
times in `tests/shards.py`. Every part lists its slowest tests at the end.

Set `TRACE_TEST_DATABASE_URL` to a disposable PostgreSQL 16 database to run
the account integration tests. The test role needs permission to create and
drop schemas. CI provides its own service. Never point tests at hosted data.
Set `KICAD_CLI` and `KICAD10_FOOTPRINT_DIR` to include native KiCad tests.
These tests carry the `kicad` marker. CI runs them in the release image and
fails if one is skipped. To do the same locally, build the image from the
checkout and run `bash tests/stack/kicad.sh trace:local`.
Adapter-specific prerequisites and checks are in [MCU](docs/mcu.md),
[Renode](docs/renode.md) and [ESP32](docs/esp32-lab.md). For browser checks,
serve the seeded store on port 18300 and run
`uv run --with playwright==1.66.0 python tests/browser_smoke.py` with matching
Chromium and WebKit installations.

To run the firmware stack test locally, install `jq`, build a local image and run
`STACK_IMAGE=local-image uv run --frozen bash tests/stack/run.sh FIRMWARE_DIRECTORY`
so that the HTTP client uses the project's Python. The
directory must contain `lab-diagnostic`, `lab-analog`, `lab-analog-16mb` and `lab-c6`
subdirectories with the built `bootloader.bin`, `partitions.bin` and
`firmware.bin` files. See [the ESP32-C6 fixture build](firmware/esp32_guest/lab_c6/README.md)
for the C6 binaries. The stack test assembles its own raw flash image for the
raw upload case.
The Cortex-M4 guest fixture at `firmware/stm32_guest/lab_stm32f4` uses
`clang --target=arm-none-eabi` and `lld`.

Before you change a part model, the compiler, the closed loop of firmware and
circuit, or a test that runs ngspice, read
[what the code does not show](.agents/simulation.md). Ideas for more speed are in
the [hand-over on performance](.agents/simulation-performance.md).

Report which checks ran and distinguish simulated results from native tool and
physical hardware evidence. See the [hosting reference](docs/hosting.md) for
storage and deployment considerations.

### Check access and resource limits

For changes to sign-in, sharing, hosted tools or worker limits, run the
following checks with the disposable database described above. Use GNU `patch`
for the QEMU patch tests. Record the commit, results and skips in the pull
request. A skipped database test needs a result from CI before you can count
it as verified.

```sh
uv run pytest -q -rs tests/test_sessions.py tests/test_credentials.py \
  tests/test_project_acl.py tests/test_hosted_mcp.py \
  tests/test_firmware_hosted_limits.py \
  tests/test_accounting.py::test_firmware_pending_limit_is_atomic_and_per_user \
  tests/test_lab_runs.py::test_stop_while_it_works \
  tests/test_lab_runs.py::test_stop_while_the_result_is_stored_changes_nothing \
  tests/test_compose_emulators.py tests/test_esp32_qemu_inputs.py tests/test_release_image.py
```

When adding a project operation, test the **effective** role. The stronger of
direct and workspace access applies. Disabling the owner pauses workspace
access but leaves direct grants in place.

| Project capability | Viewer | Editor | Owner |
| --- | --- | --- | --- |
| Read | Yes | Yes | Yes |
| Write and run | No | Yes | Yes |
| Share | No | No | Yes |

Check the [operation-specific rules](docs/accounts.md) too. For example,
an MCP client with edit access can change only notes written by agents.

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
the `HARBOR_USERNAME` and `HARBOR_PASSWORD` secrets. Tagging uses
the `README_SYNC_DEPLOY_KEY` deploy key. The tag rulesets let that key create `v*`
tags, but not move or delete them.

### Record release evidence

1. [Verify the signed release](docs/hosting.md#verify-a-release). Record the tag,
   commit, release workflow link and verified image digest together. For a
   reused image, keep the link to the run that smoke-tested that digest.
2. On an authorized deployment, look up the image by its verified digest
   reference. Compare its local image ID with the `Image` field of the running
   web service, all workers and each emulator. A matching `latest` tag alone cannot tell you
   which image a container started from.
3. For matching containers, compare the settings with the release's
   `docker-compose.yml`. Check that worker and emulator networking is disabled,
   the root filesystem is read-only, all capabilities are dropped and
   `no-new-privileges` is set. Compare memory, CPU and process limits too.
4. Record differences and any checks you could not make. Keep credentials
   and environment dumps out of the record. A passing Compose file test
   establishes configuration only, not the state of a running container.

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
