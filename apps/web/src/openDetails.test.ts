import { expect, it } from 'vitest'
import { openAncestorDetails } from './openDetails'

it('opens all nested ancestor details and accepts missing targets', () => {
  const outer = { open: false, parentElement: null }
  const inner = { open: false, parentElement: { closest: () => outer } }
  const target = { closest: () => inner } as unknown as Element
  openAncestorDetails(target)
  expect(inner.open).toBe(true)
  expect(outer.open).toBe(true)
  expect(() => openAncestorDetails(null)).not.toThrow()
  expect(() => openAncestorDetails({ closest: () => null } as unknown as Element)).not.toThrow()
})
