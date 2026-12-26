import { expect, it } from 'vitest'
import { shownPart } from './useSerialPart'

const loaded = { runId: 'r', count: 3, part: 2, text: 'second' }

it('names the part whose text it shows, whatever is wanted', () => {
  expect(shownPart({ loaded, wanted: 2, runId: 'r', count: 3 })).toEqual({ part: 2, text: 'second', wanted: null })
  expect(shownPart({ loaded, wanted: 1, runId: 'r', count: 3 })).toEqual({ part: 2, text: 'second', wanted: 1 })
})

it('shows no text of another run, or of one that was shorter then', () => {
  expect(shownPart({ loaded, wanted: 4, runId: 'r', count: 4 })).toEqual({ part: 4, text: '', wanted: 4 })
  expect(shownPart({ loaded, wanted: 3, runId: 'other', count: 3 })).toEqual({ part: 3, text: '', wanted: 3 })
  expect(shownPart({ loaded: null, wanted: 3, runId: 'r', count: 3 })).toEqual({ part: 3, text: '', wanted: 3 })
})
