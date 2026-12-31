import { afterEach, expect, test, vi } from 'vitest'
import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { createTestPage } from './reactTestPage'
import { initTheme, readThemePreference, resolveTheme, setThemePreference, THEME_STORAGE_KEY, useTheme } from './theme'

let root: Root | undefined
afterEach(async () => {
  root?.unmount()
  root = undefined
  await new Promise(resolve => setTimeout(resolve, 40))
  vi.stubGlobal('localStorage', { getItem: () => null })
  vi.stubGlobal('document', { documentElement: { dataset: {} } })
  initTheme()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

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

test('mounted theme subscriber updates and persists a toggle', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const dataset: { theme?: string } = {}
  Object.assign(page.globals.document, { documentElement: { dataset } })
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
  })
  initTheme()
  function Toggle() {
    const { preference, resolved } = useTheme()
    return createElement('button', { onClick: () => setThemePreference('light') }, `${preference}:${resolved}`)
  }
  root = createRoot(page.place as unknown as Element)
  root.render(createElement(Toggle))
  await page.someTasks()
  expect(page.place.text).toBe('system:dark')
  page.press('system:dark')
  await page.someTasks()
  expect(page.place.text).toBe('light:light')
  expect(values.get(THEME_STORAGE_KEY)).toBe('light')
  expect(dataset.theme).toBe('light')
})
