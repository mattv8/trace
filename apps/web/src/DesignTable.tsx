import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { Component } from './types'
import { Icon } from './EditorShell'
import { buildDesignRows, columns, filterAndSortRows, type DesignTableKind, type Sort } from './designRows'
import './DesignTable.css'

interface DesignTableProps {
  kind: DesignTableKind
  projectName: string
  components: Component[]
  onSelect: (ref: string) => void
  onNet: (net: string) => void
}

interface TableState {
  filter: string
  sort: Sort
}

type TableStates = Record<DesignTableKind, TableState>

interface StoredStates {
  projectName: string
  states: TableStates
}

interface OpenMenu {
  kind: DesignTableKind
  column: number
}

const kinds: DesignTableKind[] = ['Components', 'Nets', 'BOM']
const maxFilterLength = 200

function emptyStates(): TableStates {
  return {
    Components: { filter: '', sort: null },
    Nets: { filter: '', sort: null },
    BOM: { filter: '', sort: null },
  }
}

function storageKey(projectName: string): string {
  return `trace.designTables.v1:${projectName}`
}

function sessionStore(): Storage | null {
  try {
    return window.sessionStorage
  } catch {
    return null
  }
}

function parseSort(value: unknown, kind: DesignTableKind): Sort | undefined {
  if (value === null) return null
  if (typeof value !== 'object' || value === null) return undefined
  const { column, direction } = value as Record<string, unknown>
  if (typeof column !== 'number' || !Number.isInteger(column) || column < 0 || column >= columns[kind].length) return undefined
  if (direction !== 'asc' && direction !== 'desc') return undefined
  return { column, direction }
}

function readStoredStates(projectName: string): TableStates {
  const states = emptyStates()
  const raw = sessionStore()?.getItem(storageKey(projectName))
  if (!raw) return states
  let parsed: unknown
  try {
    parsed = JSON.parse(raw)
  } catch {
    return states
  }
  if (typeof parsed !== 'object' || parsed === null) return states
  for (const kind of kinds) {
    const entry = (parsed as Record<string, unknown>)[kind]
    if (typeof entry !== 'object' || entry === null) continue
    const { filter, sort } = entry as Record<string, unknown>
    if (typeof filter === 'string' && filter.length <= maxFilterLength) states[kind].filter = filter
    const storedSort = parseSort(sort, kind)
    if (storedSort !== undefined) states[kind].sort = storedSort
  }
  return states
}

function writeStoredStates(projectName: string, states: TableStates): void {
  const store = sessionStore()
  if (!store) return
  try {
    store.setItem(storageKey(projectName), JSON.stringify(states))
  } catch {
    // Storage full or blocked: keep the state in memory only.
  }
}

