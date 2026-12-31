# Explore Firmware Lab

Firmware Lab runs a program on a virtual device. It emulates firmware; it doesn’t measure a physical chip.

## 1. Open Firmware

Open a project with a supported microcontroller and choose **Lab → Firmware**, then **Upload firmware**. Use only firmware you trust.

The centered **No firmware runs yet** panel fills the bench until you select a run. The device offers **Power on**, **Record** and **Scenarios**. **Copy prompt** asks your agent for a test. Titles and summaries don’t change test identity.

![The U1 device of an example project with Upload firmware and no runs yet](shot:firmware)

## 2. Explore the live bench

Choose **Power on** for the live bench. In **Board I/O**, hold button cards, choose **Restart**, or adjust analog sliders and presets. **Serial output** streams firmware text. Under **Pins → Show**, pick **Last 10 s** or **Last 60 s**. **Power off** restores the idle panel.

On very wide screens, **Board I/O**, **Serial output** and **Pins** sit in three columns below the live power bar. **Board I/O** and **Serial output** stay visible as you scroll.

![The live bench with Board I/O cards, Serial output and live Pins](shot:firmware-live)

## 3. Review a run

Select a run under **Runs**. Compare **Pins** with what you expected, then review **Checks** below it. On wide screens, checks use two columns. Replay **Board I/O** tiles are compact horizontal readouts; an empty ended or restricted **Serial output** collapses.

In this example, the **quiet** check began at 1.5 s; it doesn’t establish the voltage during startup.

![Five passing checks with GPIO27’s uncertainty ending before observation](shot:firmware-checks)

A failed qualification run blocks the PCB package until an identical test passes or an editor records an override. An override leaves the failure visible. Missing or unfinished tests don’t block it; the package checklist says firmware is not verified.

After a design change, ask your agent to reuse firmware and compatible scenarios on the new revision.

## 4. Interpret stored evidence

Expand **Stored firmware records**, then **Scenarios and checks**. An ESP32 fault marked **Diagnostic only** has no defined outcome and never counts as a pass. Check the observations even when the gate says **Recorded**.

![The PRO-only reset under Scenarios and checks, with the failed modelled check still visible](shot:diagnostic-reset)

## 5. Ask for a hosted experiment

Ask your agent about hosted experiments. These don’t count toward qualification. The [Firmware Lab reference](https://github.com/mattv8/trace/blob/development/docs/firmware-lab.md) lists their limits.

## 6. Make room for another run

In **Account → Firmware storage**, owners can select finished recordings and choose **Review deletion**. Check the project before permanently deleting them. Running jobs and qualification records stay protected.

![Firmware storage showing the owner’s available space and one recording selected for deletion](shot:firmware-storage)

## Next

- [Simulate a circuit](/docs/lab/)
- [Read Lab results](/docs/results/)
- [Download project files](/docs/files/)
