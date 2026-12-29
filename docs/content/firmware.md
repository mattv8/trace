# Explore Firmware Lab

Firmware Lab runs an uploaded program on a virtual device and shows its recorded behavior. It emulates firmware; it doesn't measure a physical chip.

## 1. Open Firmware

Open a project with a supported microcontroller and choose **Lab → Firmware**. Check the device name before you choose **Upload firmware**. Use only firmware you trust.

![The U1 device of an example project with Upload firmware and no runs yet](shot:firmware)

## 2. Review a run

If **Scenarios** is empty, use **Copy prompt** to ask your agent for a test. Once a run finishes, select it under **Runs** and compare the pin states and serial output with what you expected.

Scroll to **Checks**. In this example, the firmware drove GPIO27 low about 349 ms after power-on and kept it low. The **quiet** check passed because observation began at 1.5 s. It doesn't establish the voltage during startup. If a pin feeds back into the firmware, uncertainty on that pin can affect other checks too.

![Five passing checks with GPIO27’s uncertainty ending before observation](shot:firmware-checks)

After a design change, firmware is bound to its previous revision. Ask your agent to inspect whether it can be reused on the new revision.
Your agent can also reuse firmware from another project with the same owner. The device shows
**Reused from ...** when the source is readable; otherwise its provenance is redacted.
Scenarios with mismatched pins or signals are skipped and reported rather than copied.

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
