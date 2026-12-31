import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FieldChannel } from './fieldApi'
import { readLabState, writeLabState } from './labPart'
import { defaultFieldDisplay, parseSavedView } from './layoutView'

afterEach(() => vi.unstubAllGlobals())

const values = new Map<string, string>()
beforeEach(() => {
  values.clear()
  vi.stubGlobal('localStorage', { getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => values.set(key, value) })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

const channel: FieldChannel = { number: 2, trace: 'v:J2.1', label: 'V5 at J2.1', unit: 'V', shown: false }

describe('field settings of the Lab', () => {
  it('survive a round trip beside what was stored before', () => {
    values.set('trace-lab:board', '{"part":"circuit","seenCircuit":"one"}')
    const settings = { fieldQuantity: 'return-path', fieldScale: 'log', boardMode: 'model', channels: { 'load-step': [channel], empty: [] } } as const
    writeLabState('board', { ...settings, channels: { 'load-step': [channel], empty: [] } })
    expect(readLabState('board')).toEqual({ part: 'circuit', seenCircuit: 'one', ...settings })
  })
  it('drop bad values and unknown keys', () => {
    values.set('trace-lab:board', JSON.stringify({
      fieldQuantity: 'copper-loss', fieldScale: 3, boardMode: 'board', other: 1,
      channels: { ripple: [channel, { ...channel, trace: 'v:J1.1' }, { ...channel, number: 5 }, { ...channel, shown: 'no' }, null, { ...channel, number: 1, extra: 1 }], bad: 'text' },
    }))
    expect(readLabState('board')).toEqual({ channels: { ripple: [channel, { ...channel, number: 1 }] } })
    values.set('trace-lab:board', '{"channels":[]}')
    expect(readLabState('board')).toEqual({})
  })
})

describe('field display of Layout and 3D View', () => {
  it('survives a round trip and leaves old stored views as they were', () => {
    const field = { shownInLayout: true, shownIn3D: false, kicadOpacity: 0, modelOpacity: 1, board: false, components: false }
    const saved = { visibility: {}, fills: {}, flipped: true, labels: false, field }
    expect(parseSavedView(JSON.stringify(saved)).field).toEqual(field)
    expect(parseSavedView('{"flipped":true}')).not.toHaveProperty('field')
  })
  it('replaces bad values by the defaults and drops unknown keys', () => {
    const bad = { shownInLayout: 'yes', shownIn3D: true, kicadOpacity: 35, modelOpacity: null, board: 0, other: 1 }
    expect(parseSavedView(JSON.stringify({ field: bad })).field).toEqual({ ...defaultFieldDisplay, shownIn3D: true })
    expect(parseSavedView('{"field":[]}')).not.toHaveProperty('field')
  })
})
