# Explore Firmware Lab

Firmware Lab runs an uploaded program on a virtual device and records its behavior. It emulates firmware; it doesn’t measure a physical chip. Using it is optional: chips without firmware don’t block a PCB package.

## 1. Open Firmware

Open a project with a supported microcontroller and choose **Lab → Firmware**. Check the device name, then choose **Upload firmware**. Use only firmware you trust.

Agents can also upload compiled firmware directly from disk with a short-lived, single-use upload link. Raw 8 and 16 MiB images are supported, and unchanged parts are skipped when the project's access allows it.

![The U1 device of an example project with Upload firmware and no runs yet](shot:firmware)

## 2. Review a run

If **Scenarios** is empty, use **Copy prompt** to ask your agent for a test. Select a finished run under **Runs** and compare its pin states and serial output with what you expected.

Scroll to **Checks**. Here the firmware drove GPIO27 low about 349 ms after power-on. The **quiet** check passed because observation began at 1.5 s; it doesn’t establish the voltage during startup.

![Five passing checks with GPIO27’s uncertainty ending before observation](shot:firmware-checks)

A failed qualification run blocks the PCB package until an identical test passes or an editor records an override with a reason, even after you replace the firmware. An override leaves the failure visible. Missing or unfinished tests don’t block it, and the package checklist says that the firmware is not verified.

After a design change, ask your agent to reuse the firmware on the new revision. It can also reuse firmware from another project with the same owner. Scenarios with mismatched pins are skipped and reported.

## 3. Interpret stored evidence

Expand **Stored firmware records**, then **Scenarios and checks**. An ESP32 fault marked **Diagnostic only** has no defined outcome and never counts as a pass. Check the observations even when the gate says **Recorded**.

![The PRO-only reset under Scenarios and checks, with the failed modelled check still visible](shot:diagnostic-reset)

## 4. Ask for a hosted experiment

Ask your agent what the hosted emulator supports, such as timed UART input, a closed loop with the simulated circuit or a simulated WebSocket peer. Experiments don’t count toward qualification. The [Firmware Lab reference](https://github.com/mattv8/trace/blob/development/docs/firmware-lab.md) lists their limits.

## 5. Make room for another run

Open **Account** and find **Firmware storage**. Your projects share the limit. Owners can delete finished recordings from active and archived projects. Select finished records from one project, then **Review deletion**. Check the project name before you permanently delete them. Running jobs and qualification records stay protected.

![Firmware storage showing the owner’s available space and one recording selected for deletion](shot:firmware-storage)

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
- [Download project files](/docs/files/)
