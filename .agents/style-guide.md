# Trace web style guide

For each change to a user workflow, update its [public guide and screenshots](docs-style-guide.md)
in light mode and dark mode. Check labels against the running app.

Use this guide to review a change to the Trace web UI (`apps/web`). It is a review aid, not a
replacement for the source. Mark each applicable checklist item **Pass**, **Fail** or **N/A**.
Report each failure with its user impact and an exact `path:line`. Separate a required contract
from a known gap, and do not turn a gap into a convention.

## Purpose and authority

Resolve conflicts in this order: the implementation and its tests (`apps/web/src/**/*.test.ts`,
`tests/browser_smoke.py`), then `styles/tokens.css`, then `styles/base.css` and
`styles/primitives.css`, then this guide. The shell has one full-bleed 35px chrome `#app-bar` and a
desk-row `#view-tabs` with a centred inset-chip `.tab-group` tray, an optional standalone
`#lab-part-switch` tray beside it on Lab, and a flat right-aligned `#inspector-toggle` on `--color-desk`. Rounded `#objects-panel` (docked flush left, with no tool rail), the view
pane and `#inspector` sit on `--color-desk` with 9px (`--gutter`) gutters. `#canvas-tools` and the floating
`#canvas-layers` sit over the canvas. Copy no
vendor's assets or branding, except the monochrome agent icons with their notice in
`apps/web/public/licenses/agent-icons.txt`, and the 16px monochrome GitHub Octicon on the
"Continue with GitHub" and "Link GitHub account" buttons, with its notice in
`apps/web/public/licenses/octicons.txt`.

## Source map

- `apps/web/src/styles/` (`fonts.css`, `tokens.css`, `base.css`, `primitives.css`) and
  `apps/web/public/fonts/` (font files and licence texts).
- `apps/web/src/styles/tokens.css`: `--term-*` colours for the firmware serial terminal.
- `apps/web/src/theme.ts`, `apps/web/index.html`, `apps/web/src/kicadColors.ts`: appearance
  preference, first-paint script, `adaptSvgForLightGround()`.
- `apps/web/src/main.tsx`, `apps/web/src/style.css`: style import order, shortcuts, shell layout.
- `apps/web/src/accounts/`: sign-in gate, shared management parts (`shared.tsx`), and the Account,
  Share and Administration pages.

## Fixed hooks

- Names: "Project views" holds every tab and "Add view". Tabs: "Files", "Schematic", "Layout",
  "3D View", "Components", "Nets", "BOM", "Lab", "Checks…", "Notes…". Buttons "Inspector", "Objects", "Layers"
  and "Update renders" are fixed; no new control may take the exact name "Layers", "Objects" or
  "Inspector". Share opens from `#app-menu` → "Share project…".
- "Lab" is a fixed tab, after "3D View" and before "Checks…"; it is not offered in "Add view".
- "Checks…" and "Notes…" carry their counts after the name. Checks and Notes are open by default,
  closable and offered in "Add view". The Checks count is what is open and needs an action (`checksActionBadge`):
  release blockers first, then error findings. Its accessible name says what it counts, and it is hidden at 0.
  Blockers and errors are fail. The notice in the app bar names the same count, for example "2 blockers" or "1 error".
- Ids: `#app-bar`, `#brand-home`, `#project-home`, `#project-home-status`, `#project-list`, `#view-tabs`, `#app-menu`, `#revision-picker`, `#theme-switch`, `#inspector`, `#inspector-peek`,
  `#objects-panel`, `#net-list`, `#canvas-tools`, `#canvas-layers`, `#canvas-status`, `#zoom-controls`, `#finding-table`,
  `#finding-list`, `#lab-panel`, `#lab-title`, `#files-title`, `#checks-title`, `#checks-master-detail`,
  `#job-history-body`, `#error-banner`, `#render-status`, `#render-status-banner`,
  `#update-renders`, `#layer-list`, `#display-options`, `#layout-hint`, `#layout-status`,
  `#flip-board`, `#measure-distance`, the `#package-*` ids, `#account-panel`, `#share-panel`,
  `#admin-panel`, `#admin-views`, `#account-archived`, `#share-archived-state`,
  `#inspector-toggle`, `#viewer-render-update`, `#share-access`, `#share-access-level`,
  `#share-access-summary`, `#share-access-confirm`, `#share-copy-link`, `#share-member-picker`,
  `#share-member-options`, `#share-picker-status`, `#share-picked`, `#share-notify`, `#share-status`,
  `#share-transfer`, `#share-transfer-open`, `#share-transfer-form`, `#project-filter`,
  `#project-list-empty`, `#project-facts`, `#project-compare`, `#project-runs`,
  `#project-revisions`, `#project-revision-list`, `#project-status`, `#project-status-list`,
  `#account-github-choice`, `#account-github-result`,
  `#admin-github-requests` and `#admin-github-request-list`.
- Canvas and Inspect mini-panel hooks: `#objects-trigger` and `#layers-trigger` in `#canvas-tools`; `#canvas-layers` with
  `#layers-simulation-shown`, `#layers-quantity`, `[data-canvas-layer-mark]` (each Simulation mark), `#view-open-visualization`,
  `#layers-open-lab` and `#layers-open-simulation`; `[data-model-layer]` (`board`, `components`) and `#model-hidden-note` with
  `#model-show-both`; `#canvas-status` (the status line at the top left of the canvas); `#inspector-checks` and `#inspector-bom`
  (canvas tabs only), with `#inspector-open-checks`, `#inspector-open-bom`, `#inspector-bom-filter`, `#inspector-bom-list`,
  `[data-mini-finding]`, `[data-bom-line]` and `[data-bom-ref]`.
- Lab ids: `#lab-part-switch`, `#lab-firmware-part`, `#lab-circuit-part`, `#lab-new-simulation`,
  `#lab-result-list`, `#lab-current-results`, `#lab-older-results`, `#lab-about-model`, `#firmware-run-list`,
  `#firmware-older-runs`, `#firmware-run-detail`, `#lab-io`, `#lab-board`, `#firmware-serial`,
  `#firmware-gpio-lanes`, `#firmware-readout`, `#firmware-run-list-items`,
  `#lab-firmware-evidence`, `#lab-firmware-records`, `#lab-firmware-bench`,
  `#lab-firmware-instrument`, `#lab-firmware-idle`, `#lab-circuit-sidebar`, `#lab-result-header`,
  `#lab-firmware-devices`, `#firmware-run-columns`.
- Scope hooks: `#lab-scope-header`, `#lab-scope-tools`, `#lab-scope-controls`, `#lab-scope-body`
  (`[data-has-legend]`), `#lab-scope-stage`, `#lab-channel-grid`, and `#lab-signal-group`
  (`[data-open]`). Readout rows use `[data-lab-position]` and `[data-has-direction]`.
- The named `lab-scope` container uses a 240px docked left channel rail at 760px and wider;
  600–759px uses a two-column instrument deck above the chart. At 500–599px the deck stays
  two-column, hides `.lab-channel-remove`, and visually clips `.lab-trigger-prefix`. Below 500px
  it becomes one column with two-row controls. Coarse pointers use 44px touch targets, hide
  `.lab-channel-remove` at 500–759px, and wrap controls below 700px. The 45px title strip
  matches `#lab-bench-board .field-board-title`.
- Route hooks: `#route-details`, `#route-supply-details`, `#route-return-details`, `[data-route-rule]`, `[data-route-summary]`, `[data-route-action]`,
  `[data-route-highlight]`, `[data-route-halo]`, `[data-route-via]`,
  `[data-route-endpoint]` and `[data-route-outline]`.
- Lab purpose and provenance hooks: `#lab-bench-purpose`, `#lab-run-purpose`,
  `[data-bench-purpose]`, `[data-result-purpose]`, `[data-lab-purpose-notice]`,
  `#lab-device-provenance` and `[data-device-provenance]`. Device pins and controls: `[data-device-pins]`,
  `[data-device-pin]`, `[data-device-controls]` and `[data-device-control]`.
