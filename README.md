# <img src="apps/web/public/favicon.svg" width="32" alt=""> Trace

Describe a circuit to your AI agent, then open Trace in your browser to
review the schematic, inspect the board and run simulations. You can
[download the project](https://trace.visnovsky.us/docs/files/) and edit it in KiCad.

[![Simulated voltage drop on an example controller board in Trace’s 3D View](docs/shots/results-dark.webp)](https://trace.visnovsky.us/docs/results/)

This example board is a draft. The colors show calculated voltage drop while it
switches a relay. **Don’t fabricate or power this board.**

## Get started

1. Open your Trace workspace or [run Trace with Docker Compose](https://trace.visnovsky.us/docs/hosting/) ([local instructions](docs/content/hosting.md)).
2. [Connect your agent](https://trace.visnovsky.us/docs/connect/) from **Connect AI harness…** in the app menu.
3. [Build a door indicator](https://trace.visnovsky.us/docs/first-circuit/) with a reed switch and an LED. Start with this prompt:

   > I want a red LED to light when a door is open. I have a 5 V
   > supply and a reed switch. Keep the indicator separate from mains wiring.
   > What do you need to know before you draw the schematic?

Use [Checks](https://trace.visnovsky.us/docs/checks/) to find routing and
clearance problems, and its [engineering review](https://trace.visnovsky.us/docs/review/)
to see why a warning is still open and who has to act. In
[Lab](https://trace.visnovsky.us/docs/lab/), you can try different operating
conditions and see how the circuit model responds.
Verify the parts, wiring and layout independently before building a board.

[All guides](https://trace.visnovsky.us/docs/) · [Example prompts](https://trace.visnovsky.us/docs/prompts/) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE) · [Espressif footprint license](tracecad/footprints/README.md)
