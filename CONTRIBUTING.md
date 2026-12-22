# Contributing to Trace

Use synthetic designs and credentials in tests. Do not commit tokens, local
stores, firmware binaries, generated outputs or private deployment details.
Open pull requests against `development`.

## Development

The root Compose file runs the packaged stack locally; see the
[Docker setup](docs/hosting.md). Use the native uv/npm workflow below for
hot reload.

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

Set `TRACE_TEST_DATABASE_URL` to a disposable PostgreSQL 16 database to run
the account integration tests. The test role needs permission to create and
drop schemas. CI provides its own service. Never point tests at hosted data.
Set `KICAD_CLI` and `KICAD10_FOOTPRINT_DIR` to include native KiCad tests.
Adapter-specific prerequisites and checks are in [MCU](docs/mcu.md),
[Renode](docs/renode.md) and [ESP32](docs/esp32-lab.md). For browser checks,
serve the seeded store on port 18300 and run
`uv run --with playwright==1.66.0 python tests/browser_smoke.py` with matching
Chromium and WebKit installations.

Report which checks ran and distinguish simulated results from native tool and
physical hardware evidence. See the [hosting reference](docs/hosting.md) for
storage and deployment considerations.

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
