import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from 'react'
import type { ActionBadge } from './checksBadge'
import { FieldDetails, type FieldDetailsProps } from './FieldDetails'
import { CountMark, InspectorSection } from './InspectorSection'
import { showsSimulation, takeRequest, useInspectorFolds, type InspectorFolds } from './inspectorSections'
import { MetaRow } from './MetaRow'
import { fabricationSummaryItems, resolveFabricationTarget } from './package'
import { formatRevision, formatRevisionDate, RevisionSelect, RevisionText, type RevisionMeta } from './RevisionSelect'
import { ResizeHandle } from './ResizeHandle'
import { viewPanelBounds } from './panelSizes'
import { useResizablePane } from './useResizablePane'
import { relativeTime } from './labRuns'
import type { Component, Project, RoutedPathResult } from './types'
import { formatMmPair, RoutePair, RoutedReturn, routeReasonText, routeTone, routeWord } from './routedPathUi'
import { LabCircuitRunDetails, type LabCircuitInspectorData } from './LabCircuitRunDetails'

export const fixedTabs = ['Files', 'Schematic', 'PCB', '3D', 'Lab'] as const
export const extraTabs = ['Components', 'Nets', 'BOM', 'Checks', 'Notes'] as const
export const tabLabel = (tab: string) => tab === 'PCB' ? 'Layout' : tab === '3D' ? '3D View' : tab

type IconName = 'Files' | 'Schematic' | 'PCB' | '3D' | 'Components' | 'Nets' | 'BOM' | 'Checks' | 'Notes' | 'Lab' | 'Objects' | 'View' | 'Review' | 'Plus' | 'Inspect' | 'Menu' | 'Close' | 'Chevron' | 'Download' | 'Info'

export function Icon({ name }: { name: IconName }) {
  const paths: Record<IconName, string> = {
    Info: 'M10 2.5a7.5 7.5 0 100 15 7.5 7.5 0 000-15z M10 9v5 M10 6.5v.01',
    Download: 'M10 3v10m0 0l-3.5-3.5M10 13l3.5-3.5M4 16.5h12',
    Files: 'M4 2h7l4 4v12H4z M11 2v4h4',
    Schematic: 'M2 10h4m8 0h4M6 6v8l8-4z',
    PCB: 'M3 3h14v14H3z M6 3v4h4V3 M10 17v-4h4v4 M3 10h3m8 0h3',
    '3D': 'M10 2l7 4v8l-7 4-7-4V6z M3 6l7 4 7-4 M10 10v8',
    Components: 'M5 5h10v10H5z M8 2v3m4-3v3M8 15v3m4-3v3M2 8h3m-3 4h3m10-4h3m-3 4h3',
    Nets: 'M4 5h5v5h6 M9 10v5H5 M3 4h2v2H3z M14 9h2v2h-2z M4 14h2v2H4z',
    BOM: 'M4 3h12v14H4z M7 7h6M7 10h6M7 13h6',
    Checks: 'M3 10l4 4L17 4 M11 14h6',
    Notes: 'M4 3h12v9l-5 5H4z M11 17v-5h5 M7 7h6 M7 10h3',
    Lab: 'M7 2h6 M8 2v6l-5 8c-.5 1 0 2 1 2h12c1 0 1.5-1 1-2l-5-8V2 M6 13h8',
    Objects: 'M3 4h14v4H3z M3 10h14v6H3z M6 6h.1M6 13h.1',
    View: 'M2 10s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5z M10 7a3 3 0 100 6 3 3 0 000-6z',
    Review: 'M4 3h12v14H4z M7 8l2 2 4-4 M7 13h6',
    Plus: 'M10 4v12 M4 10h12',
    Inspect: 'M3 3h14v14H3z M12 3v14',
    Menu: 'M3 5h14M3 10h14M3 15h14',
    Close: 'M5 5l10 10M15 5L5 15',
    Chevron: 'M5 8l5 5 5-5',
  }
  return <svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>
}

export function orderedTabs(openTabs: string[]) {
  return [...fixedTabs.slice(0, 2), ...openTabs.filter(item => ['Components', 'Nets', 'BOM'].includes(item)), ...fixedTabs.slice(2), ...openTabs.filter(item => !['Components', 'Nets', 'BOM'].includes(item))]
}

