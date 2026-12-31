import { createElement, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSharedLimit } from './LabLimit'
import { createTestPage, someTasks } from './reactTestPage'

describe('the limit that runs and fields share', () => {
  let root: Root
  let known: [number | null, number | null]
  let hear: (ofRuns: number | null, ofFields: number | null) => void
  let draws = 0
  const Reader = () => {
    const [ofRuns, tellRuns] = useState<number | null>(null)
    const [ofFields, tellFields] = useState<number | null>(null)
    useSharedLimit({ ofRuns, ofFields, tellRuns, tellFields })
    known = [ofRuns, ofFields]
    hear = (runs, fields) => { tellRuns(runs); tellFields(fields) }
    draws++
    return null
  }
  beforeEach(async () => {
    const { globals, place } = createTestPage()
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
    root = createRoot(place as unknown as Element)
    root.render(createElement(Reader))
    await someTasks()
    draws = 0
  })
  afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

  it.each([
    ['of the runs', 1800, null, 1800],
    ['of the fields', null, 1200, 1200],
    ['of the runs when both change at once', 1800, 600, 1800],
  ])('is that %s', async (_, ofRuns, ofFields, expected) => {
    hear(ofRuns, ofFields)
    await someTasks()
    expect(known).toEqual([expected, expected])
    expect(draws).toBeLessThan(5)
  })
  it('follows whichever changes next', async () => {
    hear(1800, 600)
    await someTasks()
    hear(1800, 2400)
    await someTasks()
    expect(known).toEqual([2400, 2400])
    hear(600, 2400)
    await someTasks()
    expect(known).toEqual([600, 600])
  })
})
