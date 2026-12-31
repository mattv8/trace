type Handlers = Record<string, (event?: unknown) => void> & { children?: unknown }
/** As much of a page as React needs to put this component into it. */
export class FakeNode {
  childNodes: FakeNode[] = []
  parentNode: FakeNode | null = null
  style: Record<string, string> = {}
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
  setAttribute() {}
  removeAttribute() {}
  hasAttribute() { return false }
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
export const fakePage: Record<string, unknown> = {
  nodeType: 9, activeElement: null, addEventListener: () => {},
  createElement: (name: string) => new FakeNode(1, name.toUpperCase()), createElementNS: (_namespace: string, name: string) => new FakeNode(1, name),
  createTextNode: (text: string) => new FakeNode(3, '#text', text),
}

const someTasks = () => new Promise(done => { setTimeout(done, 40) })

/** Lets a test render a component with its effects and refs, and press what it draws. */
export function createTestPage() {
  const globals = {
    window: { document: fakePage, HTMLIFrameElement: class {}, setTimeout, clearTimeout, addEventListener: () => {}, removeEventListener: () => {}, matchMedia: () => ({ matches: false, addEventListener: () => {}, removeEventListener: () => {} }) },
    document: fakePage, requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
    getComputedStyle: () => ({ color: 'rgb(1, 2, 3)', getPropertyValue: () => 'mono' }),
    ResizeObserver: class { observe() {} disconnect() {} },
  }
  const place = new FakeNode(1, 'DIV')
  const find = (test: (node: FakeNode) => boolean) => place.all().find(test)!
  return {
    globals, place, someTasks,
    press: (name: string) => find(node => node.nodeName === 'BUTTON' && node.text === name).handlers.onClick(),
    async type(value: string) {
      find(node => node.nodeName === 'INPUT').handlers.onChange({ target: { value } })
      await someTasks()
      find(node => node.nodeName === 'FORM').handlers.onSubmit({ preventDefault: () => {} })
      await someTasks()
    },
  }
}
