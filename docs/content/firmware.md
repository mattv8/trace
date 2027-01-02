# Explore Firmware Lab

Firmware Lab emulates firmware on a virtual device; it doesn’t measure a physical chip.

## 1. Open Firmware

Open a supported project and choose **Lab → Firmware**, then **Upload firmware**. Use only trusted firmware.

For the **ESP32-C6-MINI-1-N4**, upload a 4 MiB flash image or the bootloader, partition table and application files. See the [ESP32-C6 reference](https://github.com/mattv8/trace/blob/development/docs/firmware-lab.md#esp32-c6). For the **STM32F411CEU6**, upload one `.elf` file or raw `.bin` flash image; see the [STM32F4 reference](https://github.com/mattv8/trace/blob/development/docs/firmware-lab.md#stm32f411ceu6). For either, run a saved scripted scenario from **Scenarios** once your agent writes it; there's no live bench or manual input. The screenshots use a classic ESP32.

![The U1 classic ESP32 device with Upload firmware and no runs yet](shot:firmware)

## 2. Explore the classic ESP32 live bench

Choose **Power on** for the live bench. In **Board I/O**, hold button cards, choose **Restart**, or adjust analog sliders. **Serial output** streams firmware text. Under **Pins → Show**, pick **Last 10 s** or **Last 60 s**. **Power off** restores the idle panel.

![The live bench with Board I/O cards, Serial output and live Pins](shot:firmware-live)

## 3. Review a run

Select a run under **Runs**. Compare **Pins** with your expectations, then review **Checks**. Here, the **quiet** check starts at 1.5 s, so it doesn’t establish the startup level.

![Five passing checks with GPIO27’s uncertainty ending before observation](shot:firmware-checks)

A failed qualification run blocks the PCB package until an identical test passes or an editor records an override. An override leaves the failure visible. Missing or unfinished tests don’t block it; the package checklist says firmware is not verified.

After a design change, ask your agent to reuse firmware and compatible scenarios on the new revision.

## 4. Interpret stored evidence

Expand **Stored firmware records**, then **Scenarios and checks**. An ESP32 fault marked **Diagnostic only** has no defined outcome and never counts as a pass. Check the observations even when the gate says **Recorded**.

![The PRO-only reset under Scenarios and checks, with the failed modelled check still visible](shot:diagnostic-reset)

## 5. Make room for another run

In **Account → Firmware storage**, owners can select finished recordings and choose **Review deletion**. Check the project before permanently deleting them. Running jobs and qualification records stay protected.

![Firmware storage showing the owner’s available space and one recording selected for deletion](shot:firmware-storage)

## Next

- [Run a scenario or hosted experiment](https://github.com/mattv8/trace/blob/development/docs/firmware-lab.md#run-a-scenario)
- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
- [Download project files](/docs/files/)
