# Explore Firmware Lab

Firmware Lab runs an uploaded program on a virtual device and shows its recorded behavior. It emulates firmware; it doesn't measure a physical chip.

## 1. Open Firmware

Open a project with a supported microcontroller and choose **Lab → Firmware**. Check the device name before you choose **Upload firmware**. Use only firmware you trust.

Supported u-blox modules include NINA-W106-00B and NINA-W106-10B. Emulation
doesn't verify their physical boot or radio behavior.

Agents can also upload compiled firmware directly from disk with a short-lived, single-use upload link. Raw 8 and 16 MiB images are supported, and unchanged parts are skipped when the project's access allows it.

![The U1 device of an example project with Upload firmware and no runs yet](shot:firmware)

## 2. Review a run

If **Scenarios** is empty, use **Copy prompt** to ask your agent for a test. Once a run finishes, select it under **Runs** and compare the pin states and serial output with what you expected.

Scroll to **Checks**. In this example, the firmware drove GPIO27 low about 349 ms after power-on and kept it low. The **quiet** check passed because observation began at 1.5 s. It doesn't establish the voltage during startup. If a pin feeds back into the firmware, uncertainty on that pin can affect other checks too.

![Five passing checks with GPIO27’s uncertainty ending before observation](shot:firmware-checks)

After a design change, firmware is bound to its previous revision. Ask your agent to inspect whether it can be reused on the new revision.
Your agent can also reuse firmware from another project with the same owner. The device shows
**Reused from ...** when the source is readable; otherwise its provenance is redacted.
Scenarios with mismatched pins or signals are skipped and reported rather than copied.

## 3. Interpret stored evidence

Expand **Stored firmware records**, then **Scenarios and checks**. An ESP32 fault marked **Diagnostic only** has no defined outcome. Resetting only the PRO CPU leaves the APP CPU running while its program may change. The record must include that case if declared, but it never counts as a pass. Check the observations even when the gate says **Recorded**.

![The PRO-only reset under Scenarios and checks, with the failed modelled check still visible](shot:diagnostic-reset)

For a networked run, a project can provide its own committed production build profile. The [ESP32 guide](https://github.com/mattv8/trace/blob/development/docs/esp32-lab.md#build-the-production-firmware) shows how to build the image and store the result.

## 4. Ask for a hosted experiment

Ask your agent to check what the hosted emulator supports. A timed UART test sends bytes to UART0 at 115200 baud and checks the response after the last byte. A closed loop lets the simulated circuit change what the program does. A recorded replay repeats earlier outputs even if the simulated supply dips.

The simulated WebSocket peer can report a DNS lookup, upgrade, GPIO change and reconnect. A later GPIO change alone doesn't prove what caused it. Experiments don't count toward qualification.

## 5. Make room for another run

Open **Account** and find **Firmware storage**. Your projects share the limit. Select finished records from one project, then **Review deletion**. Check the estimated space and project name before you permanently delete them.

![Firmware storage showing the owner’s available space and one recording selected for deletion](shot:firmware-storage)

Running jobs and qualification records stay protected. An interrupted run stays unknown. Raising the time limit won't free space.

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
