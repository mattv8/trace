import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { takePartRequest } from './Lab.tsx'
import { defaultPart, readLabState, writeLabState } from './labPart'

afterEach(() => vi.unstubAllGlobals())

const values = new Map<string, string>()

beforeEach(() => {
  values.clear()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('defaultPart', () => {
  it.each([
    ['firmware', false, 'firmware'],
    ['circuit', true, 'circuit'],
    [undefined, true, 'firmware'],
    [undefined, false, 'circuit'],
  ] as const)('chooses %s with microcontroller %s', (stored, hasMicrocontroller, expected) => {
    expect(defaultPart(stored, hasMicrocontroller)).toBe(expected)
  })
})

describe('takePartRequest', () => {
  it('opens the part that was asked for, once for each request', () => {
    const answered = new WeakSet<object>()
    const circuitRequest = {}
    const firmwareRequest = {}
    expect(takePartRequest({ circuit: [null, undefined, circuitRequest], firmware: null }, answered)).toBe('circuit')
    expect(takePartRequest({ circuit: [circuitRequest], firmware: firmwareRequest }, answered)).toBe('firmware')
    expect(takePartRequest({ circuit: [circuitRequest], firmware: firmwareRequest }, answered)).toBeNull()
    expect(takePartRequest({ circuit: [{}], firmware: firmwareRequest }, answered)).toBe('circuit')
    expect(takePartRequest({ circuit: [circuitRequest], firmware: {} }, answered)).toBe('firmware')
  })

  it('opens Firmware when both arrive together and does not return to Circuit later', () => {
    const answered = new WeakSet<object>()
    const requests = { circuit: [{}, {}], firmware: {} }
    expect(takePartRequest(requests, answered)).toBe('firmware')
    expect(takePartRequest(requests, answered)).toBeNull()
  })

  it('does nothing without a request', () => {
    expect(takePartRequest({ circuit: [null], firmware: undefined }, new WeakSet())).toBeNull()
  })
})

describe('Lab state', () => {
  it('reads missing or broken state as empty', () => {
    expect(readLabState('project')).toEqual({})
    values.set('trace-lab:project', '{')
    expect(readLabState('project')).toEqual({})
  })

  it('drops invalid fields while retaining valid values', () => {
    values.set('trace-lab:project', JSON.stringify({ part: 'other', seenFirmware: 'one', seenCircuit: 4 }))
    expect(readLabState('project')).toEqual({ seenFirmware: 'one' })
    values.set('trace-lab:project', JSON.stringify({ part: 'circuit', seenFirmware: 'one', seenCircuit: 'two' }))
    expect(readLabState('project')).toEqual({ part: 'circuit', seenFirmware: 'one', seenCircuit: 'two' })
  })

  it('keeps the ids of dismissed runs and seen results', () => {
    values.set('trace-lab:project', JSON.stringify({ dismissedRuns: ['a', 4, 'b'], seenResults: [1, 'r'] }))
    expect(readLabState('project')).toEqual({ dismissedRuns: ['a', 'b'], seenResults: ['r'] })
    values.set('trace-lab:project', JSON.stringify({ dismissedRuns: 'a' }))
    expect(readLabState('project')).toEqual({})
  })

  it('merges changes into stored state', () => {
    values.set('trace-lab:project', JSON.stringify({ part: 'firmware', seenFirmware: 'one', seenCircuit: 'two' }))
    writeLabState('project', { part: 'circuit' })
    expect(readLabState('project')).toEqual({ part: 'circuit', seenFirmware: 'one', seenCircuit: 'two' })
  })

  it('tolerates inaccessible storage', () => {
    vi.stubGlobal('localStorage', { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('denied') } })
    expect(readLabState('project')).toEqual({})
    expect(() => writeLabState('project', { part: 'firmware' })).not.toThrow()
  })
})