- Lab scope reading hooks: `#lab-scope-reading` (the overlay root, with `[data-reading-of]`), `#lab-scope-plot` (the plot that holds the chart and its reading), `#lab-reading-time` (the time tag), `[data-lab-reading]` (a card, by lane key), `[data-reading-signal]` (a row, by signal id), `[data-lab-crossing]` (the mark on a signal, by id), `[data-lab-cursor]` (`A`, `B` or `pointer`), `[data-reading-of]` (the reading, `A`, `B` or `pointer`) and `[data-signal-mark]` (a trace's number, shape or outline and letter, on its mark).
- Further scope trace end marks use `[data-lab-trace-end]`.
- Result header: `#lab-result-header` holds one `.lab-result-line`: `#lab-run-summary` (a live region, the
  source and age), `#lab-run-details-toggle` (a `.btn[data-variant='link']` "Run details" link button that shows the
  counts of model corrections and neutral parameter notes and opens **Run details** in `#inspector`), and `#lab-run-stress`, a single dot badge
  reading `N stress limit(s) exceeded` in `fail` tone or else `N stress limit(s) not verified` in `warning` tone,
  absent when every advisory is within its limit. Below it stand in full the compact one-line `.lab-notice` for
  `[data-lab-purpose-notice="diagnostic"]` and the server's adjustments (`Server adjusted: ...`), the `#lab-fault-replay`
  warning banner (`.banner[data-tone="warning"]`), the actionable `#lab-diagnostics` (warnings such as `outside_published`,
  missing and unknown range bases, and every non-`PARAMETER_RANGE` code), the generator and the stimulus. An unavailable run
  shows its inline open `#lab-limitations` here. `#inspector-lab-run` (**Run details**, Lab → Circuit only) holds `#lab-run-details`:
  `.kv` facts, `#lab-model-corrections`, `#lab-comparison`, grouped `#lab-parameter-notes`, `#lab-limitations` for runs that are not
  unavailable (`#lab-limitations-list`), and `#lab-device-provenance`.
- Checks: `#lab-checks` is the section with its heading; general circuits have the table `#lab-checks-table` (Check,
  Value, Allowed, Margin, Requirement), built-in circuits keep rows. `[data-check-name]` stays on every check.
- Component stress: `#lab-stress-advisories` is a sibling `.panel` below `#lab-checks`, labelled by
  `#lab-stress-advisories-heading` (`aria-labelledby="lab-stress-advisories-heading"`), with its title
  `#lab-stress-advisories-title` and the caveat `#lab-stress-caveat`. `#lab-stress-omitted` is the warning banner, its sentence wrapped in one `<span>`.
  `#lab-stress-advisories-table` is a `.data-table` with `data-reflow='cards'` and the columns Part, Peak, Allowed, Margin,
  Source; exceeded rows come first, then not verified, then within limit. Each row is `[data-stress-advisory]` with
  `[data-stress-status]` set to `exceeded`, `insufficient_data` or `within_limit`.
- Signals that are off stand behind `#lab-more-signals` ("2 more signals"; open: "Fewer signals").
- Lab checks and diagnostics: `[data-check-crossing]` (a delay check's crossing), `[data-diagnostic-ref]`, `[data-parameter]`
  (a parameter override in range) and `[data-range-basis]` (its basis). Device loading is `#lab-device-loading`, titled
  `#lab-device-loading-title`, with `[data-loading-ref]` per device and `[data-loading-state]`. It exists only while a
  device is `above_continuous`; a neutral diagnostic row never gets it.
- `#lab-field-status` stands in `#lab-bench-board`, above the legend.
- Record, one per device: `#lab-record-seconds-<ref>`, `#lab-record-note-<ref>` (also its error).
- Long records: `#lab-pin-span` (the select "Show" of the pins), `#firmware-serial-pages` (the form below the serial
  output) and `#firmware-serial-part` (its number).
- Runs that are not a result yet, in the part of Lab that is open: `#lab-open-runs`, `#lab-open-runs-title`, `#lab-open-runs-more`,
  `#lab-result-list-title`, `#lab-run-announce`. Time limit: `#lab-limit`, `#lab-limit-change`, `#lab-limit-minutes`,
  `#lab-limit-save`, `#lab-limit-cancel`, `#lab-limit-note`, `#lab-limit-error`, `#lab-limit-form` (an empty form beside
  `#lab-settings`, so that Enter in the input starts no simulation). `Lab` keeps one session for both parts. A part mounts
  the list and the limit only while it is open, so these ids exist once.
- Files hooks: `#files-package-card` (`[data-package-card-state]` running, checking, eligible, locked, sign-off or
  ready, `[data-package-scope]` assembly or bare_board), `#files-package-target` (the target summary),
  `#files-open-checks`, `#files-build-package`, `#files-build-disabled-reason`, `#files-package-downloads`,
  `#files-package-disclaimer`, `#files-package-open-count`, `#job-history`, `#job-files`, `#job-files-filter`, `#job-files-fallback`, `#job-files-pending`,
  `[data-file-group]`, `[data-files-layout]`, `[data-info-tip]` (each (i) popover). `[data-job-id]` on each file button
  names its source job.
- Checks hooks: `#checks-summary` holds the `tablist` "Checks stages" with the tabs `#checks-stage-kicad`,
  `#checks-stage-package`, each in its `[data-summary-part]` (kicad, package);
  `#checks-package-status`. Each tab has `aria-controls` for the panel of its stage: `#checks-findings-panel` for
  kicad, `#package-panel` for package. That panel is the `role="tabpanel"`, with
  `aria-labelledby="checks-stage-<stage>"` for the open stage. `#checks-kicad-retry` is a sibling of its tab,
  never inside it. One `sr-only` polite live span outside the `tablist` announces the KiCad result.
  `#checks-findings-header`, `#checks-review-header`, `#checks-review-title`, `#checks-read-only`,
  `#checks-review-master-detail`, `#checks-review-list` (`[data-review-group]`, `[data-review-item]` with
  `[data-review-state]` and `[data-review-why]`, `[data-review-list-toggle]`), `#checks-review-detail` (its title
  `#checks-review-detail-title`; `[data-review-section]`, with `[data-review-section="requirement"]` for "Required by", "Package profile", "Accepts" and "Rule from"), `#checks-review-loading`, `#checks-review-error`,
  `#checks-review-empty`, `#checks-rules`, `[data-rule-filter]`, `[data-rule-list-toggle]`. The parameter-range
  section of the detail is `[data-review-section="parameter-ranges"]`.
- Release package hooks, all in the package stage of Checks: `#package-panel` (`[data-package-state]`,
  `[data-package-phase]` running, checking, eligible, locked, recheck or ready, `[data-package-profile]`,
  `[data-package-scope]`), `#package-overview`, `#package-about`,
  `#package-summary`, `#package-blocker-groups` (`[data-blocker-group]` kicad, review, simulation, manufacturing, firmware or
  run; `[data-rules-profile]` names the profile of its rules), `[data-open-stage]`, `[data-gate-detail]`, `[data-action-*]`, `#package-passed`,
  `#package-run`, `#package-disabled-reason`, `#package-read-only`, `#package-submission-files`,
  `#package-submission-missing`, `#package-disclaimer`, `#package-excluded`, `#package-first-article`,
  `#package-firmware-qualification`, `#package-open-circuit-lab` and `#package-open-firmware-lab`.
  Evidence and gate hooks: `#package-lab-evidence` (`[data-gate-detail="lab-evidence"]`, `[data-lab-evidence]`),
  `[data-prerequisite]`, `[data-acts]`, `#package-release-paths` (`[data-gate-detail="release-paths"]`),
  `[data-gate-detail="termination"]` (its retry button is `[data-retry]`), `[data-action-needs]` and `[data-action-source]`
  (where a gate action's responsible person and source come from; a saved engineering disposition is `source` "disposition").
  The manufacturing target editor is `#package-target` (`[data-target-state]` rest, editing or saving,
  `[data-target-profile]`, `[data-target-scope]`, `#package-target-title`, `#package-target-about`,
  `#package-target-summary`, `#package-target-change`, `#package-target-busy`, `#package-target-pending`,
  `#package-target-error`, `#package-target-conflict`). Its form is `#package-target-form`
  (`#package-target-profile`, `#package-target-vendor`, `#package-target-vendor-hint`, `#package-target-scope`,
  `#package-target-scope-assembly`, `#package-target-scope-bare-board`, `#package-target-scope-hint`,
  `#package-target-consequence`, `#package-target-unchanged`, `#package-target-save`, `#package-target-cancel` and `#package-target-discard`).
  With PCBWay it adds `#package-target-process`, `#package-target-copper-weight`, `#package-target-mask-color`,
  `#package-target-pcbway-hint` and, at rest with an open choice, `#package-target-undecided`. The pad spacing details in the findings table and Engineering notes are `[data-pad-spacing]`
  (the reference) with `[data-pad-spacing-status]` (`below`, `depends` or `unverified`) and one `[data-pad-spacing-limit]` per limit;
  its `[data-open-stage="package"]` button opens the release package stage.
  `#package-target-status` is an `sr-only` polite live span mounted in the app shell outside `Checks`, so it survives revision remounts.
  Release decisions use `#release-decisions`, `#release-decisions-title`, `#release-decision-items`,
  `#release-decision-history` and `#release-decision-error`. Active items are `[data-release-item]`, with
  `[data-has-visual="true"]` when a figure renders; forms and choices use `[data-decision-form]` and
  `[data-decision-choices]`. Withdrawal confirmation is `[data-withdraw-decision]`; history entries use
  `[data-release-decision]`. Figures use `[data-risk-visual]` with `parameter-range`, `converter-slope`,
  `solver-step` or `firmware-checks`. Range figures have `[data-risk-basis]` (`fact` or `assumption`),
  `[data-range-value]` with `[data-range-position]` (`below`, `inside` or `above`), and optionally
  `[data-axis-break]`. Solver and firmware rows use `[data-solver-bench]` and `[data-firmware-check]`.
- Agent prompt hooks (`AgentPrompt.tsx`): `[data-agent-prompt]` (the wrapper), `[data-prompt-toggle]` ("Show prompt" or
  "Hide prompt") and `[data-prompt]` (the open text), each with the kind of prompt: item, simulation, manufacturing or
  firmware. System notes uses `[data-prompt]` too, for its "Show prompt" buttons, so scope the selector to
  `[data-agent-prompt]` or `#system-notes-page`.
- Notes hooks: `#notes-view`, `#notes-panel`, `#notes-title`, `#notes-status`, `#notes-toolbar`,
  `#notes-search`, `#notes-count`, `#notes-add`, `#notes-read-only`, `#notes-composer`, `#notes-new`,
  `#notes-composer-error`, `#notes-list-panel`, `#notes-list`, `#notes-empty`. Each note is
  `[data-note-id]` with `[data-author-kind]` and `id="note-<id>"`; its Edit button is
  `id="note-edit-<id>"` and its edit field `id="note-text-<id>"`. Its Remove button is `id="note-remove-<id>"`.
  The loading, error and no-match states are
  `#notes-loading`, `#notes-load-error` and `#notes-no-match`. `#notes-open-system-notes` in the empty state opens
  System notes.
- App menu hooks: `#menu-project`, `#menu-connection`, `#menu-agents` and `#menu-account` are the labelled groups of
  `#app-menu`, each labelled by its `-label` id (`#menu-project-label`, and so on).
- System notes page hooks: `#menu-system-notes` (the "System notes…" item of `#app-menu`), `#system-notes-view` (its
  wrapper, hidden while another page is open) and `#system-notes-page` (the page; its title is `#system-notes-page-title`).
- System notes hooks, all in the System notes page: `#system-notes-layout` (the grid), `#system-notes-guide` ("What to
  include"), `#system-notes` (the panel "Parts and preferences"; its title `#system-notes-title`), `#system-notes-status` (live region),
  `#system-notes-loading`, `#system-notes-load-error`, `#system-notes-empty`, `#system-notes-setup-actions`,
  `#system-notes-outline`, `#system-notes-setup-prompt`, `#system-notes-photo-limits`, `#system-notes-topics`,
  `#system-notes-saved`, `#system-notes-add-parts`, `#system-notes-add-prompt`, `#system-notes-body`, `#system-notes-disclaimer`,
  `#system-notes-edit`, `#system-notes-viewing`, `#system-notes-version-diff`, `#system-notes-viewing-actions`,
  `#system-notes-viewing-error`, `#system-notes-use-version`, `#system-notes-back`, `#system-notes-form`,
  `#system-notes-form-actions`, `#system-notes-text`, `#system-notes-hint`, `#system-notes-length`,
  `#system-notes-form-error`, `#system-notes-discard`, `#system-notes-conflict`, `#system-notes-conflict-diff`,
  `#system-notes-show-theirs`, `#system-notes-theirs`, `#system-notes-copy-mine`, `#system-notes-versions`,
  `#system-notes-editing-description`, `#system-notes-version-list`, `#system-notes-version-<n>` (the View button of
  each version) and `#system-notes-all-versions`. Data hooks: `[data-guide-topic]` (each topic), `[data-prompt]` (each
  "Show prompt"), `[data-version]` (each version row), `[data-diff-section]` (each group of changed lines) and
  `[data-diff-line="added"]` or `"removed"` (each line).
- Data hooks: `[data-project-card]`, `[data-project-meta]`, `[data-project-pills]`, `[data-project-preview]`, `[data-project-render-update]`, `[data-project-render-error]`, `[data-home]`,
  `[data-component-ref]`, `[data-lab-field]`, `[data-check-name]`, `[data-viewer]`,
  `[data-sort-menu]` (each table sort menu), `[data-package-state]`, `[data-severity]`, `[data-layer]`
  (each layer row), `[data-layer-group]` (each group), `[data-admin-view]`,
  `[data-archived-project]`, `[data-secret-for]`, `[data-access-level]`, `[data-member-option]`,
  `[data-project-owner]`, `[data-project-access]`, `[data-run-id]` (each Inspect run row),
  `[data-project-revision-entry]` (each Inspect revision entry), `[data-revision]` (its view button)
  and `[data-compare-revision]` (its Compare button) and others the browser tests name.
- Lab data hooks: `[data-mcu-ref]`, `[data-power-for]`, `[data-power-button]`, `[data-power-status]`,
  `#lab-ports`, `#lab-ports-table`, `[data-port-ref]`, `#lab-bench-sources`, `[data-bench-source]`,
  `[data-power-allow]`, `[data-record-for]`, `[data-record-button]`, `[data-run-list-toggle]`, `[data-firmware-gpio]`, `[data-serial-layer]`,
  `[data-firmware-run]`, `[data-firmware-workbench]`, `[data-firmware-devices]`, `[data-lab-result]`,
  `[data-lab-run]` with `[data-run-kind]` (own, other, ended, live) and `[data-run-state]` (each open or ended simulation, each open firmware run),
  `[data-run-action]` (stop, raise, again, dismiss, show), `[data-io-ref]`, `[data-io-mark]`, `[data-upload-for]`, `[data-bench-layout]` (`compact`, `band`, `paired`, `plain`) on `#lab-bench-grid`.
- Live firmware hooks: `[data-firmware-workbench][data-live]`, `[data-io-control]` (`press`,
  `restart`, `analog`), `[data-linked]`, `#lab-io-reason-<ref>` and `#lab-io-analog-<ref>`.
  While live, Board I/O uses whole-card press and restart buttons and analog controls; serial
  output is flat, and `#lab-pin-span` offers Show: Last 10 s and Last 60 s. The live bench
  expands across the workbench, with the sticky power bar and without Scenarios or Runs.
  Idle and replay keep their layout when `!current` or the live MCU is absent.
  Run checks are promoted to `#firmware-checks`, which renders below `Pins` (in two columns from 720px).
- Firmware run layout hooks: `#firmware-run-columns` has `[data-run-layout]` (`row-bento`, `compact-serial`, `sparse-io`, `plain`),
  `[data-has-io]`, `[data-resizable]` and `[data-height-resizable]`; `#firmware-serial` has `[data-serial-mode]` (`terminal`,
  `compact`, `viewer`); `#lab-io` has `[data-replay]` (when not live) and `[data-empty]` (no readings); `.lab-firmware-workbench` and
  `#lab-firmware-instrument` have `[data-idle]` when no run is shown.
- Field ids. Strip: `#field-strip`, `#field-name`, `#field-legend`, `#field-play`, `#field-time`,
  `#field-peak`, `#field-status`, `#field-show`, `#field-announce`. Inspector sections, each a
  native `details` with `data-inspector-section`, in this order: `#inspector-lab-run` (Lab → Circuit only, **Run details**, `#lab-run-details`), `#inspector-simulation` (`#inspector-run`, a select;
  `#field-show-lab`), `#inspector-visualization` (`#visualization-shown`, the quantities, the marks, then `#field-opacity`,
  `#field-slice`, `#field-scale`), `#inspector-places`, `#inspector-impedance`, `#inspector-connections`, `#field-validity`
  (Validity and stack; `#field-limit`, `#field-limit-change`), `#route-details` (open by default when a route is active),
  `#component-details`, `#net-details`, `#project-status`, `#project-details`,
  `#project-revisions`. `#field-places` and `#field-connections` stay inside their sections. Canvas: `#field-pad-actions`, `#camera-top`, `#camera-bottom`,
  `#camera-3d`. Lab's board: `#lab-bench-board`, `#lab-board-mode`, `#lab-open-board`; `#lab-board`
  belongs to Firmware. In Lab, `#field-name` is the select "Visualization". Lab's board and the viewers share
  these ids, so only one of them may be mounted.
- Field data hooks: `[data-field-state]` on `.trace-viewer` and `#lab-bench-board` (the calculation's
  state, `off` or `older`), `[data-viewer-stage]` (canvas, hint and zoom bar), `[data-field-layer]` (each
  quantity and mark in Visualization), `[data-model-layer]` (`board`, `components`), `[data-field-copper]` (the coloured canvas,
  with the drawn copper layers), `[data-field-pad]` (pad ring), `[data-field-place]` (row and gap mark),
  `[data-field-connection]` (row and triangle), `[data-probe-id]` (channel flag),
  `[data-field-limited]` (tag in the legend instead of Approximate), `[data-field-action]` (calculate, load, stop, raise). Availability and refinement: `#field-availability` (`#field-availability-title`), `[data-field-quality]`, `[data-mesh-error]`, `[data-limited-by]` (on `[data-field-limited]`, the same element), `#field-refine` with `#field-refine-estimate` (`[data-refine-fit]`), `[data-field-action="refine"]` and `[data-field-retained="summary"]` (the kept summary of an evicted result). `[data-board-hint]` (`pads`, `point`, `span`, `segment`, `net`, `result`) names the
  hinted target kind, and `[data-board-hint-end]` (`from`, `to`) marks the two ends of a span. `[data-hint-active]` marks the
  active channel flag or connection triangle, kept at full strength while a hint is shown. Inside
  `[data-board-hint="result"]`, `[data-board-hint-part]` (`connection`, `place`, `scope`, `diff`, `probe`) names each part, with
  `[data-hint-connection]`, `[data-hint-place]`, `[data-hint-pad]`, `[data-hint-spot]`, `[data-hint-channels]`, `[data-hint-channel]`,
  `[data-hint-probe]` and `[data-hint-tag]`. `data-field-connection` and `data-field-place` are never reused there. `[data-layer]` stays
  reserved for KiCad layers.
- DOM order matters to focus code: the first button in `#app-menu` is an action, and the theme
  switch is last. The first button in `#zoom-controls` is Fit.
- Do not add `role="menu"` or `role="menuitem"`. The smoke test finds menu items by `role=button`.
- Storage keys: `trace-project-views`, `trace-inspector`, `trace-inspector-sections` (the folds of the inspector, one
  decision per section, with the user's suffix), `trace.designTables.v1:<project>`,
  `trace-layout-view:<project>` (also results on or off per tab, opacities and model parts),
  `trace-lab:<project>` (also result, scale, channels per bench, board mode and the last 20 dismissed runs), `trace-theme`,
  `trace-panel-sizes`.
- Vertical dividers (7): `#inspector-resize`, `#drawers-resize`,
  `#lab-firmware-bench-resize`, `#lab-io-resize`, `#lab-circuit-sidebar-resize`, `#lab-events-resize`,
  `#lab-bench-resize` (board and scope, 0.8 to 1 until it is moved; in `band` and `paired` it sits in Row 1, and from 1360px it stops before the 300px Places column).
  - `#lab-io-resize` is active in `row-bento` from 720px (minimum 334px, which keeps two tile columns). From 1360px its bounds
    exclude `--lab-pins-col` (`clamp(460px, 55% - 290px, 760px)`). It is hidden in every other layout.
- Horizontal dividers (10): `#design-notes-resize`, `#notes-composer-resize`, `#lab-firmware-runs-resize`,
  `#lab-run-columns-resize`, `#lab-new-simulation-resize`, `#lab-scope-height-resize`,
  `#lab-events-stack-resize`, `#lab-board-height-resize`, `#lab-places-height-resize`,
  `#lab-result-list-resize`.
  - `#lab-places-height-resize` appears from 720px to 959px, where Places stacks above Scope.
    `#lab-result-list-resize` appears below 960px.
  - `#lab-events-stack-resize` sits below `#lab-events` when Events render below the bench (`plain` and stacked
    layouts from 720px up) and below a non-board scope narrower than 880px. It is hidden in `paired` from 960px, where Events sit in the bench grid.
  - `#lab-scope-height-resize` uses `lab-scope-height-resize:row` side by side and
    `lab-scope-height-resize:scope` when stacked (720–959px). Side by side it sits between Row 1 and Row 2
    in `band` and `paired` below 1360px, and below the bench otherwise, where it sets the bench height. It is hidden in side-by-side `compact`.
  - `#lab-board-height-resize` sizes the board canvas, which re-fits and is never clipped. It is active in
    side-by-side `compact` and in stacked layouts (720–959px). It is hidden in side-by-side `band`, `paired` and
    `plain`, where `#lab-scope-height-resize` sizes the bench.
  - `#lab-run-columns-resize` exists only when `#firmware-serial` is `data-serial-mode="terminal"`. It is hidden for `viewer`
    and for an ended `compact` serial. It uses `lab-run-columns-resize:terminal` when stacked, or `sparse-io` below 1040px, and
    `lab-run-columns-resize:row` in side-by-side `row-bento` (720px and wider) and `sparse-io` (1040px and wider). Between
    Serial and Pins it sits in `#firmware-run-columns` for side-by-side `row-bento` from 720px to 1359px, stacked terminal
    below 720px, and `sparse-io` below 1040px. Below `#firmware-run-columns` it sits in ultrawide three-column `row-bento`
    (1360px and wider) and `sparse-io` from 1040px.
- Circuit Lab bench layouts (`[data-bench-layout]` on `#lab-bench-grid`, chosen by `benchLayout` in `labBenchLayout.ts`):
  `plain` when there are no Places (with or without Events); `paired` when a run has Events, with Events beside Places;
  `compact` for a DC operating point of up to 8 valid traces, or empty waveforms; otherwise `band`.
  Side by side (960px and wider), `band` puts a full-width two-column Places row under Board and Scope, and `paired`
  puts Places beside Events in Row 2, aligned with Board and Scope. From 1360px `band` and `paired` add a 300px
  Places column on the right, and `compact` keeps Places under Scope beside the board. Below 960px, Places stacks
  between Board and Scope; from 640px to 959px, stacked Places uses the same two-column layout. Until the bench row
  is height-resized, Board sticks to the top of its row side by side (and in `compact` beside stacked Scope and
  Places; from 1360px in `band` and `paired`, Scope sticks beside Places as well). Tab order is Board, Scope, Places side by side and on phones;
  stacked desktop keeps Board, Places, Scope.
- Firmware Lab responsive layout: `Board I/O`, `Serial` and `Pins` stay permanent children of `#firmware-run-columns` across
  breakpoints, so nothing remounts when the layout changes. In ultrawide `row-bento` (1360px and wider), `Board I/O` and
  `Serial` both stick below the live power bar, offset by `--lab-sticky-top` (the bar height with a fine or coarse pointer,
  plus the 9px gap). Stickiness disables while the row is height-resized (`[data-columns-resized="true"]`) or while `.lab-power-problem` is shown.
  Replay `#lab-io` readouts are compact horizontal rows, with the note "Follows the replay time in Pins." From 960px
  `#lab-firmware-idle` stretches to the bench height, with "No firmware runs yet" centred.
- A run with a board has no `#lab-events-resize`, because its events stand below or beside Places.

Enforced by `tests/browser_smoke.py` (both colour schemes), `tests/browser_accounts.py` and the
vitest suites in `apps/web/src`.
Each new boundary gets a stable `id`, or a semantic `data-*` hook if the id is not unique. Never
use an index, a random value or a class name as the hook.

## Domain copy

Read `.agents/trace-domain.md` before writing status or empty-state text. A preview, partial job,
export or simulation is not evidence of ERC, DRC, routing or fabrication readiness.

## Tokens

Colour tokens use `light-dark(light, dark)`. `tokens.css` is the authority for values.

| Token | Role |
|---|---|
| `--color-chrome`, `--color-panel` | app bar; docked panes, section panels, drawers and Inspect |
| `--color-desk` | ground of `#trace-app`, `#workspace`, ProjectHome, Onboarding, Files, Checks, Notes, Lab and management pages |
| `--color-editor` | DesignTable pages and `#checks-scroll` table surface |
| `--color-tray`, `--color-tray-hover`, `--color-tab-active` | `.tab-group` tray, `#lab-part-switch` tray; hovered chip and flat `#inspector-toggle` hover; active inset chip |
| `--color-widget` | menus, zoom bar, inspector peek, overlays, records inside a panel |
| `--color-canvas` | Schematic, Layout, 3D ground and the Lab scope plot |
| `--color-hover`, `--color-active` | hover fill; pressed or selected fill |
| `--color-input-bg`, `--color-border`, `--color-border-strong` | field fill; 1px dividers; control outlines |
| `--color-text`, `--color-text-strong`, `--color-text-secondary`, `--color-text-muted` | body text; titles; captions and icons; muted equals secondary |
| `--color-accent`, `--color-accent-hover`, `--color-accent-soft` | primary fill and selection; primary hover; selected row |
| `--color-on-accent` | text on accent, white in both modes |
| `--color-link`, `--color-focus` | link buttons and tab icon; focus outline |
| `--color-success`, `--color-warning`, `--color-error`, `--color-info` | pass, warning, fail, info |
| `--overlay-mark` | canvas overlay ring |
| `--route-supply`, `--route-return` | supply route and return path highlights |
| `--scope-1` to `--scope-8`, `--scope-lane` | Lab traces: 1 to 4 are channels; 5 to 8 are further traces without a number, told apart by colour and shape, never by dashes, which crawl while scrolling and look like data on dense signals. Their colours stay apart from each other and from 1 to 4 with protanopia and deuteranopia too; check that again before changing one. They are for lines and marks (at least 3:1 on `--color-canvas` and `--color-widget`), not for text. `--scope-lane` fills the pin graphs and lanes and the generator preview |
| `--term-background` | firmware serial terminal background (`var(--color-panel)`) |
| `--lab-lamp-red`, `--lab-lamp-green`, `--lab-lamp-blue`, `--lab-lamp-amber` | firmware Board I/O lamp colours |
| `--field-seq-0` to `--field-seq-8` | results from low to high; dark ground runs dark to bright, light ground the other way |
| `--field-div-neg-3` to `--field-div-pos-3`, `--field-div-mid` | results on both sides of a reference |
| `--field-flow` | moving dashes and arrowheads of the current flow on coloured copper |
| `--field-quiet`, `--field-none` | under 2% of the scale; no value, always as a cross-hatch |
| `--field-quiet-model` | under 2% of the scale on KiCad's 3D board and in the legend beside it, because that board is dark in both modes |
| `--scrollbar-thumb`, `--scrollbar-thumb-hover` | secondary text at 70% and 90% |
| `--shadow-overlay` | menus and overlays; same geometry in both modes, only the alpha differs |
| `--scrollbar-size` | scrollbar width and height, 10px (not a colour) |
| `--gutter`, `--gap-panel` | 9px workspace edges and pane gaps; 9px stacked or grid panel gaps |
| `--sash-size`, `--sash-bar`, `--sash-hit-coarse`, `--color-sash-hover` | resize handle gutter, bar, coarse hit area and interaction colour |
| `--z-sash`, `--sash-dot` | sash stacking level; grip dot size and gap (2px, 3px under `pointer: coarse`) |
| `--h-tab` | `--h-control`, or `--h-touch` under `pointer: coarse` |
| `--h-tag` | tag badge height, 18px |

Touch overrides on `:root` under `@media (pointer: coarse)`: `--h-titlebar: var(--h-touch)`,
`--h-zoombar: calc(var(--h-touch) + 8px)`.

Hex, `rgb()` and named colours belong only in `tokens.css`. Approved exceptions: the three.js light
colours in `Viewer.tsx`, the colour arithmetic in `kicadColors.ts`, the two `theme-color` metas
in `index.html`, favicon and apple-touch-icon assets, the Layout layer swatches, and the `PAGE_TOKENS` block in
`tracecad/identity/oauth_pages.py`, which mirrors `tokens.css` for the server-rendered OAuth pages
(their CSP blocks external stylesheets; `tests/test_oauth_pages.py` checks that the values match).
SVG masks in `LayoutCanvas.tsx` also use `white` and `black` for mask opacity.
A swatch takes the colour read from the KiCad render, passed as an inline `--layer-color` property,
with the light-mode swaps applied. Elsewhere use tokens, `color-mix()` of tokens, `transparent` or
`currentColor`.
The legacy variables `--surface`, `--panel`, `--ink`, `--muted`, `--accent` and `--canvas` are gone.
No fallback values inside `var()`.

## Dimensions

- Heights: title bar 35px (`--h-titlebar`), toolbar 32px, control 28px, tag 18px (`--h-tag`), touch 44px (`--h-touch`).
- Radii: 4px (`--radius-control`) for controls, inset tab chips and tag badges; 8px
  (`--radius-pane`) for workspace panes (`#objects-panel`, `#canvas-layers`,
  `.trace-viewer`, editor `.page` panes and `#inspector`), `.panel`, `.details-panel`, `.record`,
  rounded banners, trays and phone bottom sheets. Trays have 3px internal padding. Panes and panels
  sit 9px apart (`--gutter` / `--gap-panel`); desk scrollers have zero padding and inherit their
  9px edge inset from `#workspace`, without double padding. Other spacing uses `--space-1` to `--space-6`.
- Widths: drawers 274px (`--w-drawer`), Layers 274px (`#canvas-layers`), Inspect 275px (`--w-inspector`),
  zoom bar `--h-zoombar` (36px). Z-index: `--z-rail` 5 (tab strip and Lab), drawer 4, overlay 6, menu 15, all as tokens.
  Views size bars and offsets from tokens, never from literals.

## Type

- Droid Sans (`--font-ui`) ships as 400 and 700 only; 600 and up render as Bold. Fira Code
  (`--font-mono`) ships as 400 and 500. Both are bundled in `apps/web/public/fonts`.
- Scale: `--text-xs` 11px, `--text-sm` 12px, `--text-base` 13px, `--text-lg` 16px.
- One `h2.page-title` per view: `sr-only` for tabbed Files, Checks, Notes, Components, Nets, BOM, Lab and
  ProjectHome, preserving `tabIndex={-1}` focus targets and `aria-labelledby`; visible 13px
  (`--text-base`) for Account, Share, Admin, System notes and menu Onboarding; visible 16px (`--text-lg`) for
  AccountGate, first-login Welcome to Trace and server-rendered OAuth pages. Mono (`.mono`,
  ligatures off) is for refs, nets, revisions and file names.

## Accent and state

- Accent marks interaction only; it is never status. Status uses `.badge[data-status]` or
  `.banner[data-tone]`, each with a word.
- Badge contract: default `.badge[data-status]` is a 7px tone dot (1.5px hollow ring for neutral)
  and normal text (fail text uses `--color-error`), without border or fill. Use in rows, lists,
  tables, steps, checks and inline alerts.
- `.badge[data-status][data-variant='tag']` is an 18px-high, borderless 4px-radius tag with 14%
  tonal fill. Use for categories (KiCad, Stated, submission, Viewer, Editor, Agent, New,
  Private, Unverified) and at most one headline status per panel header.
- Project home actionable status tags retain their status tone: warning for out-of-date renders and
  fail for failed renders. Their 20% hover/active tonal fill preserves AA contrast in both modes;
  20% is the AA ceiling for dark `fail` (4.65:1).
- Companion diagnostic benches and runs use the neutral **Diagnostic** tag, distinct from
  **Exploratory** and **Experimental**.
- `.badge[data-variant='count']` is a 16px-high 999px pill with tabular figures and 18% tonal fill,
  for numbers only. Never wrap revisions or hashes in `.badge`.
- Desk, panel and record planes use 1px outlines and no elevation. Workspace and panel `.banner`s
  use an 8px rounded, tinted 1px outline without an inline-start stripe. `--shadow-overlay` is for
  menus, floating canvas controls, overlay drawers/Inspect and phone bottom sheets.
  `.lab-power[data-on='true']` may use `0 0 0 var(--gutter) var(--color-desk)` as a solid desk mask,
  not elevation.

## Shell patterns

- `#app-bar` is the full-bleed chrome bar. `#view-tabs` is a desk row: the centred `.tab-group` inset
  tray, an optional `#lab-part-switch.lab-part-tray` on Lab, and a flat right-aligned `#inspector-toggle`
  on `--color-desk`. The brand is a link with a mark and text, not a heading.
- Project home: empty hash is replaced by `#/projects`; `#/projects` and `#/projects/` show home,
  and `#/projects/<name>` opens a project. Cards are flat, with tonal status tags overlaid in the corner.
  For writers, actionable render status wraps the 18px tag in `.project-render-update`, built on the
  `.render-update` primitive shared with `#viewer-render-update`;
  it has no reload icon and shows a spinner only while updating.
  Viewers see static tags. On desktop that wrapper is a 28px (`--h-control`) box with negative block
  margins; under `pointer: coarse` it is a 44px (`--h-touch`) box with lopsided padding and negative
  margins, so tags stay aligned without changing card height. Below 720px `.project-card-pills` uses
  `position: relative; z-index: 1`, keeping tags above the card's stretched link.
  Schematic previews use an editor-coloured sheet with a strong border and a small flat offset sheet
  edge, not elevation. Account mode adds the `#project-filter` segmented control (All, Mine,
  Shared with me, All members) and owner/access `MetaRow` outside each card link. The project
  switcher groups broadly accessible projects under "Open to all members". Header, notice, cards
  and empty-filter message share a centred column at most 1152px wide; from 720px the filter sits
  at the column's left edge and the project count at its right edge.
- Onboarding: `#onboarding-strip` groups the agent buttons in `#onboarding-clients`; selecting one
  opens `#onboarding-guide`. First login uses a centred welcome column, a flat
  `#onboarding-first-board` card and `#onboarding-listening`. The menu variant uses a page header
  with `#onboarding-close` and omits those first-login elements. Account users get
  `#onboarding-sign-in-steps` for every agent, with no configuration block and never the
  transport switch; other servers show `#onboarding-transport` and the configuration directly.
  "Copy prompt" is the first-login page's one primary button.
- Tab strip: at 720px and wider `#view-tabs` is a 4-column grid (`1fr minmax(0, auto) 1fr auto`). The
  inset icon chips `.tab-group` sit centred in column 2, the space left of Inspect. On Lab,
  `#lab-part-switch.lab-part-tray` (Firmware and Circuit `.tray-chip` buttons with count badges) sits
  directly to the right of `.tab-group` in column 3, with the same tray chrome and `min-width: max-content`,
  so entering Lab does not shift the tabs while the space on each side fits the tray; in tighter rows
  the tabs move left, then scroll, and never overlap. `#inspector-toggle` sits in column 4 on every
  tab: flat and right-aligned on `--color-desk`, transparent at rest, `--color-tray-hover` on hover, and
  `--color-active` with `--color-text-strong` and a `--color-link` icon when expanded. It has no border,
  no shadow and no tray chip.
  Each count badge has `aria-hidden="true"` and accompanying `.sr-only` text, ", N runs" or ", N results".
  `#lab-part-switch:empty` is hidden. It is unmounted while an overlay is active (`overlayActive`), and
  `#inspector-toggle` stays visible. At 719px and below, `.tab-group` takes row 1 at full width on Lab,
  and `#lab-part-switch` shares row 2 with the flat icon-only `#inspector-toggle`, matching DOM and focus
  order. On other tabs, the flat icon-only `#inspector-toggle` stays on row 1.
  The active tab is `--color-tab-active` with strong text
  and a link-coloured icon: neutral, not a solid accent, because the accent is kept for actions.
- Canvas tools: `#canvas-tools` (`role="toolbar"`, "Canvas tools") is a row in the upper right of `.viewer-stage`, a sibling of
  `.viewer-canvas`. It holds `#objects-trigger` ("Objects") and, where the tab has layers, `#layers-trigger` ("Layers").
  Layout, 3D View and fallback diagrams show both with their text labels; Schematic KiCad SVG renders show Objects only.
  Below 560px of stage width (container query on `.viewer-stage`) the labels hide and the buttons stay icon-only, named by
  their `aria-label`.
- Objects panel: `#objects-panel` docks flush left, with no tool rail, and is resizable with `#drawers-resize` at 1024px and
  wider. At 720–1023px it is an overlay, and at 719px and below a bottom sheet. It opens with a `.pane-header` (an `h2` title
  with its count and a close `.icon-btn`), and only its lists scroll.
- Canvas status: `#canvas-status` sits top left inside `.canvas-top-stack`, above `.field-note`. It wraps
  `#viewer-render-update` and the source line. At 720–1023px, `--canvas-tools-right`, `--canvas-status-left` and
  `--canvas-status-top` keep it clear of `#canvas-tools`; `--canvas-status-top` moves it below the tools when `#drawers` and
  `#inspector` are both open. The "no renders" banner `.field-board-note` sits above `.viewer-stage`, never under the tools.
- Canvas layers: `#canvas-layers` is a 274px floating panel anchored below `#canvas-tools`, with the same right offset. It is a
  sibling of `.viewer-canvas`, so its wheel and scroll never reach the canvas. It stays open during pan, rotate and zoom and while
  `#zoom-controls`, `#field-strip`, `#drawers` or `#inspector` are in use. It closes on a click outside it that is not a drag
  (`DRAG_THRESHOLD_PX`, tracked on `pointermove` so an out-and-back drag is not a click), on its trigger, on its × button,
  on Escape or on a tab change. On a phone it is a bottom sheet. Its
  header is `h2` "Layers" with a "Close Layers" button, and its body scrolls on its own.
- Layers contents: on 3D View, the KiCad model group (`data-layer-group="model"`) has "Show Board" and "Show Components"
  (`[data-model-layer]`); on Layout it holds the presets and the grouped layer list. The Simulation overlay section, on Layout
  and 3D View, holds "Simulation overlay" (`#layers-simulation-shown`), the quantity select (`#layers-quantity`) and, while
  the overlay is on, the indented marks Current flow, Places and Probes (`[data-canvas-layer-mark]`).
  `#view-open-visualization` ("Visualization settings in Inspect") opens Inspect's Visualization section. With no runs or
  only refused runs (`!showsSimulation(field)`), `#layers-open-lab` says "Open Lab"; when a Simulation section exists without
  fields (`showsSimulation(field)`), `#layers-open-simulation` says "Open Simulation in Inspect". Fallback design diagrams on
  any canvas tab, including 3D View, offer Net lines, Ref labels and Selection highlight.
  When results are off and both board and components are hidden in the GLB view, `#model-hidden-note` offers "Show both"
  (`#model-show-both`); the recovery note is sized to its content, never the full canvas.
- Breakpoints: at 1023px and below Objects and Layers are mutually exclusive. At 719px and below Objects, Layers and Inspect
  are mutually exclusive bottom sheets. Crossing 1024px or 720px resolves any conflict.
- Inspect in project views: `#inspector` on `--color-panel`, a flex column. Only the body under its
  `.pane-header` scrolls (`scrollbar-gutter: stable`). Sections are native `details`, each with an `h2` in its
  `summary`, in this order: Run details (Lab → Circuit only, first), Simulation, Visualization, Places, Impedance of a net, Connections, Validity and stack
  (Layout and 3D View only), component, net, Checks, BOM, Status, Project, Revisions. Inspector and the `I` shortcut
  work on every tab, including Lab; the shortcut ignores `.lab-serial-terminal, .xterm`.
  Each folds on its own; until a person
  decides, all are open except Connections, Validity, Checks and BOM, and Status, Project and Revisions are open only without a simulation
  and without a selected component. On Lab → Circuit, Run details (open by default) counts as `hasSimulation`, so Status, Project and Revisions fold by default.
  Checks (`#inspector-checks`) and BOM (`#inspector-bom`) appear on the canvas tabs only, each with an
  "Open Checks" or "Open BOM" footer. Both are folded by default, whatever the selection or simulation, and they keep the
  scroll position when a ref is picked in place. The folded Checks summary prioritizes blockers (`fail`), errors (`fail`),
  warnings (`warning`), "KiCad clean" (`pass`), then the KiCad status word. `[data-mini-finding]` and `[data-bom-line]`
  carry durable identifying values; error text is not clamped. On canvas tabs Status drops its "KiCad checks", "Release package" and "BOM"
  rows, which the two mini panels show; `statusSummary` still counts all status items. Non-canvas tabs keep all of them.
  Decisions are kept under `trace-inspector-sections`. A folded section says its
  value (`.inspector-section-value`), with an ellipsis where there is no room. A problem is never cut off, such as a failed check,
  fields that failed or nets without a value: it takes another line.
  "Project" (`#project-details`) holds the facts
  (`#project-facts`, with the manufacturing target in `#project-manufacturing-target`), Compare (`#project-compare`) and Runs (`#project-runs`): read-only
  `[data-run-id]` rows for the viewed
  revision. Status (`#project-status`, `#project-status-list`, `[data-status-row]`) lists the project
  destinations, with `aria-current="true"` on the open tab or Checks stage. It reuses the `kicadPart`
  and `packagePart` status words without redundant "Open" labels.
  Component and net details offer "Show on Layout" (`data-inspector-jump="layout"`) when the part
  exists and the active tab is outside Schematic, Layout, 3D View and Lab.
  The app bar `#revision-picker` and mobile `#mobile-revision` have the accessible name "Revision"
  without a separate visible "Rev." label. Its select and Compare show at most ten revisions, newest first, with a selected
  older revision retained. Revisions use `Rev. N (date)`; an unavailable
  timestamp says "Creation time unavailable", and a timestamp not yet loaded leaves the number alone.
  Use mono for `Rev. N` and UI font for `(date)` where styled separately. Never expose full or partial
  project revision SHAs, including copied check prompts and PackageAbout. The timestamp map covers full history.
  `RevisionText` from `RevisionSelect.tsx` is the single shared component for mono `Rev. N` with a
  muted parenthetical date. `checkPrompts.ts` uses the comma-separated format
  `<project>, Rev. N (<date>)`, without nested brackets.
  Compare has a "None" option, and each select adds a disabled hint when older history is available;
  neither counts toward the ten-revision limit.
  Revisions lists the full history: its revision buttons switch views using the app bar handler, and
  eligible rows have a separate Compare action that does not navigate. Its pressed state marks the
  comparison; pressing it again clears the comparison.
- Inspect placement: 720px to 1023px docks it beside page views (Files, Checks, tables) with no
  shadow; canvas views still overlay. At 719px and below, opening a page view closes the sheet.
- Header status: the right end of `#app-bar` holds one notice (`RenderNotice`, in `#render-status`);
  neither it nor `#render-status-banner` shows "Renders out of date" or "No renders yet".
  `#update-renders.app-bar-update` is a borderless `--color-active` chip with no reload icon and a spinner
  only while updating. It is hidden when ready or idle, on older revisions and for viewers; when it
  disappears, focus returns to `#revision-picker` or the mobile `#menu-trigger`.
  There is no permanent connection indicator; the only connection notice is "Can't reach
  server". At 719px and below the notice moves to `#render-status-banner` under the tabs.
  `#render-status:not(:has(.sr-only))` hides visible notices on phones while keeping `.sr-only`
  completion announcements active for screen readers.
- Layout shortcuts: `B` flips, `M` measures, `,` and `.` step through visible layers, Page Up and Page
  Down focus F.Cu and B.Cu outside the panels, `=` and `-` zoom.
- Result shortcuts on Layout and 3D View, once a result has fields: `1` to `6` show a result and turn
  results on, `N` and Shift+N go to the next and previous place. Lab has none. In the focused time
  control, Space plays and the arrows step.
- Peek (`#inspector-peek`): widget button, bottom right, icon-only at 719px or less. Peek, phone sheets
  and drawers that stand on the lower edge add `--field-strip-height`, so they never cover the strip.
- Zoom bar: `#zoom-controls`, bottom left, `max-width: calc(100% - 72px)`. The first button is Fit.
  On Layout the order is Fit, zoom out, zoom in, percent, Bottom, Measure. On 3D View with results it is
  Fit, zoom out, zoom in, Top, Bottom, 3D. With results, at 719px or less, the bar scrolls sideways when it is too long.
- Canvas render update: `#viewer-render-update` is a `.render-update` pill inside `.viewer-canvas`,
  matching the dashboard pills, without a reload icon and with a spinner only while updating. Guard
  its pointer events from canvas gestures; when it disappears, restore focus to `#zoom-controls button`.
- Field strip: `#field-strip` is docked at the foot of the viewer pane, below `[data-viewer-stage]`. It
  has a 1px top border and no shadow, and never floats over the canvas. Its rows hold only real content: the legend row
  (`.field-strip-row[data-field-legend-row]`, with the name, legend, notes and warnings), the status line when the result is
  earlier, failed or waiting, and the time row `[data-field-controls-row]` (Play, the time slider and the peak). The time row
  appears only when the visualization varies over time or along a sweep. A static result has no time row and no geometry note:
  a DC operating point ends at its legend, and so does Impedance on a time, frequency or sweep run, which uses board geometry.
  `[data-field-operating-point]` on `#lab-bench-grid` marks a single finite-point Lab report; the grid then reserves the legend
  lines and no control row (`--h-field-strip-lab`). `[data-reserve-controls]` on `#field-strip` is set when
  the result has an axis, is not `op` and has a still picture; its `::after` reserves the control row height (`--h-control`, or
  `--h-touch` under `pointer: coarse`) without an empty row, so the strip keeps its height when the view changes.
  On Layout and 3D View, the name is the button
  `#field-name`: it opens the inspector with Visualization unfolded. Below 480px of its own width the
  name, tags and place stand above the bar, and the ends are numbers with a sign ("−203 mV", "from J1.1").
- Layout hint: `#layout-hint` is bottom centre. It exists while measuring, focusing a layer, or showing
  a route with Inspector closed or the viewport at most 719px. Priority is measurement, focus, then route.
- Escape closes an open combobox list first, then the topmost thing only, in this order: open menus, measuring, layer focus (on Layout, and on 3D View
  while results are shown), a focused `#objects-panel`, an open `#canvas-layers`, route, net, selection, an open
  `#objects-panel`, then an overlay `#inspector`. When a route clears from inside
  Inspector, focus returns to `#inspector-toggle`.
- An open note form handles Escape itself, before that order: it closes when unchanged and asks when changed.
- An open manufacturing target form (`#package-target-form`, on the Checks tab) handles Escape before that order too: it
  closes when unchanged and opens `#package-target-discard` when changed, with "Keep editing" focused. Escape closes
  that confirmation, and Cancel closes the form.
- `#canvas-layers` holds only what the canvas has. On Layout: presets (All, Copper, Top, Bottom), then the grouped layer
  list `#layer-list`, then `#display-options`. Groups follow the panel order: Board, Top, Inner copper, Bottom,
  Documentation. On 3D View: the KiCad model group, then Copper (visibility and focus shared with Layout). It lives in
  `CanvasLayers.tsx`; there is no separate view panel or `#view-options`.
  The `#view-open-visualization` link ("Visualization settings in Inspect") and `#field-name` both put the focus on the
  chosen quantity in Inspect.
- Visualization (inspector): "Show on board" (`#visualization-shown`) turns the picture on or off in this tab. The six
  quantities are native radios named `field-result` in the group "Visualization"; choosing one turns the picture on. A
  quantity without data says "Not in this result." under its disabled name. A quantity left out because memory ran short says "Not calculated: not enough memory." instead. Current flow, Places and Probes are
  independent checkboxes below. Then opacity, slice height and scale, each on one row. Presets, focus stepping and
  "Reset view" leave all of it alone.
- Menus: `.menu` with `.menu-item` buttons. App menu groups, in order: All projects and Refresh with no heading, then
  Project, Connection (servers without accounts), Agents, Account (account servers) and Appearance. Project, Connection,
  Agents and Account are `role="group"` divs labelled by their `.menu-label`; `#theme-switch` carries its own label. Share project… and Project details belong to Project. An item
  that opens a page or form ends in "…"; one that only navigates does not. Keep the Escape, outside-click and
  focus-return path in `main.tsx`; do not add a second dismissal path in a view. Native `[popover]` elements (`.popover`,
  InfoTips) dismiss themselves on Escape, outside click and focus return; `main.tsx`
  returns early from its Escape handler while one is open, and no view writes dismissal code for
  them. Appearance is the last group of the app menu, and the menu stays open when the mode
  changes. The member picker list is not a `.menu`; its component closes it on Escape or blur.

## Primitives

`styles/primitives.css` holds `.btn` (`data-variant` primary, secondary, ghost, link), `.icon-btn`,
`.field-quiet`, the `.menu` family, `.segmented`, `.badge`, `.banner`, `.data-table`, the `.page`
family, `.pane-header`, `.list-row`, `.record-row`, `.meta-row`, `.kv`, `.toolbar`, `.num`,
`.empty-state`, `.spinner`, `.render-update`, `.progress` (a native `progress`, 4px high), `.panel`, `.panel-header`, `.details-panel`, `.record-list`, `.record`,
`.record-actions`, `.popover`, `.info-tip`, `.prompt-text` (the `pre` of a copied prompt) and `.resize-handle` (`ResizeHandle.tsx`). A `.details-panel` is a native `details` with a
direct `summary` and a `.details-panel-body`. Its summary draws a trailing rotating chevron that
respects `prefers-reduced-motion`. Desk pages use `.page[data-ground='desk']`.
The member picker uses the local class `.share-picker`.
`InfoTip` (`InfoTip.tsx`) is an `.icon-btn` with the `Info` icon that opens a native `[popover]`
note. `.popover` is the surface for any native popover and anchors to its invoker where
`position-area` is supported. `.field-control[data-multiline]` is the multiline text field; Notes uses it for
its composer and its edit field.

Never separate values with a text character such as `·`, `•` or `|`. Use `MetaRow` (`MetaRow.tsx`),
which draws an element between items. Where HTML cannot go (SVG `<title>`, `aria-label`,
screen-reader text), use words or normal punctuation.
Inside records, MetaRow items are spaced by a gap and draw no separator.

A page may place one primary `.btn` in its `.page-header`, besides the global "Update renders". Add a
primitive when two or more views need a pattern; until then use a clearly named local class and
report the gap. Never style `button`, `input`, `select`, `table`, `th` or `td` by element or
id in a view.

Never nest a panel in a panel or a record in a record. A management panel may hold one primary
button for its form.

## Management pages

- Account and Administration are account- or site-scoped; Share is project-scoped.
- System notes is person-scoped with accounts and workspace-scoped without. It is in the app menu's Agents group in
  both modes. Once opened, it stays mounted while hidden, so that a draft survives. While an earlier version is being viewed, Escape
  goes back to the current one before it closes the page, wherever the focus is.
- System notes: Versions and the banner of an earlier version show the version number and a clock time, because rows that
  all say "just now" cannot be told apart. In a conflict the choices stand directly under the banner, before the field.
  When they move there, a focused Save or Cancel hands the focus to the field, not to the choice that took its place.
- Share opens from the app menu for every project role; only the owner
  changes access, transfers ownership or archives.
- Errors and one-time links appear in the panel that caused them.
- Confirmations expand in place, state the consequence, and focus Cancel.
- Escape cancels a confirmation first, is ignored inside a one-time link, and otherwise closes the
  page.
- Rarely used forms stay folded.
- `InlineConfirm` and `ErrorBanner` from `accounts/shared.tsx` are also used outside the management
  pages: Notes uses them.
- Desk pages inherit the workspace's 9px inset. Set `--record-columns` and, where needed,
  `--record-columns-phone` for record layouts.

## Tables, lists and filters

- Tables: `.data-table` on a `<table>` inside a wrapper that scrolls sideways. Sticky headers are
  opaque (`--color-editor`). The `data-reflow='cards'` variant becomes cards on phones and its
  header may use `--color-widget`. Give each cell after the first a `data-label` for its card label.
- Sort: a `summary` in its `th`, labelled `Sort <Column>`, with an arrow on the sorted column.
- Lists: `.list-row`, with `aria-pressed`, `aria-current` or `.selected` for the current row. Lab results are `.record`
  cards in `#lab-result-list`, both `#lab-current-results` and the older revisions. Open runs under `#lab-result-list`
  and campaigns get matching flat cards, while `#firmware-run-list` stays flat. A campaign card keeps its cases as
  plain list lines. A Lab result card takes two lines: the title, then its badges at the start and its source and age at the end.
  Truncate the source before line two wraps. Tag fills inside `.record` are opaque. The list has no "Simulated" badge.
- Findings are rows of `#finding-table` (`.data-table`); on phones CSS reflows them into cards.
- Files puts `#files-package-card` above the design files of the viewed revision, merged from its runs and
  grouped by purpose. A group heading names a failed source status. There is no job picker. The card has one state tag
  and at most one primary button: "Resolve in Checks" (Locked), "Review in Checks" (Post-build sign-off),
  "Build manufacturing package" (Ready to build) or "Download <zip>" (Ready). Beside "Locked" it says "1 blocker" or
  "N blockers", the number of blocker cards in Release package, not the Checks count. It never lists
  blockers, and Files never offers `manufacturing-review.zip`. The Release package tab uses the same words, from
  `packageStatusBadges`; add no second wording. "Building…" stands for a build, "Checking…" while an eligible package
  waits for the current firmware qualification, without a download or a button.
- Checks has two stages behind the tabs in `#checks-summary`: KiCad checks (`#checks-stage-kicad`) and Release package
  (`#checks-stage-package`). There is no separate Engineering review stage tab.
  Until a person chooses, it opens the stage that needs attention. ArrowLeft, ArrowRight, ArrowUp, ArrowDown, Home and
  End move between the tabs; ArrowUp and ArrowDown are there because the tabs can stack. With a design error the KiCad tab says "1 error", never "Clean". The
  summary stacks by the width of the Checks page, so a docked Inspect counts. KiCad checks keeps the rule-family
  master-detail and a 78ch finding measure, and lists every finding, also those of Trace's own design checks.
  The sibling `#design-notes` panel labelled "Board notes" stays in every stage and
  never shrinks.
- Release package discloses only the next step. While something blocks it, it shows the cards of the active blockers
  and no build button; what passed is one quiet line at the bottom. The review card counts only what the package
  requires ("1 required") and its jump says "Review 1 required item" or "Review N required items". The one primary
  button is the jump to the first blocker, then "Build manufacturing package", then the download. "Recheck package" and
  "Rebuild" are secondary, and so is "Check package", which stands in place of the build while the owner's sign-off is
  missing and runs the production gate. There is no choice of release: "Post-build bench checks" appears only when the server asks for the owner's approval. `#package-panel` is a
  direct child of `#checks-panel`, never inside another panel. Its stage tab has no "review only" tag, because the web
  app does not offer the review ZIP.
- A prompt for an agent is an `AgentPrompt`: a secondary copy button and a "Show prompt" link that opens the text in
  place. Its copy button is never primary.
- Notes has a
  toolbar panel, a composer panel while adding, and a list panel of `.record` notes with a 78ch
  measure. Notes are a small part of Markdown, rendered as elements and never as HTML; the page
  stays mounted while hidden, so a draft survives. Lab splits Firmware Bench and
  Instrument, and uses a sticky Circuit sidebar alongside a Scope/Events grid.
- A simulation that runs, waits or ended without a result is an entry in "Runs", on top of Simulation results. The right
  column belongs to the shown result: a run never covers, dims or moves it. Own runs show everything, those of others are
  one folded row, at most three are in view. Order: own that work, own that wait, own that ended, those of others. A run that
  takes less than a second has no entry. A run that a person stopped takes two lines, with Run again as a link; every other
  end keeps its text and its button. From three ended ones on, Dismiss all stands beside the heading.
- An open firmware run is an entry under "In progress" in the panel Runs, and a row there once it has ended, never both. The
  entry is there with the answer to its start, and goes only when the page has the detail of the ended run, in one step
  with its row. Neither depends on another list: a run stays findable behind any number of newer ones. Its name is a button that opens the record, which grows while the run works, so
  `[data-firmware-run]` stands on the name, on "Show record" or on the row, once per run. How it ended stands in
  `#firmware-run-summary` (`.lab-run-end`) with Run again. A live view is one line without a clock: the power bar has its
  clock, Power off and more time. If the shown revision does not have its device, and so no bar, Power off stands in the line.
- Firmware runs have two times in seconds. The clock follows "Emulating…", the other one always says "Chip time". Chip times
  are in seconds, computing times m:ss, limits in minutes. A run is emulated, never simulated or measured. A folded row has
  room only for the share in percent.
- What was chosen or started last stays on display, in whichever order the answers come.
- A start whose answer is lost, or takes over 20 s, is never sent again by itself. The device stays busy and says "The server gave no answer. Checking whether the run started…" until the run is found or the server has twice known of none. A refusal can be repeated at once.
- A refusal stands at the button that was pressed, with `role="alert"`: below Record in place of its note, below the power bar, below Run again, in the device card for its scenarios. The field beside Record is not `aria-invalid` for it. At Record, Run again and Power on it scrolls into view when it comes, without the focus.
- Ended firmware runs stand in the order of their end, whose age they show; the top one of this revision opens by default, never one of an older revision. Beside an open run nothing says that there are no runs. The head of a record names its time: Ended, Started or Added.
- The pins of a record above 10,000 events are drawn from marks. Where changes are closer than 3px a lane has a filled band
  (`.lab-pin-busy`) instead of lines. A level that nobody has seen is never drawn.
- A run that waits says for what: a free emulator, its turn on the processors, or what must end first.
- A run and its result are named by bench, corner and signal ("hot-plug, hot, sine 3.1 GHz"). Entries of the same name add the
  time of their start, also in the names of their buttons.
- Below 720px the entry of a run that was just started scrolls into view, without the focus, unless the person has scrolled.
- A result that arrives is shown only if its Run was the last one pressed in this page and nothing in `#lab-results` was
  used since, or if none is shown. Otherwise it is on top of the list with the tag New,
  which goes for good once the result was on display. A press that the server refuses
  does not count: what was pressed and used before it holds again.
- A run that a person picks, in `#inspector-run` or in Lab's list, is on display in Lab, Layout and 3D View until the viewed
  revision changes or Lab shows another run. A pick is a use of `#lab-results`. With the mouse it counts at once, with the
  keyboard after 400 ms of rest, because it starts the calculation of missing fields. In `#inspector-run` new runs join the list,
  but the picture changes only by a pick or by the rule for arriving results. An option names what is wrong with its run
  ("auto-reset, nominal, 1 fail"). Built-in circuits have no fields, so nothing of theirs is picked for the boards.
- An entry keeps its height while its text changes by the second or by the minute; the bar's 4px are always reserved.
  Clock left, reached value right, tabular figures. The reached value keeps its decimals. Durations are rounded up and say
  "about". The limit stands in an entry until there is an estimate, and after that only if it is not the project's.
- The time limit is always in minutes. `#lab-run-announce` speaks for own runs only, once each, and always
  names the run. Clock, reached value and
  percent are never announced. After Stop the focus is on the entry, or on the row of a firmware run, never on Run again.
- The line of the fields stays one line, as high with a button as without. Below 480px of its own width it leaves out
  `.field-status-extra`. Fields that the limit cut short have a warning dot in front.
- Everything on display (picture, legend, Places, readings, probes, impedance, validity) belongs to one finished calculation:
  `field.shown`. While others are calculated or loaded, it stays at full strength with the neutral tag "Earlier fields" in
  the legend, and changes in one step. Only the line with Stop and the choices in Detail, Layer stack and Connections belong
  to the calculation that goes on; in Lab, Layout and 3D View that line stands above the legend.
  One exception: hovering or keyboard-focusing a same-revision row in `#lab-result-list` may preview that result's Scope
  places, connections and single Place (with its reading), or its declared probes before fields are calculated. It switches
  no result and starts no calculation. Copper colours, current flow and the legend stay on `field.shown`.
- Lab checks of a general circuit are the `.data-table` `#lab-checks-table` (Check, Value, Allowed, Margin, Requirement),
  failed checks first; on phones it reflows into cards (`data-reflow='cards'`). Built-in circuits keep `.record-row`
  checks. Backends, package steps and blockers are `.record-row`, with a badge close to the name.
  The Lab models table is `.data-table`; "Not modeled" is a neutral badge. `#lab-stress-advisories-table` reuses the
  `.lab-checks-*` classes and is always labelled as calculated from simulated waveforms, never a measurement or rating.
- Key and value pairs: `.kv` on a `dl`, with `overflow-wrap: anywhere`. `.lab-cursor-values` lays out
  `.lab-cursor-row` items in a compact grid of `minmax(min(100%, 230px), 1fr)` columns, with full-width
  `[data-lab-position]` and `[data-has-direction="true"]` rows. Hover fill is gated to
  `[data-board-linked='true']`; this does not alter `.kv`.
- System notes render headings as `h4` (levels 1 and 2) and `h5` (deeper levels); Notes shows the same headings as
  bold paragraphs.
- Filters: base fields at 220px (full width at 719px or less), or a `.segmented` group.

## Feedback

- Banners: a ghost Dismiss on errors; inline actions are link buttons. Loading and empty states use
  `.empty-state` (`data-inline` inside a page or drawer). Error with no data: a title, a hint and a
  secondary Retry that calls the refresh action.
- Workspace and panel banners have an 8px radius and a tinted 1px outline, with no stripe.
- Explanatory or reference text may sit behind an (i) `InfoTip`. Disabled reasons, consequences of
  an action, certification and review-only disclaimers, errors, field hints and empty states never
  do.
  A step's (i) button may sit in its `summary` after the title; its popover note stays outside the
  `summary` and any collapsible body.
- Keep existing live regions. Do not announce one change twice. Colour is never the only signal.
- Changed lines of a system notes version or conflict carry a − or + sign, hidden from screen readers, and the words
  "Removed:" or "Added:" for them; the tint is never the only signal. Their list is the local class
  `.system-notes-diff`, not a primitive.

## Canvas

- Ground: `--color-canvas` on `.trace-viewer`. Schematic is inverted in dark only
  (`invert(1) hue-rotate(180deg)`), selected by `[data-resolved-theme='dark']` on `.trace-viewer`.
- PCB SVG in light: `adaptSvgForLightGround()` swaps exactly three KiCad defaults in `fill:` and
  `stroke:` declarations:

  | KiCad default | Layer | Light value |
  |---|---|---|
  | `#F2EDA1` | F.Silkscreen | `#6B6300` |
  | `#E8B2A7` | B.Silkscreen | `#8A4B3C` |
  | `#D0D2CD` | Edge.Cuts | `#4A4C47` |

  Copper, mask, paste, black, white, text and custom palettes pass through unchanged. Only when the
  output differs does the source label read "KiCad render", a divider, then
  "colours adapted for light mode".
- Overlay marks: a reduced-opacity `--overlay-mark` ring; full opacity and thicker when selected.
- Hover and focus hints: a row in Places, Connections, Scope or `#lab-result-list` that is hovered or focused is the third
  "considered" state. It draws a full-strength cased `--overlay-mark` ring, a connector or segment outline, or a net outline
  with a tag pill, and dims unrelated passive marks to 40%. It never moves the board or changes the selection or focus. Hints
  are drawn even when the Places or Probes checkboxes are off. `.board-mark-gap`, `.board-mark-place`, `.board-mark-label` and
  `.board-hint-svg` set `color-scheme: dark` over KiCad's dark 3D board in both modes; `.board-mark-flag` matches Lab Scope colours in light mode.
- A `result` hint (a row in `#lab-result-list`) draws the Scope rings and tags, connection triangles (Generator tagged) and one
  dashed Place ring with its reading, in both 2D Traces (`.field-marks`) and the 3D model (inside `.board-hint-svg`, retaining `color-scheme: dark`). It hides passive channel flags, connection triangles
  and the passive selected Place ring, and dims passive pad rings, gap rings and labels, and impedance labels to 40%. An
  uncalculated row, or one whose fetch failed, shows declared probes (net outlines without ground, part rings, the explicit
  generator pad) with no channel numbers, and never starts a calculation. A row from an older revision shows no hint.
- Layout stacks one image per visible KiCad layer (`[data-layer-image]`), bottom to top from the
  viewed side. Focus dims every other layer to 0.2 and keeps the focused layer and Edge.Cuts at 1.
  A selected net dims all layers to 0.18 and draws that net's tracks, vias and pads from
  `board.kicad_pcb` over them (`[data-net-highlight]`).
- With a result on Layout or Lab's board, the opacities are:

  | Situation | KiCad images | Result |
  |---|---|---|
  | Result shown | the chosen value, 35% at first; Edge.Cuts 100% | every visible copper layer |
  | Copper layer focused | others 20%; the focused one at the chosen value | that layer only |
  | Another layer focused | the same | 20% |
  | Copper layer hidden | hidden | hidden |
  | Net selected | the chosen value, not 18% | that net 100%, other nets 25% |

  Return path never dims its plane for a selected net, and field pictures belong to no net. The net
  highlight becomes a 1.5px outline, so it never covers colour. Plane fills are on until the person
  turns them off. Copper on the far side is dashed.
- A result is drawn in three sheets above KiCad's images: one canvas for the colours
  (`.field-copper`), one for the moving dashes (`.field-flow`) and an SVG for rings, flags, triangles and
  labels in screen size (`.field-marks`). Colours come from the `--field-*` tokens through
  `getComputedStyle`, in canvas and in three.js, and are read again when the appearance changes.
- Copper is coloured by its value at each pixel, never by mixing the colours of two points: a mixed colour is
  not in the legend. Tracks are at least 4.5px wide where the next copper leaves room.
- Copper under 2% of the scale during the whole run has a `--color-canvas` outline at 70% (in 3D the darker of the two,
  because KiCad's board is dark in both modes), all other copper `--overlay-mark` at 33%. The ring of a via is outlined once, on the nearest visible layer.
- For a frequency sweep, Peak over run and the highest values cover the samples up to the highest valid frequency. Above it
  the picture stays and the legend bar is hatched, with a note.
- The sentence at Connections names up to two of them. With more it counts them, and "Show" opens the list, also when
  nothing in it can be changed.
- Model corrections and neutral parameter notes stand in full in **Run details** (`#inspector-lab-run`), and their counts
  show on `#lab-run-details-toggle`. The note on unverified models stands there too, because the status tag says it already.
  Warnings (`Outside published range`, missing or unknown basis) and every other note concern this run: they stay in view in
  full, in `#lab-diagnostics`, also with a code nobody knows yet.
- Gold pad rings: up to 12 pads that can be probed all have one. On a denser board only pads with a channel, both
  ends of the shown place, pads of the part or net the person chose, and the pad under the pointer or
  considered in Places, Connections or Scope. Return pads have none, except under the pointer.
- Without KiCad's board, or over an older result, a click on copper selects the net of the result's own copper. A net that
  the design does not have is named in `.field-note` until the next click. "KiCad layers" (opacity) is left out where none
  of KiCad's layers is drawn.
- Impedance labels: the chosen net's, else at most 12 pieces more than 10% off their net's usual value.
- 3D View opens with the long side across and all corners of the board in view, with and without results.
- With reduced motion, current flow uses still arrowheads every 2 mm until Play is pressed.
  During playback, dashes follow the calculated current at a fixed slow speed, slower still
  for AC phase playback. Pause or scrubbing restores the arrows. Peak over run hides flow.
- Choosing a result never moves the board. Choosing a place moves it only if the place is out of view, marks it with
  the dashed ring alone, without boxes around the parts of its net, and focuses its copper layer only if
  that layer is hidden or behind another focus.
- Pads: a click or tap opens `#field-pad-actions` and selects the part, without opening Inspect. Copper
  selects its net. A drag does neither, and while measuring all clicks belong to Measure.
- A canvas may sit in a desk panel (`#lab-bench-board`), on `--color-canvas` and without floating
  controls. One finger scrolls the page there; two fingers, a pinch or Ctrl and the wheel zoom, and a
  double click fits.
- Part marks on Layout are outlines without a fill, and are invisible at rest.
- Bottom mirrors the board but not its text.
- Measure points and the distance read-out use `[data-measure]` and `#measure-distance`.
- Lab scope motion: columns are fixed to the axis, so a pan only shifts a trace. The lane height holds during a drag, pinch or wheel gesture and refits once after it, over 160ms, or at once with `prefers-reduced-motion: reduce`; a signal that would leave its lane grows the lane once, to the whole record.
- Lab scope reading: one reading shows at a time, at whatever the person moves. None shows during a drag, pinch or wheel gesture; after a mouse drag or a wheel gesture it returns at the pointer. Hovering beside a board never moves the shared clock.
- Lab scope cards: one per lane, in the order of the legend, never by value. A dense column reads as "low to high", never as peak, minimum or maximum, because the server may have thinned the record. Marks keep their height within the lane and step sideways when they would cover each other; they never cover a card.
- Further scope traces carry a mark near the right end while no reading shows and no gesture runs. From the 17th report trace, the mark is a letter in an outlined circle or square. Colour, shape and letter together identify a trace; the legend and readout give its name.
- Lab scope overlay: `aria-hidden`, with no `[popover]`, so it cannot close the channel settings; `#lab-readout` is its text version. A sideways swipe, or Shift with the wheel, scrolls a zoomed chart; a plain wheel scrolls the page.
- Lab scope Escape: clears a visible reading before the app's own Escape order runs, except while a `:popover-open` element exists or an editable field elsewhere has the focus.

## Scrollbars

The rule set lives in `styles/base.css`. WebKit width and height come from `--scrollbar-size`
(10px). The track and corner are transparent. The thumb uses `--scrollbar-thumb` with a 2px
transparent border and a fully rounded end; hover and active use the stronger tokens.

- The Firefox properties sit in `@supports not selector(::-webkit-scrollbar)`. Chrome 121 and later
  ignore the WebKit rules once `scrollbar-color` is set, so the guard keeps the two sets apart.
- `.scroll-quiet` hides a bar and keeps the scroll. Canvas surfaces never show a bar.
- `scrollbar-gutter: stable` is set in `styles/base.css` on `.page` (except `#lab-panel`) and on list or table scrollers that refresh on a timer.
- No other stylesheet sets `scrollbar-width`, `scrollbar-color`, `scrollbar-gutter` or `::-webkit-scrollbar`.

## Cascade layers

`tokens.css` starts with `@layer base, primitives;`. `base.css` is in `base`, `primitives.css` in
`primitives`. Token declarations and every view stylesheet are unlayered, so an unlayered rule beats
any layered one. A leftover legacy rule in a view silently overrides a primitive. View stylesheets
hold layout only; delete a leftover control rule rather than out-specify it.

## Responsive

- 1023px and below: drawers and overlay Inspect are inset, rounded overlays with a border and
  `--shadow-overlay`. Inactive tab labels are visually clipped, not `display: none`.
- 719px and below: drawers become inset rounded bottom sheets, at most 55% high, above the zoom bar,
  so the board stays visible. Both drawer panels scroll inside it.
- 719px and below: editor `.page` padding is 16px; desk pages retain zero padding; filters are full
  width and in project views "Update renders" stays in view.
- Management panel grids become one column at 719px and below. Simple records keep their action at
  the row's end; records with several fields wrap actions to their own row.
- Coarse pointers: controls reach 44px through tokens; fields use 16px text. Layer rows
  (`[data-layer]`) are 44px.
- Resize sashes are an approved 25px coarse hit target exception (`--sash-hit-coarse`), keeping
  adjacent scrollbars and controls grabbable.

## Accessibility

- Focus: `:focus-visible` is a 2px `--color-focus` outline, inset 2px so a scroller never clips it.
  Around link buttons and primary ones it is outside, or it would run through the letters.
  `.project-render-update:focus-visible .badge` also has an outside focus ring.
  `.lab-serial-terminal:focus-visible` uses an outside ring with `outline-offset: 2px`. Lab result cards (`.lab-result-row`)
  also use an outside ring with `outline-offset: 1px`, so the light-mode focus ring stays distinct from the selected card border.
- Contrast: text, status words and focus meet WCAG AA (4.5:1 text, 3:1 non-text). This is why the
  dark focus ring is `#3794ff` and light success and error are darker.
- Known gaps: the close and add buttons still sit inside `role="tablist"` (deferred, because the
  move changes behaviour tied to the sticky phone add button); the smoke test does not emulate a
  touch pointer.
- OAuth pages follow the OS light or dark mode, because no script may read `trace-theme` there.
- `.consent-actions` on the OAuth pages is a local class, not a primitive.
- The OAuth error banner also uses a tint without an inline-start stripe.

## Themes

One theme, VS Code "Modern", with two modes, dark and light. Never call the modes separate themes.

- The control is "Appearance: Auto / Dark / Light" in the app menu; Auto follows the OS.
- `light-dark()` in `tokens.css` selects the mode. `data-theme="light"` or `"dark"` on `<html>`
  forces one; no attribute means Auto.
- The preference is `localStorage['trace-theme']`; `index.html` applies it before first paint.
- To add a token: put it in `tokens.css` as `light-dark(light, dark)`, list it in the table, and use
  `var()`.

## Deliberate deviations from Ragtime Modern

- Light hover is `#ececec` and light active is `#e4e4e4`. Modern's `#f3f3f3` disappears on the
  `#f8f8f8` panel.
- Muted text equals secondary, because Modern's muted fails AA on hover surfaces.
- The workspace uses a unified 9px `--gutter`, rather than Ragtime's 8px/12px spacing.

## Checklist

Mark each item Pass, Fail or N/A. Cite `path:line` for each failure.

- Colours come from tokens (approved exceptions only). No view styles a control through an
  element or id selector, and no legacy variable or leftover control rule remains.
- Each unique boundary has a stable `id` or semantic `data-*` hook; no index-based hook.
- One `h2.page-title` per view with the correct visible or screen-reader-only treatment and focus
  target; pane titles are `h2`s; Droid Sans weights 400 or 700 only.
- Status uses the appropriate mark, tag or numeric count badge or a banner with a word; revisions
  are plain mono text, and loading, empty and error states are explicit.
- Tables use `.data-table` with opaque sticky headers; menus keep the existing dismissal path.
- Canvas uses `--color-canvas`; Schematic inverts in dark only; PCB recolour is labelled.
- No scrollbar property outside `base.css`; focus is a visible 2px ring; AA in both modes.
- The page never scrolls sideways at 390px; touch targets reach 44px except the approved sash target.
- Workspace and management pages use the desk, panel and record hierarchy, rounded panes, 9px
  gutters, no docked elevation and no nested panels.
- Wording says "light mode" or "dark mode", never "theme", for the two modes.
- Checked in dark and light, and with Auto through the Appearance control.
