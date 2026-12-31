import type { Terminal } from '@xterm/xterm'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LabSerial, type SerialPages } from './LabSerial.tsx'
import { createTestPage, installTestPage } from './reactTestPage'

const shown = vi.hoisted(() => ({ terminal: null as Terminal | null, cols: 80 }))
/** The real terminal, but for its drawing. */
vi.mock('@xterm/xterm', async importOriginal => {
  const real = await importOriginal<{ Terminal: typeof Terminal; default?: { Terminal: typeof Terminal } }>()
  return { Terminal: class extends (real.Terminal ?? real.default!.Terminal) {
    override open() { shown.terminal = this }
  } }
})
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class {
  activate() {}
  dispose() {}
  fit() { shown.terminal!.resize(shown.cols, 24) }
} }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

const { globals, place, someTasks, press } = createTestPage()
let root: Root
let resized: () => void
beforeEach(() => {
  installTestPage({ globals })
  vi.stubGlobal('ResizeObserver', class { constructor(changed: () => void) { resized = changed } observe() {} disconnect() {} })
  Object.assign(shown, { terminal: null, cols: 80 })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

const numbered = (count: number, line = (index: number) => `A${index}`) => Array.from({ length: count }, (_, index) => `${line(index)}\n`).join('')
const lineAt = (row: number) => shown.terminal!.buffer.active.getLine(row)?.translateToString(true)

async function show(part: number, text: string) {
  const pages: SerialPages = { part, count: 3, wanted: null, hasProblem: false, onPart: () => {} }
  root.render(<LabSerial text={text} live={false} caption="" allowed resolvedTheme="light" pages={pages} />)
  await vi.waitFor(() => expect(shown.terminal).not.toBeNull())
  await someTasks()
  await new Promise<void>(written => shown.terminal!.write('', written))
}

it('shows the first of 30,000 short lines at the top of a later part', async () => {
  await show(1, 'short')
  press('Later')
  await show(2, numbered(30_000))
  await vi.waitFor(() => {
    const { viewportY, length } = shown.terminal!.buffer.active
    expect([viewportY, lineAt(viewportY), lineAt(length - 2)]).toEqual([0, 'A0', 'A29999'])
  })
})

it('shows the first line of a text that moves the cursor to make its lines', async () => {
  await show(1, 'short')
  press('Later')
  await show(2, `FIRST${'\x1b[80GXx'.repeat(30_000)}`)
  const { viewportY, length } = shown.terminal!.buffer.active
  expect(length).toBe(30_001)
  expect(lineAt(viewportY)).toMatch(/^FIRST/)
})

it('keeps the first line when the terminal becomes narrower', async () => {
  await show(1, numbered(9_000, index => `A${index} ${'x'.repeat(150)}`))
  shown.cols = 40
  resized()
  await someTasks()
  expect(shown.terminal!.cols).toBe(40)
  expect(lineAt(0)).toMatch(/^A0 x/)
})

it('keeps 100,000 lines and no more', async () => {
  await show(1, '\n'.repeat(200_000))
  expect(shown.terminal!.buffer.active.length).toBe(100_024)
})