export function capitalizeWord(value: string): string {
  return value ? value[0].toUpperCase() + value.slice(1) : value
}

function jobBadgeTone(status: string) {
  return status === 'succeeded' || status === 'complete' ? 'pass' : status === 'failed' ? 'fail' : status === 'partial' ? 'warning' : 'neutral'
}

interface ViewTabsProps {
  tab: string
  overlayActive?: boolean
  openTabs: string[]
  /** The count on Checks; null shows none. */
  checksBadge: Pick<ActionBadge, 'count' | 'tone' | 'label'> | null
  noteCount?: number
  addOpen: boolean
  inspectorOpen: boolean
  onLabSwitchHost?: (node: HTMLDivElement | null) => void
  onActivate: (tab: string) => void
  onClose: (tab: string) => void
  onAddOpen: (open: boolean) => void
  onInspector: () => void
}

export function ViewTabs(props: ViewTabsProps) {
  const tabs = orderedTabs(props.openTabs)
  const { checksBadge } = props
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [menuPosition, setMenuPosition] = useState({ left: 0, top: 0 })
  useLayoutEffect(() => {
    document.getElementById(`tab-${props.tab}`)?.closest('.tab-item')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [props.tab, props.openTabs, props.noteCount])
  useLayoutEffect(() => {
    if (!props.addOpen) return
    function positionMenu() {
      const trigger = triggerRef.current?.getBoundingClientRect()
      const menu = menuRef.current?.getBoundingClientRect()
      if (!trigger || !menu) return
      const margin = 8
      setMenuPosition({
        left: Math.max(margin, Math.min(trigger.left, window.innerWidth - menu.width - margin)),
        top: Math.max(margin, Math.min(trigger.bottom, window.innerHeight - menu.height - margin)),
      })
    }
    positionMenu()
    window.addEventListener('resize', positionMenu)
    window.addEventListener('scroll', positionMenu, true)
    return () => {
      window.removeEventListener('resize', positionMenu)
      window.removeEventListener('scroll', positionMenu, true)
    }
  }, [props.addOpen, props.openTabs])
  function onTabKey(event: KeyboardEvent<HTMLButtonElement>, item: string) {
    const index = tabs.indexOf(item)
    if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') {
      event.preventDefault()
      const next = tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length]
      props.onActivate(next)
      document.getElementById(`tab-${next}`)?.focus()
    } else if (event.key === 'Delete' && props.openTabs.includes(item)) {
      event.preventDefault()
      props.onClose(item)
      document.getElementById('tab-Schematic')?.focus()
    }
  }
  return (
    <nav id="view-tabs" aria-label="Project views" data-overlay-page={props.overlayActive || undefined}>
      <div id="view-tab-list" className="tab-group scroll-quiet" role="tablist" aria-label="Project views">
        {tabs.map(item => (
          <span className="tab-item" key={item}>
            <button id={`tab-${item}`} role="tab" aria-selected={props.tab === item}
              tabIndex={props.tab === item ? 0 : -1} className={props.tab === item ? 'active' : ''}
              title={tabLabel(item)} onClick={() => props.onActivate(item)}
              onKeyDown={event => onTabKey(event, item)}>
              <Icon name={item as IconName} /> <span>{tabLabel(item)}</span>
              {item === 'Checks' && checksBadge && <span className="badge" data-variant="count" data-status={checksBadge.tone} aria-label={checksBadge.label}>{checksBadge.count}</span>}
              {item === 'Notes' && !!props.noteCount && <span className="badge" data-variant="count" data-status="neutral" aria-label={`${props.noteCount} ${props.noteCount === 1 ? 'note' : 'notes'}`}>{props.noteCount}</span>}
            </button>
            {props.openTabs.includes(item) && <button className="icon-btn" aria-label={`Close ${item} view`} onClick={() => props.onClose(item)}><Icon name="Close" /></button>}
          </span>
        ))}
        <span className="menu-wrap">
          <button ref={triggerRef} id="add-view-trigger" className="icon-btn" aria-label="Add view" aria-expanded={props.addOpen}
            disabled={props.openTabs.length === extraTabs.length}
            title={props.openTabs.length === extraTabs.length ? 'All views open' : 'Add view'}
            onClick={() => props.onAddOpen(!props.addOpen)}><Icon name="Plus" /></button>
          {props.addOpen && <div ref={menuRef} id="add-view-menu" className="menu" style={{ left: menuPosition.left, top: menuPosition.top, right: 'auto' }}>{extraTabs.filter(item => !props.openTabs.includes(item)).map(item => (
            <button className="menu-item" key={item} onClick={() => { props.onActivate(item); props.onAddOpen(false) }}>{item}</button>
          ))}</div>}
        </span>
      </div>
      {props.tab === 'Lab' && !props.overlayActive && <div id="lab-part-switch" className="lab-part-tray" role="group" aria-label="Lab part" ref={props.onLabSwitchHost} />}
      <button id="inspector-toggle" type="button" className="icon-btn inspector-toggle" aria-label="Inspector" aria-controls="inspector" aria-expanded={props.inspectorOpen} onClick={props.onInspector}><Icon name="Inspect" /> <span>Inspect</span></button>
    </nav>
  )
}

