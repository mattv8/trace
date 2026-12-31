import { createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { useFocusHeir } from './useFocusHeir'

afterEach(() => { vi.unstubAllGlobals() })

import { someTasks as waitForTasks } from './reactTestPage'

const someTasks = () => waitForTasks(30)

it.each([['had the focus', true], ['did not have it', false]])('hands the focus on only if the element that goes %s', async (_, isFocused) => {
  const [handle, line] = [{}, { focus: vi.fn() }]
  const page = { nodeType: 9, addEventListener: () => {}, activeElement: isFocused ? handle : null, querySelector: (selector: string) => selector === '#line' ? line : null }
  const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }
  vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {} })
  vi.stubGlobal('document', page)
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
