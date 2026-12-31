import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, test, vi } from 'vitest'
import { FirmwareStorage, selectionAfterToggle } from './FirmwareStorage'

const state = vi.hoisted(() => ({ data: null as unknown }))

beforeEach(() => { state.data = null })
vi.mock('./shared', async importOriginal => ({
  ...await importOriginal<typeof import('./shared')>(),
  useResource: () => ({ data: state.data, error: null, loading: false, reload: () => {} }),
}))

test('selection stays within one project and cannot exceed 100 records', () => {
  const first = selectionAfterToggle({ project: '', ids: [] }, 'one', 'a')
  expect(first).toEqual({ project: 'one', ids: ['a'] })
  expect(selectionAfterToggle(first, 'two', 'b')).toEqual({ project: 'two', ids: ['b'] })
  expect(selectionAfterToggle(first, 'one', 'a')).toEqual({ project: '', ids: [] })
  const full = { project: 'one', ids: Array.from({ length: 100 }, (_, i) => String(i)) }
  expect(selectionAfterToggle(full, 'one', 'extra')).toEqual(full)
})

test('storage renders supplied totals and groups records by project', () => {
  state.data = { used_bytes: 123, reserved_bytes: 45, available_bytes: 832, limit_bytes: 1000,
    records: [{ project: 'alpha', id: 'run-1', kind: 'run', scenario: 'boot', estimated_bytes: 23 }] }
  const html = renderToStaticMarkup(createElement(FirmwareStorage))
  expect(html).toContain('123 B')
  expect(html).toContain('45 B')
  expect(html).toContain('832 B')
  expect(html).toContain('1,000 B')
  expect(html).toContain('alpha')
  expect(html).toContain('boot')
})
