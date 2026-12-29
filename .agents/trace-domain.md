# Trace design and review context

Update the [user guides](docs-style-guide.md) with new features. Show real
results from the same revision as the board in each Lab screenshot.

- Trace regenerates native KiCad files from its versioned design; it does not
  import manual KiCad edits. Mutations use an expected revision and a restore
  creates a new revision rather than moving history backward.
- Missing footprints fall back to approximate review pads. Generated schematic
  pins are passive, routing is limited, and a preview or partial job is not
  evidence of successful ERC, DRC, complete routing or fabrication readiness.
  Inspect the actual job findings and artifacts.
- Lab models are bounded approximations. Distinguish calculations, SPICE
  simulations, instruction emulation and physical measurements. The garage
  controller stays a draft until its owner has signed off a package and
  measured the first board. Agents write up risks and never sign.
- Check exact component datasheets, footprint pin mappings, reset and boot
  states, isolation boundaries, RF keepouts and manufacturing constraints when
  relevant. Missing evidence remains unverified; an exported file is not an
  electrical safety or manufacturing certification.
- Local MCU, Renode and QEMU adapters execute trusted inputs only. Their
  isolation and modeled peripherals differ; consult the adapter documentation
  before interpreting results.
