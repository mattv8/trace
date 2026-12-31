import { act, createElement, useRef } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createTestPage } from './reactTestPage'
import { readPanelSize, writePanelSize } from './panelSizes'
import { useResizablePane, type ResizablePaneState } from './useResizablePane'

const bounds = { active: true, min: 100, max: 500, defaultValue: 200, spanPx: 1000 }
const page = createTestPage()
let root: Root
let pane: ResizablePaneState

function Harness({ storageId }: { storageId: string }) {
  const containerRef = useRef<HTMLElement | null>(null)
  pane = useResizablePane({ id: 'pane', storageId, unit: 'pixels', enabled: true, containerRef, measureBounds: () => bounds })
  return null
}

const show = async (storageId: string) => {
  await act(async () => { root.render(createElement(Harness, { storageId })) })
}

beforeEach(() => {
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const values = new Map<string, string>()
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => values.set(key, value),
    removeItem: (key: string) => values.delete(key),
  })
  root = createRoot(page.place as unknown as Element)
})
afterEach(async () => { await act(async () => { root.unmount() }); vi.unstubAllGlobals() })

it('restores a saved size, persists a resize, cancels a draft, and resets', async () => {
  writePanelSize('first', 250)
  await show('first')
  expect(pane.value).toBe(250)
  expect(pane.hasCustomSize).toBe(true)
  await act(async () => { pane.onResize(30) })
  expect(pane.value).toBe(280)
  expect(readPanelSize('first')).toBe(250)
  await act(async () => { pane.onResizeEnd() })
  expect(readPanelSize('first')).toBe(280)
  await act(async () => { pane.onResize(40) })
  expect(pane.value).toBe(320)
  await act(async () => { pane.onResizeCancel() })
  expect(pane.value).toBe(280)
  expect(readPanelSize('first')).toBe(280)
  await act(async () => { pane.onResizeReset() })
  expect(pane.value).toBe(200)
  expect(pane.hasCustomSize).toBe(false)
  expect(readPanelSize('first')).toBeUndefined()
})

it('discards a draft and loads the saved value when the storage key changes', async () => {
  writePanelSize('first', 250)
  writePanelSize('second', 350)
  await show('first')
  await act(async () => { pane.onResize(30) })
  await show('second')
  expect(pane.value).toBe(350)
  await act(async () => { pane.onResizeEnd() })
  expect(readPanelSize('first')).toBe(250)
  expect(readPanelSize('second')).toBe(350)
})
