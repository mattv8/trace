import { createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useSession } from './useSession'
import { createTestPage, someTasks } from './reactTestPage'

function createSession(state: string) {
  const listeners = new Set<() => void>()
  return {
    listeners,
    get: () => state,
    subscribe: (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener) } },
    set: (next: string) => { state = next; listeners.forEach(listener => listener()) },
  }
}

const allMicrotasks = async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }

describe('useSession', () => {
  let root: Root
  const drawn: string[] = []
  const Reader = ({ session }: { session: ReturnType<typeof createSession> }) => { drawn.push(useSession(session)); return null }
  const show = async (session: ReturnType<typeof createSession>) => { root.render(createElement(Reader, { session })); await someTasks() }

  beforeEach(() => {
    const { globals, place } = createTestPage()
    for (const [name, value] of Object.entries(globals)) vi.stubGlobal(name, value)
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
