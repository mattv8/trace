import { useEffect, useMemo, useRef, useState } from 'react'
import type { Component } from './types'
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

  useEffect(() => {
    writeStoredStates(stored.projectName, stored.states)
  }, [stored])

  useEffect(() => {
    setOpenMenu(null)
  }, [kind])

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

  return (
    <section ref={sectionRef} className="design-table" data-design-table={kind.toLowerCase()} aria-label={`${kind} table`}>
      <div className="design-table-toolbar" data-design-table-toolbar>
        <h2>{kind}</h2>
        <label>
          <span className="design-table-visually-hidden">Filter {kind}</span>
          <input type="search" placeholder={`Filter ${kind.toLowerCase()}…`} value={state.filter} onChange={event => updateState({ filter: event.target.value.slice(0, maxFilterLength) })} />
        </label>
        <span className="design-table-count">{rows.length} {rows.length === 1 ? 'row' : 'rows'}</span>
      </div>
      <div className="design-table-scroll" data-design-table-scroll tabIndex={0} aria-label={`${kind} table scroll area`}>
        <table>
          <thead><tr>{columns[kind].map((column, index) => (
            <th key={column} scope="col" aria-sort={state.sort?.column === index ? (state.sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}>
              <details className="design-table-sort" open={openColumn === index}>
                <summary aria-label={`Sort ${column}`} onClick={event => {
                  event.preventDefault()
                  toggleMenu(index)
                }}>{column}<span aria-hidden="true"> ▾</span></summary>
                <div className="design-table-sort-menu">
                  <button type="button" onClick={() => chooseSort({ column: index, direction: 'asc' })}>Ascending</button>
                  <button type="button" onClick={() => chooseSort({ column: index, direction: 'desc' })}>Descending</button>
                  <button type="button" onClick={() => chooseSort(null)}>Clear sort</button>
                </div>
              </details>
            </th>
          ))}</tr></thead>
          <tbody>
            {rows.map(row => <tr key={row.key}>
              {row.cells.map((cell, index) => {
                const refsCell = (kind === 'Components' && index === 0) || (kind === 'Nets' && index === 2) || (kind === 'BOM' && index === 4)
                return <td key={index}>
                  {refsCell ? row.refs.map((ref, refIndex) => <span key={`${ref.ref}-${ref.label}`}>{refIndex > 0 && ', '}<button className="design-table-link" type="button" onClick={() => onSelect(ref.ref)}>{ref.label}</button></span>)
                    : kind === 'Nets' && index === 0 && row.net ? <button className="design-table-link" type="button" onClick={() => onNet(row.net!)}>{cell}</button>
                      : cell}
                </td>
              })}
            </tr>)}
          </tbody>
        </table>
        {rows.length === 0 && <p className="design-table-empty">{state.filter ? 'No matching rows.' : `No ${kind.toLowerCase()} in this revision.`}</p>}
      </div>
    </section>
  )
}
