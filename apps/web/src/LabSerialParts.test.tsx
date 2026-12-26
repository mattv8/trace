import { flushSync } from 'react-dom'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LabSerial, type SerialPages } from './LabSerial.tsx'

const terminal = vi.hoisted(() => ({ place: '', text: '' }))
/** Like the real one: writes later, ends at the newest line, and tells when it has written. */
class FakeTerminal {
  options = {}
  buffer = { active: { viewportY: 0, baseY: 0 } }
  parser = { registerOscHandler: () => true }
  private queue: (() => void)[] = []
  loadAddon() {}
  open() {}
  dispose() {}
  reset() { this.queue = []; terminal.text = ''; terminal.place = 'end' }
  scrollToTop() { terminal.place = 'top' }
  scrollToBottom() { terminal.place = 'end' }
  write(text: string, done?: () => void) {
    this.queue.push(() => { terminal.text += text; if (text) terminal.place = 'end'; done?.() })
    setTimeout(() => this.queue.shift()?.())
  }
}
vi.mock('@xterm/xterm', () => ({ Terminal: FakeTerminal }))
vi.mock('@xterm/addon-fit', () => ({ FitAddon: class { fit() {} } }))
vi.mock('@xterm/xterm/css/xterm.css', () => ({}))

type Handlers = Record<string, (event?: unknown) => void> & { children?: unknown }
/** As much of a page as React needs to put this component into it. */
class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  style: Record<string, string> = {}
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  ownerDocument: unknown
  tagName: string
  constructor(readonly nodeType: number, readonly nodeName: string, public data = '') { this.tagName = nodeName; this.ownerDocument = page }
  appendChild(child: FakeNode) { child.remove(); child.parentNode = this; this.childNodes.push(child); return child }
  insertBefore(child: FakeNode, before: FakeNode) { child.remove(); child.parentNode = this; this.childNodes.splice(this.childNodes.indexOf(before), 0, child); return child }
  removeChild(child: FakeNode) { this.childNodes = this.childNodes.filter(other => other !== child); child.parentNode = null; return child }
  remove() { this.parentNode?.removeChild(this) }
  set textContent(text: string) { this.childNodes = []; if (text) this.appendChild(new FakeNode(3, '#text', text)) }
  set nodeValue(text: string) { this.data = text }
  setAttribute() {}
  removeAttribute() {}
  addEventListener() {}
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap(child => child.all())] }
  get text(): string { return this.data + this.childNodes.map(child => child.text).join('') }
  get handlers(): Handlers { return (this as unknown as Record<string, Handlers>)[Object.keys(this).find(key => key.startsWith('__reactProps$'))!] }
}
const page: Record<string, unknown> = {
  nodeType: 9, activeElement: null, addEventListener: () => {},
  createElement: (name: string) => new FakeNode(1, name.toUpperCase()), createTextNode: (text: string) => new FakeNode(3, '#text', text),
}

const someTasks = () => new Promise(done => { setTimeout(done, 40) })
let root: Root
let place: FakeNode
let asked: number[]

beforeEach(() => {
  vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {}, setTimeout, clearTimeout })
  vi.stubGlobal('document', page)
  vi.stubGlobal('getComputedStyle', () => ({ color: 'rgb(1, 2, 3)', getPropertyValue: () => 'mono' }))
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  Object.assign(terminal, { place: '', text: '' })
  asked = []
  place = new FakeNode(1, 'DIV')
  root = createRoot(place as unknown as Element)
})
afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

async function show(part: number, { text = `text of part ${part}`, allowed = true, ...pages }: Partial<SerialPages> & { text?: string; allowed?: boolean } = {}) {
  const shown: SerialPages = { part, count: 5, wanted: null, hasProblem: false, onPart: next => asked.push(next), ...pages }
  root.render(<LabSerial text={text} live={false} caption="" allowed={allowed} resolvedTheme="light" pages={shown} />)
  await someTasks()
}
const press = (name: string) => place.all().find(node => node.nodeName === 'BUTTON' && node.text === name)!.handlers.onClick()
async function type(value: string) {
  place.all().find(node => node.nodeName === 'INPUT')!.handlers.onChange({ target: { value } })
  await someTasks()
  place.all().find(node => node.nodeName === 'FORM')!.handlers.onSubmit({ preventDefault: () => {} })
  await someTasks()
}

it('opens at the end, where the reason of an end stands', async () => {
  await show(5)
  expect(terminal).toEqual({ place: 'end', text: 'text of part 5' })
})

it('opens a later part at its top and an earlier one at its end, so that reading on skips nothing', async () => {
  await show(2)
  press('Later')
  await show(3)
  expect(terminal).toEqual({ place: 'top', text: 'text of part 3' })
  press('Earlier')
  await show(2)
  expect(terminal).toEqual({ place: 'end', text: 'text of part 2' })
  expect(asked).toEqual([3, 2])
})

it('opens a part whose number was typed at its top, also the one that is shown', async () => {
  await show(5)
  await type('2')
  await show(2)
  expect(terminal).toEqual({ place: 'top', text: 'text of part 2' })
  await show(5)
  terminal.place = 'end'
  await type('5')
  expect(terminal.place).toBe('top')
  terminal.place = 'read'
  await type('x')
  expect(terminal.place).toBe('read')
})

it('keeps the place until the other part is there, and knows after Retry where to open it', async () => {
  await show(2)
  press('Later')
  terminal.place = 'read'
  await show(2, { wanted: 3 })
  await show(2, { wanted: 3, hasProblem: true })
  expect(terminal.place).toBe('read')
  press('Retry')
  await show(3)
  expect(terminal).toEqual({ place: 'top', text: 'text of part 3' })
  expect(asked).toEqual([3, 3])
})

it('goes to the top of a later part that has the same text', async () => {
  await show(2, { text: 'same' })
  press('Later')
  await show(3, { text: 'same' })
  expect(terminal.place).toBe('top')
})

it('opens a part once, and one that came before the terminal too', async () => {
  await show(2)
  press('Later')
  await show(2, { allowed: false })
  await show(3)
  expect(terminal).toEqual({ place: 'top', text: 'text of part 3' })
  await show(3, { text: 'other text' })
  expect(terminal).toEqual({ place: 'end', text: 'other text' })
})

it('leaves a terminal alone that is gone before it has written', async () => {
  await show(2, { text: 'same' })
  press('Later')
  terminal.place = 'read'
  flushSync(() => root.render(<LabSerial text="same" live={false} caption="" allowed resolvedTheme="light" pages={{ part: 3, count: 5, wanted: null, hasProblem: false, onPart: () => {} }} />))
  flushSync(() => root.render(null))
  await someTasks()
  expect(terminal.place).toBe('read')
})