export function ToolRail({ objectsOpen, viewOpen, onObjects, onView, onBom, onReview }: {
  objectsOpen: boolean; viewOpen: boolean; onObjects: () => void; onView: () => void; onBom: () => void; onReview: () => void
}) {
  return <div id="tool-rail" role="toolbar" aria-label="Canvas tools">
    <button id="bom-trigger" className="icon-btn" data-size="lg" aria-label="BOM" title="BOM" onClick={onBom}><Icon name="BOM" /></button>
    <button id="objects-trigger" className="icon-btn" data-size="lg" aria-label="Objects" title="Objects" aria-expanded={objectsOpen} aria-controls="objects-panel" onClick={onObjects}><Icon name="Objects" /></button>
    <button id="view-trigger" className="icon-btn" data-size="lg" aria-label="View" title="View" aria-expanded={viewOpen} aria-controls="view-panel" onClick={onView}><Icon name="View" /></button>
    <button id="review-trigger" className="icon-btn" data-size="lg" aria-label="Review" title="Review" onClick={onReview}><Icon name="Review" /></button>
  </div>
}

type NetPins = Map<string, { ref: string; pin: string }[]>

export function Drawers({ objectsOpen, viewOpen, components, filtered, selected, selectedNet, search, nets, onSearch, onSelect, onNet, onViewPanel, onCloseObjects, onCloseView }: {
  objectsOpen: boolean; viewOpen: boolean; components: Component[]; filtered: Component[]; selected: string
  selectedNet: string; search: string; nets: NetPins; onSearch: (search: string) => void; onSelect: (ref: string) => void
  onNet: (net: string) => void; onViewPanel: (node: HTMLElement | null) => void; onCloseObjects: () => void; onCloseView: () => void
}) {
  const drawersRef = useRef<HTMLDivElement>(null)
  const viewPanelRef = useRef<HTMLElement>(null)
  const viewSplit = useResizablePane({
    id: 'view-panel-resize', unit: 'pixels', invert: true, enabled: objectsOpen && viewOpen, containerRef: drawersRef,
    measureBounds: () => viewPanelBounds({ drawersHeight: drawersRef.current?.clientHeight ?? 0, viewportWidth: window.innerWidth }),
    measureCurrent: () => viewPanelRef.current?.getBoundingClientRect().height ?? 0,
  })
  if (!objectsOpen && !viewOpen) return null
  return <div id="drawers" ref={drawersRef} data-view-resized={viewSplit.hasCustomSize || undefined} style={viewSplit.hasCustomSize ? { '--view-panel-height': `${viewSplit.value}px` } as CSSProperties : undefined}>
    {objectsOpen && <section id="objects-panel">
      <div className="pane-header"><h2>Objects <span className="badge" data-status="neutral" data-variant="count">{components.length}</span></h2><button className="icon-btn" aria-label="Close Objects" onClick={onCloseObjects}><Icon name="Close" /></button></div>
      <label className="search">
        <span className="sr-only">Search components</span>
        <input placeholder="Search components…" value={search} onChange={event => onSearch(event.target.value)} />
      </label>
      <div id="component-list">
        {filtered.map(item => <button key={item.ref} data-component-ref={item.ref}
          className={`list-row component-row ${selected === item.ref ? 'selected' : ''}`} onClick={() => onSelect(item.ref)}>
          <strong>{item.ref}</strong><span>{item.value}</span><small>{item.footprint}</small>
        </button>)}
        {!filtered.length && <p className="muted list-empty">No matching components.</p>}
      </div>
      <div className="pane-header"><h2>Nets</h2></div>
      <div id="net-list">{[...nets].map(([net, pins]) =>
        <button className="list-row" data-net-row={net} key={net} aria-pressed={selectedNet === net} onClick={() => onNet(net)}><span className="mono">{net}</span> <span>{pins.length}</span></button>
      )}</div>
    </section>}
    {objectsOpen && viewOpen && viewSplit.active && <ResizeHandle id="view-panel-resize" controls="view-panel" direction="vertical" ariaLabel="Resize Objects and View panels" value={viewSplit.value} defaultValue={viewSplit.defaultValue} min={viewSplit.min} max={viewSplit.max} valueUnit="pixels" onResize={viewSplit.onResize} onResizeTo={viewSplit.onResizeTo} onResizeEnd={viewSplit.onResizeEnd} onResizeCancel={viewSplit.onResizeCancel} onResizeReset={viewSplit.onResizeReset} flexGutter />}
    {viewOpen && <section id="view-panel" ref={viewPanelRef}><div className="pane-header"><h2>View</h2><button className="icon-btn" aria-label="Close View" onClick={onCloseView}><Icon name="Close" /></button></div><div id="view-options" ref={onViewPanel}><p className="muted">View options appear when a canvas is open.</p></div></section>}
  </div>
}

