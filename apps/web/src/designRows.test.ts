import { describe, expect, it } from 'vitest'
import { buildDesignRows, filterAndSortRows } from './designRows'
import type { Component } from './types'

const components: Component[] = [
  { ref: 'R2', value: '10k', footprint: 'R_0603', mpn: 'part', x: 2, y: 1, rotation: 90, pins: { '1': 'GND', '2': '' } },
  { ref: 'R1', value: '10k', footprint: 'R_0603', mpn: 'part', x: 1, y: 1, rotation: 0, pins: { '1': 'GND', '2': 'VCC' } },
  { ref: 'R3', value: '10k', footprint: 'R_0603', x: 3, y: 1, rotation: 0, pins: { '1': '  ' } },
]

describe('design table rows', () => {
  it('keeps test pads in components and nets but not in purchasing quantities', () => {
    const pad: Component = { ...components[0], ref: 'TP1', assembly: 'board-only' }
    expect(buildDesignRows('BOM', [...components, pad])).toEqual(buildDesignRows('BOM', components))
    expect(buildDesignRows('Components', [pad])[0].key).toBe('TP1')
    expect(buildDesignRows('Nets', [pad])[0].cells).toEqual(['GND', '1', 'TP1.1'])
  })

  it('groups BOM by value, footprint and MPN', () => {
    const rows = buildDesignRows('BOM', components)
    expect(rows).toHaveLength(2)
    expect(rows[0].cells).toEqual(['10k', 'R_0603', 'part', '2', 'R2, R1'])
  })

  it('excludes disconnected pins and retains each connected pin', () => {
    const rows = buildDesignRows('Nets', components)
    expect(rows.map(row => row.cells)).toEqual([['GND', '2', 'R2.1, R1.1'], ['VCC', '1', 'R1.2']])
  })

  it('filters case-insensitively and sorts naturally in both directions', () => {
    const rows = buildDesignRows('Components', components)
    expect(filterAndSortRows(rows, 'R_0603', { column: 0, direction: 'asc' }).map(row => row.cells[0])).toEqual(['R1', 'R2', 'R3'])
    expect(filterAndSortRows(rows, 'r1', { column: 0, direction: 'desc' }).map(row => row.cells[0])).toEqual(['R1'])
    expect(filterAndSortRows(rows, '', { column: 0, direction: 'desc' }).map(row => row.cells[0])).toEqual(['R3', 'R2', 'R1'])
    expect(filterAndSortRows(rows, '', null)).toEqual(rows)
  })
})
