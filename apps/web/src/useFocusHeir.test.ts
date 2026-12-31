import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { useFocusHeir } from './useFocusHeir'
import { createTestPage, someTasks } from './reactTestPage'

afterEach(() => { vi.unstubAllGlobals() })

it.each([['had the focus', true], ['did not have it', false]])('hands the focus on only if the element that goes %s', async (_, isFocused) => {
  const [handle, line] = [{}, { focus: vi.fn() }]
  const { globals, place } = createTestPage()
  Object.assign(globals.document, { activeElement: isFocused ? handle : null, querySelector: (selector: string) => selector === '#line' ? line : null })
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  const Handle = () => { useFocusHeir({ current: handle as HTMLElement }, '#line'); return null }
  const root = createRoot(place as unknown as Element)
  root.render(createElement(Handle))
  await someTasks()
  expect(line.focus).not.toHaveBeenCalled()
  root.render(null)
  await someTasks()
  expect(line.focus).toHaveBeenCalledTimes(isFocused ? 1 : 0)
  root.unmount()
  await someTasks()
})
