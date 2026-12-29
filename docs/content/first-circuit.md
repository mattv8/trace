# Create your first circuit

Design a 5 V door indicator with a reed switch and a red LED. The example assumes the switch contacts close when the door opens. If yours work the other way around, tell your agent.

## 1. Give the agent the task

Send this prompt after [checking the connection](/docs/connect/):

```text
Create a draft in Trace called door-indicator. Use a separate 5 V supply on J1 and a reed switch on J2. The switch closes when the door opens. Light a red LED when the switch closes. Keep the circuit completely separate from mains wiring.

Ask me about missing part numbers before choosing a resistor. Check the pin assignments against the datasheets. Generate a preview, run the board checks and send me the project link with any unresolved findings.
```

Answer the agent's questions before it creates the design. If you have parts on hand, you can offer photos for system notes so future projects can use your preferences. You can read and edit them later from **System notes…** in the menu.

## 2. Open the project

Open the link and select **Schematic**. Trace the path from the supply through the switch, resistor and LED. Opening the switch should break the path.

![Door indicator schematic with supply and switch connectors, resistor and LED](shot:schematic)

## 3. Refresh renders

On the **Projects** page, select **Render out of date** or **Render failed** on a project card to update that project's renders directly. Inside a project, select **Update renders** to refresh the current project's renders.

![Projects page showing a project with an out-of-date render](shot:projects)

## Next

- [Inspect the schematic](/docs/schematic/)
- [Review checks](/docs/checks/)
- [Ask for a change](/docs/prompts/)
