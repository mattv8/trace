import { describe, expect, it } from 'vitest'
import { boardJob, grow, labelLayouts, markName, marks, staticView, topLayers } from './labBoard'
import type { Project, Job } from './types'
import type { HumanIoPart } from './firmwareLive'
import type { BoardGeometry } from './boardGeometry'

const files = ['pcb-Edge_Cuts.svg', 'pcb-F_Cu.svg', 'pcb-F_Mask.svg', 'pcb-F_Silkscreen.svg', 'board.kicad_pcb']
const job = (id: string, changes: Partial<Job> = {}): Job => ({ id, revision: 'r1', kind: 'preview', status: 'ready', findings: [], files, ...changes })
const project = { jobs: [job('wrong', { revision: 'r2' }), job('bad', { files: [] }), job('other', { kind: 'checks' }), job('new'), job('old')] } as Project
const part: HumanIoPart = { ref: 'K1', kind: 'relay', label: 'AQY212S', mcu: 'U1', gpio: 25, net: null, active: 1, released: null, pull: null, via: null, strap: false, traced: true, reason: null }
const reading = { part, state: 'on' as const, word: 'Closed', line: 'Closed when GPIO25 is high' }
const board: BoardGeometry = { tracks: [], zones: [], vias: [], parts: [{ ref: 'K1', x: -1, y: 2, width: 3, height: 4 }], pads: [{ ref: 'K1', number: '1', net: '', x: 0, y: 0, d: '', layers: ['B.Cu', 'B.Mask'] }] }

describe('lab board helpers', () => {
  it('chooses the newest matching complete preview', () => {
    expect(boardJob(project, 'r1')).toEqual({ jobId: 'new', files })
    expect(boardJob(project, 'missing')).toBeNull()
    for (const missing of ['pcb-Edge_Cuts.svg', 'pcb-F_Cu.svg', 'board.kicad_pcb']) {
      expect(boardJob({ ...project, jobs: [job('incomplete', { files: files.filter(file => file !== missing) })] }, 'r1')).toBeNull()
    }
  })
  it('selects top layers and fixes view settings', () => {
    const layers = topLayers([...files, 'pcb-B_Cu.svg'])
    expect(layers.map(layer => layer.name)).toEqual(['Edge.Cuts', 'F.Silkscreen', 'F.Mask', 'F.Cu'])
    const view = staticView(layers)
    expect(view.flipped).toBe(false)
    expect(view.focus).toBeNull()
    expect(layers.every(layer => view.isVisible(layer.name) && view.fillShown(layer.name))).toBe(true)
  })
  it('clips boxes, identifies bottom pads and skips missing parts', () => {
    const result = marks([reading, { ...reading, part: { ...part, ref: 'D1' } }], board, [0, 0, 10, 10])
    expect(result).toEqual([{ reading, box: { x: 0, y: 2, width: 2, height: 4 }, side: 'bottom' }])
    expect(marks([reading], { ...board, pads: [{ ...board.pads[0], layers: ['*.Cu'] }] }, [0, 0, 10, 10])[0].side).toBe('top')
  })
  it('grows around the centre without shrinking', () => {
    expect(grow({ x: 1, y: 2, width: 2, height: 8 }, 4)).toEqual({ x: 0, y: 2, width: 4, height: 8 })
  })
  it('uses component placement when the board has no box', () => {
    const component = { ref: 'K1', x: 5, y: 6, value: '', footprint: '', rotation: 0, pins: {} }
    expect(marks([reading], { ...board, parts: [] }, [0, 0, 10, 10], [component])[0].box).toEqual({ x: 4, y: 5, width: 2, height: 2 })
  })
  it('keeps overlapping labels short and places edge labels above', () => {
    const result = labelLayouts([
      { reading, side: 'top', box: { x: 10, y: 8, width: 2, height: 2 } },
      { reading: { ...reading, part: { ...part, ref: 'K2' } }, side: 'top', box: { x: 13, y: 8, width: 2, height: 2 } },
    ], [0, 0, 100, 10], 1)
    expect(result.map(label => label.text)).toEqual(['K1', 'K2'])
    expect(result[0].y).toBeLessThan(8)
  })
  it('names states, all kinds and bottom parts', () => {
    for (const kind of ['led', 'relay', 'button', 'reset', 'analog'] as const) {
      expect(markName({ reading: { ...reading, part: { ...part, kind } }, box: board.parts[0], side: 'top' })).toBe('K1 AQY212S: Closed. Closed when GPIO25 is high.')
    }
    expect(markName({ reading, box: board.parts[0], side: 'bottom' })).toBe('K1 AQY212S: Closed. Closed when GPIO25 is high. On the bottom side.')
    expect(markName({ reading: { ...reading, state: 'unknown', word: 'Unknown', line: 'No path' }, box: board.parts[0], side: 'top' })).toBe('K1 AQY212S: Unknown. No path.')
    expect(markName({ reading: { ...reading, part: { ...part, kind: 'reset' }, word: '', line: 'Switches the device off and on' }, box: board.parts[0], side: 'top' })).toBe('K1 AQY212S: Switches the device off and on.')
  })
})
