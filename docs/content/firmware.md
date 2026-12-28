# Explore Firmware Lab

Firmware Lab runs an uploaded program on a virtual device and shows its recorded behavior. It emulates firmware; it doesn't measure a physical chip.

## 1. Open Firmware

Open a project with a supported microcontroller and choose **Lab → Firmware**. Check the device name before you choose **Upload firmware**. Use only firmware you trust.

![The garage controller’s U1 device with Upload firmware and no runs yet](shot:firmware)

## 2. Review a run

If **Scenarios** is empty, use **Copy prompt** to ask your agent for a test. Once a run finishes, select it under **Runs** and compare the pin states and serial output with what you expected.

After a design change, firmware is bound to its previous revision. Ask your agent to inspect whether it can be reused on the new revision.

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
