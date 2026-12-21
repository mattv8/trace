import { afterEach, expect, test, vi } from 'vitest'
import { initTheme, readThemePreference, resolveTheme, setThemePreference, THEME_STORAGE_KEY } from './theme'

afterEach(() => vi.unstubAllGlobals())

test.each([
  ['system', false, 'dark'], ['system', true, 'light'],
  ['dark', false, 'dark'], ['dark', true, 'dark'],
  ['light', false, 'light'], ['light', true, 'light'],
] as const)('resolves %s with system light %s to %s', (preference, light, expected) => {
  expect(resolveTheme(preference, light)).toBe(expected)
})

test('reads invalid or inaccessible storage as system', () => {
  vi.stubGlobal('localStorage', { getItem: () => 'invalid' })
  expect(readThemePreference()).toBe('system')
  vi.stubGlobal('localStorage', { getItem: () => { throw new Error('denied') } })
  expect(readThemePreference()).toBe('system')
})

test('stores a forced preference and removes the attribute for system', () => {
  const values = new Map<string, string>()
  const dataset: { theme?: string } = {}
  vi.stubGlobal('localStorage', { setItem: (key: string, value: string) => values.set(key, value) })
  vi.stubGlobal('document', { documentElement: { dataset } })
  setThemePreference('light')
  expect(values.get(THEME_STORAGE_KEY)).toBe('light')
  expect(dataset.theme).toBe('light')
  setThemePreference('system')
  expect(values.get(THEME_STORAGE_KEY)).toBe('system')
  expect(dataset.theme).toBeUndefined()
})

test('initializes the stored preference', () => {
  const dataset: { theme?: string } = {}
  vi.stubGlobal('localStorage', { getItem: () => 'dark' })
  vi.stubGlobal('document', { documentElement: { dataset } })
  initTheme()
  expect(dataset.theme).toBe('dark')
})

test.each(['system', 'invalid'])('initializing %s removes a forced theme', value => {
  const dataset: { theme?: string } = { theme: 'dark' }
  vi.stubGlobal('localStorage', { getItem: () => value })
  vi.stubGlobal('document', { documentElement: { dataset } })
  initTheme()
  expect(dataset.theme).toBeUndefined()
})

test('applies a preference even when storage writes fail', () => {
  const dataset: { theme?: string } = {}
  vi.stubGlobal('localStorage', { setItem: () => { throw new Error('denied') } })
  vi.stubGlobal('document', { documentElement: { dataset } })
  expect(() => setThemePreference('light')).not.toThrow()
  expect(dataset.theme).toBe('light')
})