export function DesignTable({ kind, projectName, components, onSelect, onNet }: DesignTableProps) {
  const [stored, setStored] = useState<StoredStates>(() => ({ projectName, states: readStoredStates(projectName) }))
  if (stored.projectName !== projectName) setStored({ projectName, states: readStoredStates(projectName) })
  const { states } = stored
  const state = states[kind]
  const [openMenu, setOpenMenu] = useState<OpenMenu | null>(null)
  const openColumn = openMenu?.kind === kind ? openMenu.column : null
  const sectionRef = useRef<HTMLElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const [menuPosition, setMenuPosition] = useState({ left: 8, top: 8 })

  useEffect(() => {
    writeStoredStates(stored.projectName, stored.states)
  }, [stored])

  useEffect(() => {
    setOpenMenu(null)
  }, [kind])

  useLayoutEffect(() => {
    if (openColumn === null) return
    const updatePosition = () => {
      const details = sectionRef.current?.querySelector<HTMLDetailsElement>('details.design-table-sort[open]')
      const summary = details?.querySelector('summary')
      const menu = details?.querySelector<HTMLElement>('.design-table-sort-menu')
      if (!summary || !menu) return
      const rect = summary.getBoundingClientRect()
      const next = {
        left: Math.max(8, Math.min(rect.left, window.innerWidth - menu.offsetWidth - 8)),
        top: Math.max(8, Math.min(rect.bottom, window.innerHeight - menu.offsetHeight - 8)),
      }
      setMenuPosition(current => current.left === next.left && current.top === next.top ? current : next)
    }
    updatePosition()
    const scroller = scrollRef.current
    window.addEventListener('resize', updatePosition)
    scroller?.addEventListener('scroll', updatePosition)
    return () => {
      window.removeEventListener('resize', updatePosition)
      scroller?.removeEventListener('scroll', updatePosition)
    }
  }, [openColumn, kind])

  useEffect(() => {
    if (openColumn === null) return
    const openDetails = () => sectionRef.current?.querySelector<HTMLDetailsElement>('details.design-table-sort[open]') ?? null
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (event.target instanceof Node && openDetails()?.contains(event.target)) return
      setOpenMenu(null)
    }
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      openDetails()?.querySelector('summary')?.focus()
      setOpenMenu(null)
    }
    document.addEventListener('pointerdown', closeOnOutsideClick)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsideClick)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [openColumn])

  const rows = useMemo(() => filterAndSortRows(buildDesignRows(kind, components), state.filter, state.sort), [kind, components, state.filter, state.sort])

  const updateState = (next: Partial<TableState>) => {
    setStored(current => ({
      ...current,
      states: { ...current.states, [kind]: { ...current.states[kind], ...next } },
    }))
  }
  const toggleMenu = (column: number) => setOpenMenu(current => current?.kind === kind && current.column === column ? null : { kind, column })
  const chooseSort = (next: Sort) => {
    updateState({ sort: next })
    setOpenMenu(null)
  }
  const titleId = `design-table-title-${kind.toLowerCase()}`

  return (
    <section ref={sectionRef} className="design-table" data-design-table={kind.toLowerCase()} aria-labelledby={titleId}>
      <div className="toolbar design-table-toolbar" data-design-table-toolbar>
        <h2 id={titleId} className="page-title sr-only" tabIndex={-1}>{kind}</h2>
        <label>
          <span className="sr-only">Filter {kind}</span>
          <input className="field-control design-table-filter" type="search" placeholder={`Filter ${kind.toLowerCase()}…`} value={state.filter} onChange={event => updateState({ filter: event.target.value.slice(0, maxFilterLength) })} />
        </label>
        <span className="design-table-count muted">{rows.length} {rows.length === 1 ? 'row' : 'rows'}</span>
      </div>
      <div ref={scrollRef} className="design-table-scroll" data-design-table-scroll tabIndex={0} aria-label={`${kind} table scroll area`}>
        <table className="data-table" data-design-table-grid={kind.toLowerCase()}>
          <thead><tr>{columns[kind].map((column, index) => (
            <th key={column} scope="col" aria-sort={state.sort?.column === index ? (state.sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}>
              <details className="design-table-sort" open={openColumn === index}>
                <summary aria-label={`Sort ${column}`} onClick={event => {
                  event.preventDefault()
                  toggleMenu(index)
                }}>{column}<span className={state.sort?.column === index ? 'design-table-sorted' : 'muted'} aria-hidden="true"> {state.sort?.column === index ? (state.sort.direction === 'asc' ? '↑' : '↓') : <Icon name="Chevron" />}</span></summary>
                <div className="menu design-table-sort-menu" data-sort-menu style={menuPosition}>
                  <button className="menu-item" type="button" onClick={() => chooseSort({ column: index, direction: 'asc' })}>Ascending</button>
                  <button className="menu-item" type="button" onClick={() => chooseSort({ column: index, direction: 'desc' })}>Descending</button>
                  <button className="menu-item" type="button" onClick={() => chooseSort(null)}>Clear sort</button>
                </div>
              </details>
            </th>
          ))}</tr></thead>
          <tbody>
            {rows.map(row => <tr data-design-row={row.key} key={row.key}>
              {row.cells.map((cell, index) => {
                const refsCell = (kind === 'Components' && index === 0) || (kind === 'Nets' && index === 2) || (kind === 'BOM' && index === 4)
                return <td key={index}>
                  {refsCell ? row.refs.map((ref, refIndex) => <span key={`${ref.ref}-${ref.label}`}>{refIndex > 0 && ', '}<button className="btn mono" data-variant="link" type="button" onClick={() => onSelect(ref.ref)}>{ref.label}</button></span>)
                    : kind === 'Nets' && index === 0 && row.net ? <button className="btn mono" data-variant="link" type="button" onClick={() => onNet(row.net!)}>{cell}</button>
                      : cell}
                </td>
              })}
            </tr>)}
          </tbody>
        </table>
        {rows.length === 0 && <p className="empty-state" data-inline>{state.filter ? 'No matching rows.' : `No ${kind.toLowerCase()} in this revision.`}</p>}
      </div>
    </section>
  )
}