/** Answers each visualization request once, also when the inspector mounts again. */
const answeredVisualizationRequests = new WeakSet<object>()
/** Answers each Project details menu request once, also when the inspector mounts again. */
const answeredProjectRequests = new WeakSet<object>()
/** Answers each Run details request once, also when the inspector mounts again. */
const answeredLabRunRequests = new WeakSet<object>()
/** Where the focus goes for such a request: the chosen quantity, else one that this run has. A run without fields has no such section, and Simulation says why. */
const VISUALIZATION_TARGETS = [
  '#inspector-visualization input[name="field-result"]:checked:enabled', '#inspector-visualization input[name="field-result"]:enabled',
  '#inspector-visualization > summary', '#inspector-simulation > summary',
]

function ClearButton({ label, onClick }: { label: string; onClick: () => void }) {
  return <button className="icon-btn" aria-label={label} onClick={onClick}><Icon name="Close" /></button>
}

/** A route shown on Layout, with the layers it sits on that are hidden in this view. */
export interface InspectorRoute {
  route: RoutedPathResult
  hiddenLayers: { layer: string; segments: number }[]
  onShowLayer: (layer: string) => void
  onClear: () => void
  onBack: () => void
}

function RouteDetails({ route, hiddenLayers, onShowLayer, onClear, onBack, folds, project }: InspectorRoute & { folds: InspectorFolds; project?: RevisionMeta | null }) {
  const length = route.length_mm === null ? null : formatMmPair(route.length_mm, route.limits.max_length_mm)
  return <InspectorSection id="route-details" name="route" folds={folds} title={<>Route <RoutePair from={route.from_pad} to={route.to_pad} /></>}
    action={<><span className="badge" data-status={routeTone(route)}>{routeWord(route)}</span><ClearButton label="Clear route" onClick={() => { onClear(); document.getElementById('inspector-toggle')?.focus() }} /></>}>
    <MetaRow items={[<span className="mono">{route.rule_id}</span>, 'From Checks', ...(route.revision ? [formatRevision(project, route.revision)] : [])]} />
    {hiddenLayers.map(({ layer, segments }) => <p key={layer} className="banner" data-tone="info" data-hidden-layer={layer}>
      {segments} {segments === 1 ? 'segment is' : 'segments are'} on {layer}, which is hidden. <button className="btn" data-variant="link" type="button" onClick={() => onShowLayer(layer)}>Show {layer}</button>
    </p>)}
    <h3 className="section-title">Supply route</h3>
    {route.status === 'unknown' && <p><span className="badge" data-status="warning">Not verified</span> {routeReasonText(route.reason)}</p>}
    <dl id="route-supply-details" className="kv">
      {length && <><dt>Routed length</dt><dd>{length[0]} mm, limit {length[1]} mm</dd></>}
      {route.via_count !== null && <><dt>Vias</dt><dd>{route.via_count}, limit {route.limits.max_vias}</dd></>}
      <dt>Layers</dt><dd>{route.layers.length ? <MetaRow items={route.layers} /> : 'None'}</dd>
    </dl>
    <h3 className="section-title">Return path</h3>
    <dl id="route-return-details" className="kv">
      <dt>To</dt><dd><RoutedReturn path={route.return_path} /></dd>
    </dl>
    <p className="muted">Lengths of routed copper in this revision. They do not show stability or loop inductance.</p>
    <p><button className="btn" data-variant="link" type="button" onClick={onBack}>Back to Checks</button></p>
  </InspectorSection>
}

