import type { Component } from './types'

export type DesignTableKind = 'Components' | 'Nets' | 'BOM'
export type Sort = { column: number; direction: 'asc' | 'desc' } | null
export interface DesignRow {
  key: string
  cells: string[]
  refs: { ref: string; label: string }[]
  net?: string
}

export const columns: Record<DesignTableKind, string[]> = {
  Components: ['Reference', 'Value', 'Footprint', 'MPN', 'Position', 'Rotation'],
  Nets: ['Net', 'Pins', 'Connections'],
  BOM: ['Value', 'Footprint', 'MPN', 'Quantity', 'References'],
}

export function buildDesignRows(kind: DesignTableKind, components: Component[]): DesignRow[] {
  if (kind === 'Components') {
    return components.map(component => ({
      key: component.ref,
      cells: [component.ref, component.value, component.footprint, component.mpn ?? '', `${component.x}, ${component.y}`, String(component.rotation)],
      refs: [{ ref: component.ref, label: component.ref }],
    }))
  }
  if (kind === 'Nets') {
    const nets = new Map<string, DesignRow>()
    for (const component of components) {
      for (const [pin, net] of Object.entries(component.pins)) {
        if (!net.trim()) continue
        const row = nets.get(net) ?? { key: net, cells: [], refs: [], net }
        row.refs.push({ ref: component.ref, label: `${component.ref}.${pin}` })
        nets.set(net, row)
      }
    }
    return [...nets.values()].map(row => ({
      ...row,
      cells: [row.key, String(row.refs.length), row.refs.map(ref => ref.label).join(', ')],
    }))
  }
  const groups = new Map<string, DesignRow>()
  for (const component of components) {
    if (component.assembly === 'board-only') continue
    const key = JSON.stringify([component.mpn ?? '', component.value, component.footprint])
    const row = groups.get(key) ?? {
      key,
      cells: [component.value, component.footprint, component.mpn ?? '', '', ''],
      refs: [],
    }
    row.refs.push({ ref: component.ref, label: component.ref })
    groups.set(key, row)
  }
  return [...groups.values()].map(row => ({
    ...row,
    cells: [row.cells[0], row.cells[1], row.cells[2], String(row.refs.length), row.refs.map(ref => ref.label).join(', ')],
  }))
}

export function filterAndSortRows(rows: DesignRow[], filter: string, sort: Sort): DesignRow[] {
  const query = filter.trim().toLocaleLowerCase()
  const result = rows.filter(row => row.cells.some(cell => cell.toLocaleLowerCase().includes(query)))
  if (sort) {
    result.sort((a, b) => (a.cells[sort.column] ?? '').localeCompare(b.cells[sort.column] ?? '', undefined, { numeric: true, sensitivity: 'base' }) * (sort.direction === 'asc' ? 1 : -1))
  }
  return result
}
