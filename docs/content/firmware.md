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

## 3. Interpret stored evidence

Expand **Stored firmware records**, then **Scenarios and checks**. An ESP32 fault marked **Diagnostic only** has no defined outcome. Resetting only the PRO CPU leaves the APP CPU running while its program may change. The record must include that case if declared, but it never counts as a pass. Check the observations even when the gate says **Recorded**.

![The PRO-only reset under Scenarios and checks, with the failed modelled check still visible](shot:diagnostic-reset)

For a networked run, a project can provide its own committed production build profile. The [ESP32 guide](https://github.com/mattv8/trace/blob/development/docs/esp32-lab.md#build-the-production-firmware) shows how to build the image and store the result.

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
