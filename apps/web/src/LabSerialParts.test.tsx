import type { Terminal } from '@xterm/xterm'
import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LabSerial, type SerialPages } from './LabSerial.tsx'
import { createTestPage, installTestPage } from './reactTestPage'

const shown = vi.hoisted(() => ({ terminal: null as Terminal | null }))
vi.mock('@xterm/xterm', async importOriginal => {
  const real = await importOriginal<{ Terminal: typeof Terminal; default?: { Terminal: typeof Terminal } }>()
  return { Terminal: class extends (real.Terminal ?? real.default!.Terminal) {
    override open() { shown.terminal = this }
  } }
})
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class {
  activate() {}
  dispose() {}
  fit() { shown.terminal!.resize(80, 24) }
} }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

const { globals, place, someTasks, press, type } = createTestPage()
let root: Root
let asked: number[]
const textOf = (part: number) => Array.from({ length: 50 }, (_, index) => `part ${part} line ${index}`).join('\n')
const lineAt = (row: number) => shown.terminal!.buffer.active.getLine(row)?.translateToString(true)

beforeEach(() => {
  installTestPage({ globals })
  shown.terminal = null
  asked = []
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); place.childNodes = []; await someTasks(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

async function written() {
  await vi.waitFor(() => expect(shown.terminal).not.toBeNull())
  await new Promise<void>(resolve => shown.terminal!.write('', resolve))
}
async function show(part: number, { text = textOf(part), allowed = true, ...pages }: Partial<SerialPages> & { text?: string; allowed?: boolean } = {}) {
  const shownPages: SerialPages = { part, count: 5, wanted: null, hasProblem: false, onPart: next => asked.push(next), ...pages }
  root.render(<LabSerial text={text} live={false} caption="" allowed={allowed} resolvedTheme="light" pages={shownPages} />)
  await someTasks()
  if (allowed) await written()
}
const viewport = () => shown.terminal!.buffer.active.viewportY
const bottom = () => shown.terminal!.buffer.active.baseY

it('opens at the end, where the reason of an end stands', async () => {
  await show(5)
  expect(viewport()).toBe(bottom())
  expect(lineAt(49)).toBe('part 5 line 49')
})

it('opens later parts at the top and earlier parts at the end', async () => {
  await show(2)
  press('Later')
  await show(3)
  expect([viewport(), lineAt(0)]).toEqual([0, 'part 3 line 0'])
  press('Earlier')
  await show(2)
  expect([viewport(), lineAt(49)]).toEqual([bottom(), 'part 2 line 49'])
  expect(asked).toEqual([3, 2])
})

it('opens a typed part at the top, including the current part, but ignores invalid input', async () => {
  await show(5)
  await type('2')
  await show(2)
  expect(viewport()).toBe(0)
  await show(5)
  shown.terminal!.scrollToBottom()
  await type('5')
  await written()
  expect(viewport()).toBe(0)
  shown.terminal!.scrollLines(10)
  await type('x')
  expect(viewport()).toBe(10)
})

it('keeps the place while loading and opens at the top after retry', async () => {
  await show(2)
  press('Later')
  shown.terminal!.scrollLines(-10)
  const position = viewport()
  await show(2, { wanted: 3 })
  await show(2, { wanted: 3, hasProblem: true })
  expect(viewport()).toBe(position)
  press('Retry')
  await show(3)
  expect(viewport()).toBe(0)
  expect(asked).toEqual([3, 3])
})

it('goes to the top of a later part that has the same text', async () => {
  const text = textOf(1)
  await show(2, { text })
  press('Later')
  await show(3, { text })
  expect(viewport()).toBe(0)
})

it('opens a part that arrived before the terminal and resets for new text', async () => {
  await show(2)
  press('Later')
  await show(2, { allowed: false })
  await show(3)
  expect(viewport()).toBe(0)
  await show(3, { text: textOf(4) })
  expect([viewport(), lineAt(49)]).toEqual([bottom(), 'part 4 line 49'])
})

it('does not scroll a terminal that is gone before it has written', async () => {
  await show(2)
  press('Later')
  const scroll = vi.spyOn(shown.terminal!, 'scrollToTop')
  flushSync(() => root.render(<LabSerial text={textOf(2)} live={false} caption="" allowed resolvedTheme="light" pages={{ part: 3, count: 5, wanted: null, hasProblem: false, onPart: () => {} }} />))
  flushSync(() => root.render(null))
  await someTasks()
  expect(scroll).not.toHaveBeenCalled()
})
