import { expect, it } from 'vitest'
import { hasNet, missingNetNote } from './useNetChoice'

it('knows the nets of the design shown, and says which one is not in it', () => {
  const parts = [{ pins: { 1: 'V5' } }, { pins: { 1: 'GND' } }]
  expect(hasNet(parts, 'GND')).toBe(true)
  expect(hasNet(parts, 'VBUS_OLD')).toBe(false)
  expect(missingNetNote('VBUS_OLD')).toBe('VBUS_OLD is not in the design shown.')
})
