import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSession } from './useSession'

function createSession(state: string) {
  const listeners = new Set<() => void>()
  return {
    listeners,
    get: () => state,
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } },
    set: (next: string) => { state = next; listeners.forEach(listener => listener()) },
  }
}

/** Nothing is put into the page, so React needs no more of it than this. */
const page = { nodeType: 9, addEventListener: () => {}, activeElement: null }
const place = { nodeType: 1, addEventListener: () => {}, ownerDocument: page, tagName: 'DIV', namespaceURI: 'http://www.w3.org/1999/xhtml' }

const allMicrotasks = async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }
import { someTasks as waitForTasks } from './reactTestPage'

const someTasks = () => waitForTasks(30)

describe('useSession', () => {
  let root: Root
  const drawn: string[] = []
  const Reader = ({ session }: { session: ReturnType<typeof createSession> }) => { drawn.push(useSession(session)); return null }
  const show = async (session: ReturnType<typeof createSession>) => { root.render(createElement(Reader, { session })); await someTasks() }

  beforeEach(() => {
    vi.stubGlobal('window', { document: page, HTMLIFrameElement: class {} })
    vi.stubGlobal('document', page)
    drawn.length = 0
    root = createRoot(place as unknown as Element)
  })
  afterEach(async () => { root.unmount(); await someTasks(); vi.unstubAllGlobals() })

  it('draws news in a later task, not in the microtasks of the answer', async () => {
    const session = createSession('old')
    await show(session)
    drawn.length = 0
    session.set('new')
    await allMicrotasks()
    expect(drawn).toEqual([])
    await someTasks()
    expect(new Set(drawn)).toEqual(new Set(['new']))
  })

  it('draws nothing when the state is the same', async () => {
    const session = createSession('old')
    await show(session)
    drawn.length = 0
    session.set('old')
    await someTasks()
    expect(drawn).toEqual([])
  })

  it('never draws the state of the session before', async () => {
    const [first, second] = [createSession('first'), createSession('second')]
    await show(first)
    drawn.length = 0
    await show(second)
    expect(new Set(drawn)).toEqual(new Set(['second']))
    expect([first.listeners.size, second.listeners.size]).toEqual([0, 1])
  })
})
