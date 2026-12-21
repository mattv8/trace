import { useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import type { Component, Job, Project } from './types'

export const fixedTabs = ['Files', 'Schematic', 'PCB', '3D'] as const
export const extraTabs = ['Components', 'Nets', 'BOM', 'Checks', 'Lab'] as const
export const tabLabel = (tab: string) => tab === 'PCB' ? 'Layout' : tab === '3D' ? '3D View' : tab

type IconName = 'Files' | 'Schematic' | 'PCB' | '3D' | 'Components' | 'Nets' | 'BOM' | 'Checks' | 'Lab' | 'Library' | 'Objects' | 'View' | 'Review' | 'Plus' | 'Inspect' | 'Menu' | 'Close'

export function Icon({ name }: { name: IconName }) {
  const paths: Record<IconName, string> = {
    Files: 'M4 2h7l4 4v12H4z M11 2v4h4',
    Schematic: 'M2 10h4m8 0h4M6 6v8l8-4z',
    PCB: 'M3 3h14v14H3z M6 3v4h4V3 M10 17v-4h4v4 M3 10h3m8 0h3',
    '3D': 'M10 2l7 4v8l-7 4-7-4V6z M3 6l7 4 7-4 M10 10v8',
    Components: 'M5 5h10v10H5z M8 2v3m4-3v3M8 15v3m4-3v3M2 8h3m-3 4h3m10-4h3m-3 4h3',
    Nets: 'M4 5h5v5h6 M9 10v5H5 M3 4h2v2H3z M14 9h2v2h-2z M4 14h2v2H4z',
    BOM: 'M4 3h12v14H4z M7 7h6M7 10h6M7 13h6',
    Checks: 'M3 10l4 4L17 4 M11 14h6',
    Lab: 'M7 2h6 M8 2v6l-5 8c-.5 1 0 2 1 2h12c1 0 1.5-1 1-2l-5-8V2 M6 13h8',
    Library: 'M3 3h4v14H3z M8 3h4v14H8z M13 4l3-1 2 13-3 1z',
    Objects: 'M3 4h14v4H3z M3 10h14v6H3z M6 6h.1M6 13h.1',
    View: 'M2 10s3-5 8-5 8 5 8 5-3 5-8 5-8-5-8-5z M10 7a3 3 0 100 6 3 3 0 000-6z',
    Review: 'M4 3h12v14H4z M7 8l2 2 4-4 M7 13h6',
    Plus: 'M10 4v12 M4 10h12',
    Inspect: 'M3 3h14v14H3z M12 3v14',
    Menu: 'M3 5h14M3 10h14M3 15h14',
    Close: 'M5 5l10 10M15 5L5 15',
  }
  return <svg aria-hidden="true" width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>
}

export function orderedTabs(openTabs: string[]) {
  return [...fixedTabs.slice(0, 2), ...openTabs.filter(item => ['Components', 'Nets', 'BOM'].includes(item)), ...fixedTabs.slice(2), ...openTabs.filter(item => !['Components', 'Nets', 'BOM'].includes(item))]
}

interface ViewTabsProps {
  tab: string
  openTabs: string[]
  worst?: string
  findingCount: number
  addOpen: boolean
  inspectorOpen: boolean
  onActivate: (tab: string) => void
  onClose: (tab: string) => void
  onAddOpen: (open: boolean) => void
  onInspector: () => void
}

export function ViewTabs(props: ViewTabsProps) {
  const tabs = orderedTabs(props.openTabs)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [menuPosition, setMenuPosition] = useState({ left: 0, top: 0 })
  useLayoutEffect(() => {
    document.getElementById(`tab-${props.tab}`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [props.tab, props.openTabs])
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
    <nav id="view-tabs" aria-label="Project views">
      <div className="tab-group" role="tablist" aria-label="Project views">
        {tabs.map(item => (
          <span className="tab-item" key={item}>
            <button id={`tab-${item}`} role="tab" aria-selected={props.tab === item}
              tabIndex={props.tab === item ? 0 : -1} className={props.tab === item ? 'active' : ''}
              title={tabLabel(item)} onClick={() => props.onActivate(item)}
              onKeyDown={event => onTabKey(event, item)}>
              <Icon name={item as IconName} /> <span>{tabLabel(item)}</span>
              {item === 'Checks' && props.worst && <span className={`count severity ${props.worst}`} aria-label={`${props.findingCount} unique findings, worst severity ${props.worst}`}>{props.findingCount}</span>}
            </button>
            {props.openTabs.includes(item) && <button className="close-tab" aria-label={`Close ${item} view`} onClick={() => props.onClose(item)}><Icon name="Close" /></button>}
          </span>
        ))}
        <span className="menu-wrap">
          <button ref={triggerRef} id="add-view-trigger" aria-label="Add view" aria-expanded={props.addOpen}
            disabled={props.openTabs.length === extraTabs.length}
            title={props.openTabs.length === extraTabs.length ? 'All views open' : 'Add view'}
            onClick={() => props.onAddOpen(!props.addOpen)}><Icon name="Plus" /></button>
          {props.addOpen && <div ref={menuRef} id="add-view-menu" style={{ left: menuPosition.left, top: menuPosition.top, right: 'auto' }}>{extraTabs.filter(item => !props.openTabs.includes(item)).map(item => (
            <button key={item} onClick={() => { props.onActivate(item); props.onAddOpen(false) }}>{item}</button>
          ))}</div>}
        </span>
      </div>
      <button id="inspector-toggle" aria-label="Inspector" aria-controls="inspector" aria-expanded={props.inspectorOpen} disabled={props.tab === 'Lab'} onClick={props.onInspector}><Icon name="Inspect" /> <span>Inspect</span></button>
    </nav>
  )
}

export function ToolRail({ objectsOpen, viewOpen, onObjects, onView, onLibrary, onReview }: {
  objectsOpen: boolean; viewOpen: boolean; onObjects: () => void; onView: () => void; onLibrary: () => void; onReview: () => void
}) {
  return <div id="tool-rail" role="toolbar" aria-label="Canvas tools">
    <button id="library-trigger" aria-label="Library" title="Library" onClick={onLibrary}><Icon name="Library" /></button>
    <button id="objects-trigger" aria-label="Objects" title="Objects" aria-expanded={objectsOpen} aria-controls="objects-panel" onClick={onObjects}><Icon name="Objects" /></button>
    <button id="view-trigger" aria-label="View" title="View" aria-expanded={viewOpen} aria-controls="view-panel" onClick={onView}><Icon name="View" /></button>
    <button id="review-trigger" aria-label="Review" title="Review" onClick={onReview}><Icon name="Review" /></button>
  </div>
}

type NetPins = Map<string, { ref: string; pin: string }[]>

export function Drawers({ objectsOpen, viewOpen, components, filtered, selected, search, nets, onSearch, onSelect, onNet, onViewPanel }: {
  objectsOpen: boolean; viewOpen: boolean; components: Component[]; filtered: Component[]; selected: string
  search: string; nets: NetPins; onSearch: (search: string) => void; onSelect: (ref: string) => void
  onNet: (net: string) => void; onViewPanel: (node: HTMLElement | null) => void
}) {
  if (!objectsOpen && !viewOpen) return null
  return <div id="drawers">
    {objectsOpen && <section id="objects-panel">
      <h2>Objects <span>{components.length}</span></h2>
      <label className="search">
        <span className="sr-only">Search components</span>
        <input placeholder="Search components…" value={search} onChange={event => onSearch(event.target.value)} />
      </label>
      <div id="component-list">
        {filtered.map(item => <button key={item.ref} data-component-ref={item.ref}
          className={`component-row ${selected === item.ref ? 'selected' : ''}`} onClick={() => onSelect(item.ref)}>
          <strong>{item.ref}</strong><span>{item.value}</span><small>{item.footprint}</small>
        </button>)}
        {!filtered.length && <p className="muted list-empty">No matching components.</p>}
      </div>
      <h2>Nets</h2>
      <div className="net-list">{[...nets].map(([net, pins]) =>
        <button key={net} onClick={() => onNet(net)}>{net} <span>{pins.length}</span></button>
      )}</div>
    </section>}
    {viewOpen && <section id="view-panel" ref={onViewPanel}><h2>View</h2></section>}
  </div>
}

export function Inspector({ project, part, selected, selectedNet, nets, comparisonRevision, latest, onClose, onClear, onNet, onSelect, onCompare, onFiles }: {
  project: Project | null; part?: Component; selected: string; selectedNet: string; nets: NetPins
  comparisonRevision: string; latest?: Job; onClose: () => void; onClear: () => void
  onNet: (net: string) => void; onSelect: (ref: string) => void; onCompare: (revision: string) => void; onFiles: () => void
}) {
  return <aside id="inspector">
    <div className="inspector-heading"><strong>Inspect</strong><button aria-label="Close inspector" onClick={onClose}><Icon name="Close" /></button></div>
    {part ? <section id="component-details" aria-label={`Component ${part.ref} details`}>
      <div className="details-heading"><strong>{part.ref}</strong><button onClick={onClear} aria-label="Clear selection"><Icon name="Close" /></button></div>
      <p>{part.value}</p>
      <dl>
        <dt>Footprint</dt><dd>{part.footprint}</dd>
        {part.mpn && <><dt>MPN</dt><dd>{part.mpn}</dd></>}
        <dt>Position</dt><dd>{part.x}, {part.y} mm</dd><dt>Rotation</dt><dd>{part.rotation}°</dd>
      </dl>
      <h2>Pins</h2>
      {Object.entries(part.pins ?? {}).map(([pin, net]) => net
        ? <button className="pin-row" key={pin} aria-label={`Trace net ${net}, pin ${pin}`} aria-pressed={selectedNet === net} onClick={() => onNet(net)}><span>{pin}</span><span>{net}</span></button>
        : <div className="pin-row" key={pin}><span>{pin}</span><span>Not connected</span></div>)}
    </section> : selected ? <section id="component-details">{selected} is not in this revision. <button onClick={onClear}>Clear</button></section> : null}
    {project && <details open={!selected} id="project-details">
      <summary>Project details</summary>
      <h2>Project</h2><strong>{project.name}</strong><p className="muted">{project.revision.slice(0, 12)}</p>
      <dl><dt>Board</dt><dd>{project.design.width} × {project.design.height} mm</dd><dt>Layers</dt><dd>{project.design.layers}</dd><dt>Components</dt><dd>{project.design.components.length}</dd></dl>
      <h2>Compare</h2>
      <label><span className="sr-only">Compare</span><select value={comparisonRevision} onChange={event => onCompare(event.target.value)}>
        <option value="">None</option>
        {project.history.filter(item => item !== project.revision).map(item => <option key={item} value={item}>{item.slice(0, 12)}</option>)}
      </select></label>
      <h2>Latest job</h2><p>{latest ? `${latest.kind}: ${latest.status}` : 'No jobs'}</p>
      <button className="notice-link" onClick={onFiles}>Open Files</button>
    </details>}
    {selectedNet && <section id="net-details">
      <h2>Net {selectedNet} · {nets.get(selectedNet)?.length ?? 0} pins</h2>
      <button onClick={() => onNet('')}>Clear net</button>
      {(nets.get(selectedNet) ?? []).map(entry => <button key={`${entry.ref}.${entry.pin}`} onClick={() => onSelect(entry.ref)}>{entry.ref}.{entry.pin}</button>)}
    </section>}
  </aside>
}
