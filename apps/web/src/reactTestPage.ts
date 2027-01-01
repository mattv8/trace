import { vi } from 'vitest'
import { isValidElement, type ReactElement, type ReactNode } from 'react'

export function findElement<P extends object>(
  node: ReactNode,
  predicate: (element: ReactElement<P>) => boolean,
  options: { expand?: boolean; skip?: string[]; matchComponents?: boolean } = {},
): ReactElement<P> | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findElement(child, predicate, options)
      if (found) return found
    }
    return undefined
  }
  if (!isValidElement<P>(node)) return undefined
  const component: unknown = node.type
  const isComponent = typeof component === 'function' || (typeof component === 'object' && component !== null && 'type' in component && typeof component.type === 'function')
  if ((!isComponent || options.matchComponents !== false) && predicate(node)) return node
  if (options.expand && typeof component === 'object' && component && 'type' in component && typeof component.type === 'function') {
    return findElement((component.type as (props: P) => ReactNode)(node.props), predicate, options)
  }
  if (options.expand && typeof component === 'function') {
    if (options.skip?.includes(component.name)) return undefined
    return findElement((component as (props: P) => ReactNode)(node.props), predicate, options)
  }
  return findElement((node.props as { children?: ReactNode }).children, predicate, options)
}

type Handlers = Record<string, (event?: unknown) => void> & { children?: unknown }
/** As much of a page as React needs to put this component into it. */
export class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  style: Record<string, string> = {}
  private attributes = new Map<string, string>()
  namespaceURI = 'http://www.w3.org/1999/xhtml'
  ownerDocument: unknown
  tagName: string
  constructor(readonly nodeType: number, readonly nodeName: string, public data = '') { this.tagName = nodeName; this.ownerDocument = fakePage }
  appendChild(child: FakeNode) { child.remove(); child.parentNode = this; this.childNodes.push(child); return child }
  insertBefore(child: FakeNode, before: FakeNode) { child.remove(); child.parentNode = this; this.childNodes.splice(this.childNodes.indexOf(before), 0, child); return child }
  removeChild(child: FakeNode) { this.childNodes = this.childNodes.filter(other => other !== child); child.parentNode = null; return child }
  remove() { this.parentNode?.removeChild(this) }
  set textContent(text: string) { this.childNodes = []; if (text) this.appendChild(new FakeNode(3, '#text', text)) }
  set nodeValue(text: string) { this.data = text }
  setAttribute(name: string, value: string) { this.attributes.set(name, String(value)) }
  getAttribute(name: string) { return this.attributes.get(name) ?? null }
  removeAttribute(name: string) { this.attributes.delete(name) }
  hasAttribute(name: string) { return this.attributes.has(name) }
  addEventListener() {}
  removeEventListener() {}
  focus() {}
  scrollIntoView() {}
  getBoundingClientRect() { return { width: 0, height: 0 } }
  querySelector() { return null }
  all(): FakeNode[] { return [this, ...this.childNodes.flatMap(child => child.all())] }
  get text(): string { return this.data + this.childNodes.map(child => child.text).join('') }
  get handlers(): Handlers { return (this as unknown as Record<string, Handlers>)[Object.keys(this).find(key => key.startsWith('__reactProps$'))!] }
}
const pageDefaults = () => ({
  nodeType: 9, activeElement: null, addEventListener: () => {},
  createElement: (name: string) => new FakeNode(1, name.toUpperCase()), createElementNS: (_namespace: string, name: string) => new FakeNode(1, name),
  createTextNode: (text: string) => new FakeNode(3, '#text', text),
})
export const fakePage: Record<string, unknown> = pageDefaults()

export function resetFakePage() {
  for (const key of Object.keys(fakePage)) delete fakePage[key]
  Object.assign(fakePage, pageDefaults())
}

export const someTasks = (delay = 40) => new Promise<void>(done => { setTimeout(done, delay) })

export function installTestPage(): ReturnType<typeof createTestPage>
export function installTestPage<T extends Pick<ReturnType<typeof createTestPage>, 'globals'>>(page: T): T
export function installTestPage(page: Pick<ReturnType<typeof createTestPage>, 'globals'> = createTestPage()) {
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  return page
}

/** Lets a test render a component with its effects and refs, and press what it draws. */
export function createTestPage() {
  resetFakePage()
  const globals = {
    window: { document: fakePage, HTMLIFrameElement: class {}, setTimeout, clearTimeout, addEventListener: () => {}, removeEventListener: () => {}, matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }) },
    document: fakePage, requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
    getComputedStyle: () => ({ color: 'rgb(1, 2, 3)', getPropertyValue: () => 'mono' }),
    ResizeObserver: class { observe() {} disconnect() {} },
  }
  const place = new FakeNode(1, 'DIV')
  const find = (description: string, test: (node: FakeNode) => boolean) => {
    const node = place.all().find(test)
    if (!node) throw new Error(`Could not find ${description}`)
    return node
  }
  return {
    globals, place, someTasks,
    press: (name: string) => {
      const button = find(`button "${name}"`, node => node.nodeName === 'BUTTON' && node.text === name)
      if (!(button.handlers as unknown as { disabled?: boolean }).disabled && !button.hasAttribute('disabled')) button.handlers.onClick()
    },
    async type(value: string) {
      find('input', node => node.nodeName === 'INPUT').handlers.onChange({ target: { value } })
      await someTasks()
      find('form', node => node.nodeName === 'FORM').handlers.onSubmit({ preventDefault: () => {} })
      await someTasks()
    },
  }
}
