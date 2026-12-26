import type { Terminal } from '@xterm/xterm'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LabSerial, type SerialPages } from './LabSerial.tsx'
import { createTestPage } from './reactTestPage'
import { appendSerial, EMPTY_TAIL } from './serialTail'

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
  proposeDimensions() { return { cols: shown.cols, rows: 24 } }
  fit() { shown.terminal!.resize(shown.cols, 24) }
} }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

const { globals, place, someTasks, press } = createTestPage()
let root: Root
let resized: () => void
beforeEach(() => {
  for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('ResizeObserver', class { constructor(changed: () => void) { resized = changed } observe() {} disconnect() {} })
  Object.assign(shown, { terminal: null, cols: 80 })
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

const numbered = (count: number, line = (index: number) => `A${index}`) => Array.from({ length: count }, (_, index) => `${line(index)}\n`).join('')
const lineAt = (row: number) => shown.terminal!.buffer.active.getLine(row)?.translateToString(true)
const scrollback = () => shown.terminal!.options.scrollback

async function show(part: number, text: string) {
  const pages: SerialPages = { part, count: 3, wanted: null, hasProblem: false, onPart: () => {} }
  root.render(<LabSerial text={text} live={false} caption="" allowed resolvedTheme="light" pages={pages} />)
  await vi.waitFor(() => expect(shown.terminal).not.toBeNull())
  await someTasks()
  await new Promise<void>(written => shown.terminal!.write('', written))
}

it('shows the first of 30,000 short lines at the top of a later part, and gives the lines back after it', async () => {
  await show(1, 'short')
  expect(scrollback()).toBe(20_000)
  press('Later')
  await show(2, numbered(30_000))
  const { viewportY, length } = shown.terminal!.buffer.active
  expect([viewportY, lineAt(viewportY), lineAt(length - 2)]).toEqual([0, 'A0', 'A29999'])
  await show(3, 'short again')
  expect(scrollback()).toBe(20_000)
})

it('has room for lines that wrap, also after the terminal became narrower', async () => {
  const text = numbered(9_000, index => `A${index} ${'x'.repeat(150)}`)
  await show(1, text)
  expect(lineAt(0)).toMatch(/^A0 x/)
  shown.cols = 40
  resized()
  await someTasks()
  expect(shown.terminal!.cols).toBe(40)
  expect(lineAt(0)).toMatch(/^A0 x/)
})

it('has room for tabs and wide characters', async () => {
  await show(1, numbered(5_000, index => `A${index}${'\tx'.repeat(60)}`))
  expect(lineAt(0)).toMatch(/^A0 /)
  await show(2, numbered(5_000, index => `B${index} ${'\u6f22'.repeat(200)}`))
  expect(lineAt(0)).toMatch(/^B0 /)
})

it('holds no more than 100,000 lines', async () => {
  await show(1, '\n'.repeat(200_000))
  expect(scrollback()).toBe(100_000)
})

it('has room for a text that grows', async () => {
  const encode = (text: string) => new TextEncoder().encode(text)
  let tail = appendSerial(EMPTY_TAIL, 0, encode('A0\n'))
  const grow = async () => {
    root.render(<LabSerial tail={tail} live caption="" allowed resolvedTheme="light" />)
    await vi.waitFor(() => expect(shown.terminal).not.toBeNull())
    await someTasks()
    await new Promise<void>(written => shown.terminal!.write('', written))
  }
  await grow()
  tail = appendSerial(tail, tail.next, encode(numbered(30_000)))
  await grow()
  expect(lineAt(0)).toBe('A0')
  const room = scrollback()
  tail = appendSerial(tail, tail.next, encode('x'.repeat(250_000)))
  await grow()
  expect(scrollback()).toBe(room)
})
