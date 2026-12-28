import { createElement, useState } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSharedLimit } from './LabLimit'

/** Nothing is put into the page, so React needs no more of it than this. */
const page = { nodeType: 9, addEventListener: () => {}, activeElement: null }
const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
const someTasks = () => new Promise(done => { setTimeout(done, 40) })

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
    vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {} })
    vi.stubGlobal('document', page)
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
