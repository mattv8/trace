# Trace user guides

Write for someone working on a circuit. Start with the outcome, use the
labels in Trace and say how to check the result. Put one task on each page,
aim for fewer than 400 words and link to the next task. Keep build details
and operator instructions out of public pages.

- Add `docs/content/<slug>.md` to `docs/nav.json` in reading order. Use a
  single `# Title`, `## 1. Action` headings for steps and a `## Next` list
  with `/docs/<slug>/` links. Use fenced blocks for copyable prompts.
- Include a real screenshot for every UI walkthrough, just below the step
  it illustrates. Use `![What to look for](shot:slug)` on its own line.
  Capture the same view as `docs/shots/slug-light.webp` and `slug-dark.webp`.
  Refresh both when the UI changes. Only text-only guides belong in the
  screenshot exemptions in `docs/site/generator.js`.
- Use a clean local store and example projects. Capture the app viewport
  without browser chrome (1360 × 830 CSS pixels at 1.25× for the current
  set). Wait for fonts, renders and results to finish. Check both files for
  readable labels, private paths, account details and credentials.
- For the 3D results view use the [full example fixture](../examples/garage-controller/simulation/README.md),
  run `door-command` at `nominal`, then wait for copper fields. Keep the
  legend visible. Call these values calculated, never measured.
- Reuse the Trace mark, fonts and colors. Run the [guide checks](../CONTRIBUTING.md#user-guides)
  and follow every changed link from the README.
