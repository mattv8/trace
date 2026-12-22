# Trace

Trace turns a versioned circuit description into editable KiCad projects. A
browser workspace shows schematic and PCB previews, checks, simulation results
and downloadable files. An MCP server lets compatible clients inspect and edit
designs.

## Get started

For the packaged stack, follow [Docker setup](docs/hosting.md). It includes
KiCad, ngspice, the web workspace and the firmware tools.

For a local source checkout, install Python 3.12 or newer, [uv](https://docs.astral.sh/uv/),
Node.js 22.12 or newer, and KiCad 10 with its footprint libraries. Install
ngspice for supported simulations.

```sh
uv sync --frozen
npm --prefix apps/web ci
npm --prefix apps/web run build
uv run tracecad demo
uv run tracecad worker
```

Leave the worker running. In another terminal, run `uv run tracecad serve` and
open [the LED circuit](http://127.0.0.1:8300/#/projects/led-circuit). Wait for
the preview job, then inspect **PCB**, **Checks** and **Files**. A partial job
can still contain useful exports; check its findings before relying on them.

The CLI, worker and server must use the same `TRACE_HOME` (default `.trace` in
the current directory). For a custom KiCad installation, set `KICAD_CLI`,
`KICAD10_FOOTPRINT_DIR` and `KICAD10_3DMODEL_DIR` as needed. Missing footprints
produce approximate review pads; installing libraries later requires a new
revision. `demo` skips existing projects.

## Work with a design

Use `tracecad mcp` for a local stdio MCP server, or connect a compatible client
to `https://your-host/mcp` using Streamable HTTP and OAuth or a personal bearer
token. [Hosted accounts](docs/accounts.md) are invitation-only. New projects
are private until the owner shares them. Use `design_schema` before `project_create`.
Edits require the current revision ID as `expected`; on conflict, inspect the
new head and reapply the intended change. `project_restore` creates a new head
from an earlier revision, and `project_evidence` records decisions, sources
and unresolved questions. For client configurations, read-only connection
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
