import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { FirmwareStorage, selectionAfterToggle } from './FirmwareStorage'

let root: Root | undefined
afterEach(async () => { root?.unmount(); root = undefined; await new Promise(resolve => setTimeout(resolve, 40)); vi.restoreAllMocks(); vi.unstubAllGlobals() })

test('selection stays within one project and cannot exceed 100 records', () => {
  const first = selectionAfterToggle({ project: '', ids: [] }, 'one', 'a')
  expect(first).toEqual({ project: 'one', ids: ['a'] })
  expect(selectionAfterToggle(first, 'two', 'b')).toEqual({ project: 'two', ids: ['b'] })
  expect(selectionAfterToggle(first, 'one', 'a')).toEqual({ project: '', ids: [] })
  const full = { project: 'one', ids: Array.from({ length: 100 }, (_, i) => String(i)) }
  expect(selectionAfterToggle(full, 'one', 'extra')).toEqual(full)
})

test('loads totals and clears selected records through the real action', async () => {
  const data = { used_bytes: 123, reserved_bytes: 45, available_bytes: 832, limit_bytes: 1000,
    records: [{ project: 'alpha', id: 'run-1', kind: 'run', scenario: 'boot', estimated_bytes: 23 }] }
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const fetchMock = vi.fn(async (_path: string, init: RequestInit) => ({
    ok: true, json: async () => init.method === 'POST' ? { ...data, records: [], freed_bytes: 23 } : data,
  }))
  vi.stubGlobal('fetch', fetchMock)
  root = createRoot(page.place as unknown as Element)
  root.render(createElement(FirmwareStorage))
  await page.someTasks()
  const totals = page.place.all().find(node => (node.handlers as unknown as { id?: string })?.id === 'firmware-storage-totals')!
  expect(totals.childNodes.map(node => node.text)).toEqual(['Used', '123 B', 'Reserved', '45 B', 'Available', '832 B', 'Limit', '1,000 B'])
  page.place.all().find(node => node.nodeName === 'INPUT')!.handlers.onChange()
  await page.someTasks()
  page.press('Review deletion')
  await page.someTasks()
  page.press('Permanently delete records')
  await page.someTasks()
  expect(fetchMock).toHaveBeenCalledWith('/api/account/firmware-storage/clear', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ project: 'alpha', ids: ['run-1'] }),
  }))
  expect(page.place.text).toContain('Cleared records from alpha. Freed 23 B.')
})
