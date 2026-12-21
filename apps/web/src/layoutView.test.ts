import { describe, expect, it } from 'vitest'
import { defaultVisible, isCopper, isEmptyLayer, isLegacyRender, layerColour, layerGroups, layoutLayers, parseSavedView, presetLayers, stackOrder } from './layoutView'

const files = ['pcb-B_Cu.svg', 'pcb-F_Cu.svg', 'pcb-Edge_Cuts.svg', 'pcb-F_Silkscreen.svg', 'pcb-B_Mask.svg', 'pcb-F_Fab.svg', 'pcb-F_Cu-nofill.svg', 'pcb.svg', 'other.svg']

describe('layout layers', () => {
  it('maps two, four and 32 copper layers in panel order', () => {
    expect(layoutLayers(files).map(layer => layer.name)).toEqual(['Edge.Cuts', 'F.Silkscreen', 'F.Cu', 'B.Cu', 'B.Mask', 'F.Fab'])
    for (const count of [2, 30]) {
      const inner = Array.from({ length: count }, (_, index) => `pcb-In${count - index}_Cu.svg`)
      const layers = layoutLayers([...files, ...inner])
      expect(layers.filter(layer => layer.group === 'inner').map(layer => layer.name)).toEqual(Array.from({ length: count }, (_, index) => `In${index + 1}.Cu`))
    }
    expect(layoutLayers(files).find(layer => layer.name === 'F.Cu')?.noFillFile).toBe('pcb-F_Cu-nofill.svg')
  })
  it('handles legacy and combined-only jobs', () => {
    expect(isLegacyRender(files)).toBe(false)
    expect(isLegacyRender(['pcb-F_Cu.svg'])).toBe(true)
    expect(layoutLayers(['pcb-F_Cu.svg', 'pcb-F_Cu-nofill.svg'])[0].noFillFile).toBeUndefined()
    expect(layoutLayers(['pcb.svg'])).toEqual([{ name: 'Top view', file: 'pcb.svg', group: 'top' }])
    expect(layoutLayers(['other.svg'])).toEqual([])
  })
  it('groups, defaults and applies each preset', () => {
    const layers = layoutLayers(files)
    expect(layerGroups(layers).map(group => group.id)).toEqual(['board', 'top', 'bottom', 'documentation'])
    expect(layers.filter(layer => defaultVisible(layer.name)).map(layer => layer.name)).toEqual(['Edge.Cuts', 'F.Silkscreen', 'F.Cu', 'B.Cu'])
    expect(defaultVisible('Top view')).toBe(true)
    expect(isCopper('In12.Cu')).toBe(true)
    expect(isCopper('In0.Cu')).toBe(false)
    expect(presetLayers('all', layers)).toHaveLength(6)
    expect(presetLayers('copper', layers)).toEqual(['Edge.Cuts', 'F.Cu', 'B.Cu'])
    expect(presetLayers('top', layers)).toEqual(['Edge.Cuts', 'F.Silkscreen', 'F.Cu'])
    expect(presetLayers('bottom', layers)).toEqual(['Edge.Cuts', 'B.Cu', 'B.Mask'])
  })
  it('orders drawing from the viewed side and leaves edges last', () => {
    const layers = layoutLayers([...files, 'pcb-In1_Cu.svg', 'pcb-In2_Cu.svg'])
    const front = stackOrder(layers, false).map(layer => layer.name)
    const flipped = stackOrder(layers, true).map(layer => layer.name)
    expect(front).toEqual(['B.Mask', 'B.Cu', 'In2.Cu', 'In1.Cu', 'F.Cu', 'F.Silkscreen', 'F.Fab', 'Edge.Cuts'])
    expect(flipped).toEqual([...front.slice(0, -1).reverse(), 'Edge.Cuts'])
  })
})

it('validates saved fields and rejects prototype keys', () => {
  expect(parseSavedView(null)).toEqual({ visibility: {}, fills: {}, flipped: false, labels: false })
  expect(parseSavedView('{bad')).toEqual(parseSavedView(null))
  const saved = parseSavedView('{"visibility":{"F.Cu":false,"x":1,"__proto__":true,"constructor":true},"fills":{"F.Cu":true,"prototype":true},"flipped":true,"labels":"yes"}')
  expect({ ...saved.visibility }).toEqual({ 'F.Cu': false })
  expect({ ...saved.fills }).toEqual({ 'F.Cu': true })
  expect(saved.flipped).toBe(true)
  expect(saved.labels).toBe(false)
})

it('detects drawing elements and the most frequent non-neutral colour', () => {
  expect(isEmptyLayer('<svg><!-- <path/> --><defs><path/></defs></svg>')).toBe(true)
  expect(isEmptyLayer('<svg><g style="stroke:#D0D2CD"><path d="M0 0"/></g></svg>')).toBe(false)
  expect(isEmptyLayer('<svg><g style="fill:#000000"><circle r="1"/></g></svg>')).toBe(true)
  expect(layerColour('<svg fill="#ffffff" stroke="#123abc"><path fill="#123ABC" stroke="#000000"/><path fill="#ab1234"/></svg>')).toBe('#123ABC')
  expect(layerColour('<svg fill="#FFFFFF" stroke="#000000"/>')).toBeUndefined()
})
