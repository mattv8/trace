import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { FirmwareStorage, selectionAfterToggle } from './FirmwareStorage'
import { waitFor } from './waitForTest'

let root: Root | undefined
afterEach(async () => { await act(async () => root?.unmount()); root = undefined; vi.restoreAllMocks(); vi.unstubAllGlobals() })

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
  await act(async () => root!.render(createElement(FirmwareStorage)))
  await waitFor(() => page.place.all().some(node => (node.handlers as unknown as { id?: string })?.id === 'firmware-storage-totals'))
  const totals = page.place.all().find(node => (node.handlers as unknown as { id?: string })?.id === 'firmware-storage-totals')!
  expect(totals.childNodes.map(node => node.text)).toEqual(['Used', '123 B', 'Reserved', '45 B', 'Available', '832 B', 'Limit', '1,000 B'])
  await act(async () => page.place.all().find(node => node.nodeName === 'INPUT')!.handlers.onChange())
  await waitFor(() => page.place.text.includes('Selected: 1 records'))
  await act(async () => page.press('Review deletion'))
  await waitFor(() => page.place.text.includes('Permanently delete records'))
  await act(async () => page.press('Permanently delete records'))
  await waitFor(() => page.place.text.includes('Cleared records from alpha. Freed 23 B.'))
  expect(fetchMock).toHaveBeenCalledWith('/api/account/firmware-storage/clear', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ project: 'alpha', ids: ['run-1'] }),
  }))
  expect(page.place.text).toContain('Cleared records from alpha. Freed 23 B.')
})
