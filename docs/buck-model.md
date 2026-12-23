# LMR36510A transient model compatibility spike

## Averaged model used by the lab

The built-in garage circuit model uses an averaged current-mode buck model to simulate the supply
and startup across component corners. It does not show switching ripple, EMI,
or loop stability. TI's switching model did not run in the ngspice probe below.

The garage-controller draft specifies **LMR36510ADDAR**, the A variant. TI
offers the [LMR36510A PSpice unencrypted transient model, SNVMBX9 Rev. A](https://www.ti.com/lit/zip/SNVMBX9)
on its [LMR36510 product page](https://www.ti.com/product/LMR36510). This is
not the separately listed FA model, SNVMBY0.

## Result

The unmodified TI model did **not** run in the tested `trace-local:dev` image
with ngspice 42. Both default mode and explicitly enabled PSpice compatibility
mode failed before a transient was produced. The failure included switch-model
type-mismatch warnings and a nested-brace parameter-expression syntax error,
followed by an undefined-parameter fatal error. Compatibility mode was
confirmed by ngspice's `Compatibility modes selected: ps` message. This is a
failure of this particular test, not proof that the model cannot run in other
versions or simulators.

The downloaded ZIP had SHA-256
`8d08e4990f5d2a681f9dffb0e5253c5fa054a32e965e1d35626844e1bb0008d8`.
Its `LMR36510A_TRANS.LIB` had SHA-256
`f0860152779a7e061b0cfb096bbc30715ae924d8efd442933c06d36f195a1118`.
The library identifies itself as Final 1.10, dated 12 February 2020, for
PSpice 16.2.0.p001. Its subcircuit pin order is AGND, BOOT, EN, FB, PG, PGND,
SW, VCC, VIN. It uses PSpice behavioral expressions, parameters and VSWITCH
models. TI's notes say temperature effects are not modeled.

No model-backed Trace CLI or web capability is provided by this spike. In
particular, no successful switching waveform, output voltage, startup time,
stability or hardware-safety result was established. A compatible simulation
would still need validation against the real design, component tolerances,
capacitor bias derating, parasitics, thermal behavior and measurements.

## Provenance and permissions

The archive includes a copyright notice reserving TI's rights and an as-is
disclaimer. The archive listing did not include a separate license file; this
does not establish a right to redistribute or modify the model. Review the
applicable [TI copyright terms](https://www.ti.com/legal/terms-conditions/copyright.html)
and any terms accompanying your download before use. Obtain the model directly
from TI; do not commit, bundle, mirror or redistribute it based on this
document. TI notes that compatibility outside its targeted simulators is not
guaranteed in its [model import FAQ](https://e2e.ti.com/support/tools/simulation-hardware-system-design-tools-group/sim-hw-system-design/f/simulation-hardware-system-design-tools-forum/692613/faq-tina-spice-note-about-encrypted-models-and-importing-models-from-one-simulator-to-another).

## Reproduce the failed compatibility probe

The following uses only a locally obtained, unmodified TI library and a
synthetic netlist. It requires Docker and the existing `trace-local:dev` image
containing ngspice and `timeout`. Use a scratch directory containing no
private files. The example assumes its absolute path is in `WORK`, and that
`LMR36510A_TRANS.LIB` was extracted there from the TI archive. Verify its hash
against the value above; another revision may behave differently. Do not use an
untrusted model: SPICE inputs can contain commands or references to other
files, and isolation is not a guarantee of safety.

Create `buck-spike.cir` in `WORK`:

```spice
LMR36510A 3.3V nominal isolated buck compatibility probe
.include /inputs/LMR36510A_TRANS.LIB
V1 vin 0 20
CIN vin 0 2.42u
CVCC vcc 0 1u
CBOOT boot sw 100n
L1 sw out 22u
COUT out 0 66u
RFB1 out fb 100k
RFB2 fb 0 43.2k
RLOAD out 0 33
XU1 0 boot vin fb pg 0 sw vcc vin LMR36510A_TRANS
.tran 100n 2m
.print tran v(out)
.end
```

This is a simplified nominal buck probe, not TI's reference schematic or the
complete garage controller. It uses a 20 V ideal source, ideal capacitors,
22 µH inductor, 100 kΩ/43.2 kΩ feedback and 33 Ω load. EN is tied to VIN and
PG is unconnected. It excludes input protection, the power mux and USB,
realistic component losses, and all other controller loads.

Create `spinit` in `WORK` containing the following two lines:

```text
* user init
set ngbehavior=ps
```

Then run the following from a shell where `WORK` is set to the absolute scratch
directory path:

```sh
docker run --rm --network none --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=32m --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 64 --memory 512m --cpus 1 \
  --env SPICE_USERINIT_DIR=/inputs --entrypoint /bin/sh \
  --mount "type=bind,src=$WORK/LMR36510A_TRANS.LIB,dst=/inputs/LMR36510A_TRANS.LIB,readonly" \
  --mount "type=bind,src=$WORK/buck-spike.cir,dst=/inputs/buck-spike.cir,readonly" \
  --mount "type=bind,src=$WORK/spinit,dst=/inputs/.spiceinit,readonly" \
  trace-local:dev -c 'cd /tmp && cp /inputs/.spiceinit /tmp/.spiceinit && timeout 30 ngspice -b /inputs/buck-spike.cir'
```

The observed exit status was 1, with `Compatibility modes selected: ps` and
the nested-brace syntax and undefined-parameter errors. Confirm the mode
message: simply placing a file in a home directory did not enable the mode in
the initial test. An empty init file reproduces the default-mode failure, but
must report `No compatibility mode selected`. No network or host project
directory is mounted into the container. Remove the downloaded model from
scratch when finished, according to the applicable terms.
