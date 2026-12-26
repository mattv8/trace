import { useLayoutEffect, useState } from 'react'

interface Session<State> {
  get: () => State
  subscribe: (listener: () => void) => () => void
}

/**
 * The state of a session. Unlike useSyncExternalStore, news is drawn in a task of its own: WebKit can deliver an answer
 * inside the loop of a ResizeObserver, and drawing there changes sizes that the loop has already reported.
 */
export function useSession<State>(session: Session<State>): State {
  const [drawn, setDrawn] = useState(() => ({ session, state: session.get() }))
  useLayoutEffect(() => {
    const take = () => {
      const state = session.get()
      setDrawn(before => before.session === session && before.state === state ? before : { session, state })
    }
    take()
    return session.subscribe(take)
  }, [session])
  return drawn.session === session ? drawn.state : session.get()
}