export interface InspectorStatusItem {
  id: 'checks' | 'package' | 'lab' | 'notes' | 'files' | 'components' | 'nets' | 'bom'
  label: string
  badge?: { text: string; tone: 'pass' | 'warning' | 'fail' | 'info' | 'neutral' }
  detail?: string
  active?: boolean
  onClick: () => void
}

function ShowOnLayoutButton({ onClick }: { onClick: () => void }) {
  return <p className="inspector-jump"><button type="button" className="btn" data-variant="link" data-inspector-jump="layout" onClick={onClick}>Show on Layout</button></p>
}

export function Inspector({ project, part, selected, selectedNet, nets, comparisonRevision, requestedRevision, onClose, onClear, onNet, onSelect, onCompare, onRevision, fieldDetails, visualizationRequest, projectRequest, labRunDetails, labRunRequest, route, activeTab, statusItems, statusSummary, onShowLayout, storageKey = 'trace-inspector-sections' }: {
  project: Project | null; part?: Component; selected: string; selectedNet: string; nets: NetPins
  comparisonRevision: string; requestedRevision?: string; onClose: () => void; onClear: () => void
  onNet: (net: string) => void; onSelect: (ref: string) => void; onCompare: (revision: string) => void; onRevision?: (revision: string) => void
  activeTab?: string; statusItems?: InspectorStatusItem[]; statusSummary?: ReactNode; onShowLayout?: () => void
  /** Only where Lab results are shown: Layout and 3D View. */
  fieldDetails?: Omit<FieldDetailsProps, 'revision' | 'selectedNet' | 'folds'>
  /** Asks to open the Visualization section and focus its quantity. Each request is a new object. */
  visualizationRequest?: object | null
  /** Asks to open the Project section and focus its summary. Each request is a new object. */
  projectRequest?: object | null
  /** Run details of Lab's circuit run, shown in the Run details section while Lab shows results. */
  labRunDetails?: LabCircuitInspectorData | null
  /** Asks the inspector to unfold and focus Run details. Each request is a new object. */
  labRunRequest?: object | null
  /** The route shown on Layout, if any. */
  route?: InspectorRoute | null
  storageKey?: string
}) {
  const runs = project?.jobs.filter(job => job.revision === project.revision) ?? []
  const folds = useInspectorFolds(storageKey, { hasSimulation: (!!fieldDetails && showsSimulation(fieldDetails.field)) || !!labRunDetails, hasSelection: !!selected || !!route })
  const revisionToFocus = useRef<{ project: string; revision: string; previous: string; source: Element | null } | null>(null)
  const viewedRevision = project?.revision ?? ''
  const showLayout = onShowLayout && activeTab && !['Schematic', 'PCB', '3D', 'Lab'].includes(activeTab)
  useEffect(() => {
    // Switching revision reloads the project and remounts the list; put focus back on the chosen row.
    const pending = revisionToFocus.current
    if (!pending) return
    const requested = requestedRevision || project?.history[0]
    if (requestedRevision !== undefined && requested && requested !== pending.revision) { revisionToFocus.current = null; return }
    if (!project) return
    if (project.name === pending.project && viewedRevision === pending.previous) return
    revisionToFocus.current = null
    if (project.name !== pending.project || viewedRevision !== pending.revision) return
    if (document.activeElement === document.body || document.activeElement === pending.source) {
      document.querySelector<HTMLElement>(`#project-revision-list [data-revision="${CSS.escape(viewedRevision)}"]`)?.focus()
    }
  }, [project, viewedRevision, requestedRevision])
  useEffect(() => {
    if (!takeRequest(visualizationRequest ?? null, answeredVisualizationRequests)) return
    folds.setOpen('visualization', true)
    // The quantity can take the focus only once its fold is open, so the focus waits for the next frame.
    requestAnimationFrame(() => VISUALIZATION_TARGETS.map(target => document.querySelector<HTMLElement>(target)).find(element => element)?.focus())
  }, [visualizationRequest])
  useEffect(() => {
    if (!takeRequest(projectRequest ?? null, answeredProjectRequests)) return
    folds.setOpen('project', true)
    requestAnimationFrame(() => document.querySelector<HTMLElement>('#project-details > summary')?.focus())
  }, [projectRequest])
  useEffect(() => {
    if (!takeRequest(labRunRequest ?? null, answeredLabRunRequests)) return
    folds.setOpen('labRun', true)
    requestAnimationFrame(() => {
      const summary = document.querySelector<HTMLElement>('#inspector-lab-run > summary')
      summary?.scrollIntoView({ block: 'nearest' })
      summary?.focus()
    })
  }, [labRunRequest])
  const switchRevision = (revision: string) => {
    if (!onRevision || revision === viewedRevision) return
    if (project) revisionToFocus.current = { project: project.name, revision, previous: viewedRevision, source: document.activeElement }
    onRevision(revision)
  }
  return <aside id="inspector">
    <div className="pane-header"><h2>Inspect</h2><button className="icon-btn" aria-label="Close inspector" onClick={onClose}><Icon name="Close" /></button></div>
    <div id="inspector-body">
    {labRunDetails && <InspectorSection id="inspector-lab-run" name="labRun" folds={folds} title="Run details" value={labRunDetails.title}>
      <LabCircuitRunDetails {...labRunDetails} />
    </InspectorSection>}
    {fieldDetails && <FieldDetails {...fieldDetails} revision={viewedRevision} selectedNet={selectedNet} folds={folds} />}
    {route && <RouteDetails {...route} folds={folds} project={project} />}
    {part ? <InspectorSection id="component-details" name="component" folds={folds} title={<span className="mono">{part.ref}</span>} value={part.value} action={<ClearButton label="Clear selection" onClick={onClear} />}>
      <p>{part.value}</p>
      <dl className="kv">
        <dt>Footprint</dt><dd>{part.footprint}</dd>
        {part.mpn && <><dt>MPN</dt><dd>{part.mpn}</dd></>}
        <dt>Position</dt><dd>{part.x}, {part.y} mm</dd><dt>Rotation</dt><dd>{part.rotation}°</dd>
      </dl>
      {showLayout && <ShowOnLayoutButton onClick={onShowLayout} />}
      <h2 className="section-title">Pins</h2>
      {Object.entries(part.pins ?? {}).map(([pin, net]) => net
        ? <button className="list-row inspector-row mono" data-pin-row={pin} key={pin} aria-label={`Trace net ${net}, pin ${pin}`} aria-pressed={selectedNet === net} onClick={() => onNet(net)}><span>{pin}</span><span>{net}</span></button>
        : <div className="list-row inspector-row" data-pin-row={pin} key={pin}><span>{pin}</span><span>Not connected</span></div>)}
    </InspectorSection> : selected ? <InspectorSection id="component-details" name="component" folds={folds} title={<span className="mono">{selected}</span>} action={<ClearButton label="Clear selection" onClick={onClear} />}>Not in this revision.</InspectorSection> : null}
    {selectedNet && <InspectorSection id="net-details" name="net" folds={folds} title={<>Net <span className="mono">{selectedNet}</span></>} mark={`${nets.get(selectedNet)?.length ?? 0} pins`} action={<ClearButton label="Clear net" onClick={() => onNet('')} />}>
      {(nets.get(selectedNet) ?? []).map(entry => <button className="list-row inspector-row mono" data-net-pin={`${entry.ref}.${entry.pin}`} key={`${entry.ref}.${entry.pin}`} onClick={() => onSelect(entry.ref)}><span>{entry.ref}.{entry.pin}</span><span>{selectedNet}</span></button>)}
      {showLayout && <ShowOnLayoutButton onClick={onShowLayout} />}
    </InspectorSection>}
    {project && !!statusItems?.length && <InspectorSection id="project-status" name="status" folds={folds} title="Status" value={statusSummary}>
      <ul id="project-status-list" className="project-status-list" role="list">
        {statusItems.map(item => <li key={item.id}><button type="button" className="list-row project-status-row" data-status-row={item.id} aria-current={item.active ? 'true' : undefined} onClick={item.onClick}>
          <span>{item.label}</span>{item.badge ? <span className="badge" data-status={item.badge.tone}>{item.badge.text}</span> : item.detail ? <span className="muted">{item.detail}</span> : null}
        </button></li>)}
      </ul>
    </InspectorSection>}
    {project && <InspectorSection id="project-details" name="project" folds={folds} title="Project" value={`${project.design.width} × ${project.design.height} mm, ${project.design.layers} layers`}>
      <dl className="kv" id="project-facts"><dt>Board</dt><dd>{project.design.width} × {project.design.height} mm</dd><dt>Layers</dt><dd>{project.design.layers}</dd><dt>Components</dt><dd>{project.design.components.length}</dd><dt>Manufacturing</dt><dd id="project-manufacturing-target"><MetaRow items={fabricationSummaryItems(resolveFabricationTarget(project.design), { includeDefault: true })} /></dd><dt>Revision</dt><dd><RevisionText meta={project} revision={project.revision} /></dd></dl>
      <section id="project-compare">
      <h2 className="section-title">Compare</h2>
      <label><span className="sr-only">Compare</span><RevisionSelect className="revision-compare-select" project={project} value={comparisonRevision} onChange={onCompare} compare /></label>
      </section>
      <section id="project-runs">
      <h2 className="section-title">Runs</h2>
      {runs.length ? <div id="project-run-list" role="list">{runs.map(job => {
        const time = relativeTime(job.created_at, new Date())
        return <div className="project-run-row" role="listitem" data-run-id={job.id} key={job.id}>
          <span>{capitalizeWord(job.kind)}</span><span className="badge" data-status={jobBadgeTone(job.status)}>{capitalizeWord(job.status)}</span>
          {time && <span className="muted project-run-time">{time}</span>}
        </div>
      })}</div> : <p className="muted" id="project-runs-empty">No runs for this revision.</p>}
      </section>
    </InspectorSection>}
    {project && onRevision && <InspectorSection id="project-revisions" name="revisions" folds={folds} title="Revisions" mark={<CountMark count={project.history.length} />}>
        <nav id="project-revision-list" className="project-revision-list" aria-label="Revisions">
          {project.history.map((item, index) => {
            const name = `Rev. ${project.history.length - index}`
            const date = formatRevisionDate(project.revision_created_at?.[item])
            const full = date ? `${name} (${date})` : name
            const isLatest = item === project.history[0]
            return <div className="project-revision-entry" data-project-revision-entry={item} key={item}><button type="button" className="list-row project-revision-row" data-revision={item}
            aria-current={item === project.revision ? 'true' : undefined}
            aria-label={`${full}${isLatest ? ', latest' : ''}`}
            onClick={() => switchRevision(item)}><span className="mono">{name}</span>{isLatest && <span className="muted project-revision-latest">Latest</span>}{date && <span className="muted">({date})</span>}</button>
            {item !== project.revision && <button type="button" className="btn" data-variant="ghost" data-compare-revision={item} aria-label={`Compare with ${full}`} aria-pressed={comparisonRevision === item} onClick={() => onCompare(comparisonRevision === item ? '' : item)}>Compare</button>}
          </div>})}
        </nav>
    </InspectorSection>}
    </div>
  </aside>
}
