import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { request } from '../accountApi'
import type { User } from '../accountApi'
import './AccountGate.css'

type AuthState = { mode: 'local' } | { mode: 'accounts'; user: User | null }
type Link = { kind: 'invite' | 'reset'; token: string } | null

function authLink(hash: string): Link {
  const match = /^#\/(invite|reset)\/([^/]+)\/?$/.exec(hash)
  if (!match) return null
  try {
    return { kind: match[1] as 'invite' | 'reset', token: decodeURIComponent(match[2]) }
  } catch {
    return null
  }
}

export function AccountGate({ children }: { children: (user: User | null, logout: () => void) => ReactNode }) {
  const [auth, setAuth] = useState<AuthState | null>(null)
  const [error, setError] = useState('')
  const [link, setLink] = useState<Link>(() => authLink(window.location.hash))
  const [busy, setBusy] = useState(false)
  const generation = useRef(0)

  const refresh = useCallback(async () => {
    const current = ++generation.current
    setAuth(null)
    setError('')
    try {
      const result = await request<AuthState>('/api/auth/me')
      if (current !== generation.current) return
      const pending = new URLSearchParams(window.location.search).get('authorize')
      if (pending && result.mode === 'accounts' && result.user) {
        const consent = new URL('/authorize', window.location.origin)
        consent.search = pending
        window.location.replace(consent)
        return
      }
      setAuth(result)
    } catch (failure) {
      if (current === generation.current) setError(failure instanceof Error ? failure.message : 'Unable to reach server')
    }
  }, [])

  useEffect(() => {
    void refresh()
    const onUnauthorized = () => { void refresh() }
    const onHashChange = () => { setLink(authLink(window.location.hash)); setError('') }
    window.addEventListener('trace:unauthorized', onUnauthorized)
    window.addEventListener('hashchange', onHashChange)
    return () => {
      generation.current++
      window.removeEventListener('trace:unauthorized', onUnauthorized)
      window.removeEventListener('hashchange', onHashChange)
    }
  }, [refresh])

  const logout = () => {
    ++generation.current
    setAuth({ mode: 'accounts', user: null })
    void request('/api/auth/logout', 'POST', {}).catch(() => {}).finally(() => { void refresh() })
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const password = String(data.get('password') ?? '')
    const displayName = String(data.get('display_name') ?? '').trim()
    if (link && (password.length < 12 || password.length > 256)) {
      setError('Password must be between 12 and 256 characters.')
      return
    }
    if (link?.kind === 'invite' && (displayName.length < 1 || displayName.length > 80)) {
      setError('Display name must be between 1 and 80 characters.')
      return
    }
    setBusy(true)
    setError('')
    try {
      if (link?.kind === 'invite') {
        await request('/api/auth/accept', 'POST', { token: link.token, display_name: displayName, password })
      } else if (link?.kind === 'reset') {
        await request('/api/auth/reset', 'POST', { token: link.token, password })
      } else {
        await request('/api/auth/login', 'POST', { email: String(data.get('email') ?? ''), password })
      }
      if (link) {
        history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
        setLink(null)
      }
      await refresh()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Unable to sign in')
    } finally {
      setBusy(false)
    }
  }

  if (!auth) return <main id="account-gate" className="account-gate">
    <section id="account-loading" className="account-card">
      {error ? <><div className="banner" data-tone="error" role="alert">{error}</div><button className="btn" data-variant="secondary" onClick={() => void refresh()}>Retry</button></> : <p role="status">Checking account…</p>}
    </section>
  </main>
  if (auth.mode === 'local') return <>{children(null, logout)}</>
  if (auth.user && !link) return <>{children(auth.user, logout)}</>

  const title = link?.kind === 'invite' ? 'Accept invitation' : link?.kind === 'reset' ? 'Reset password' : 'Sign in'
  return <main id="account-gate" className="account-gate">
    <section id="account-sign-in" className="account-card" aria-labelledby="account-title">
      <p className="account-brand">Trace</p>
      <h2 id="account-title" className="page-title">{title}</h2>
      <p className="page-subtitle">{link ? 'Set your account details to continue.' : 'Sign in to your account. Accounts are invitation only.'}</p>
      {error && <div className="banner" data-tone="error" role="alert">{error}</div>}
      <form id="account-form" className="sign-in-form" onSubmit={submit}>
        {!link && <label className="field-label">Email<input className="field-control" name="email" type="email" autoComplete="username" required /></label>}
        {link?.kind === 'invite' && <label className="field-label">Display name<input className="field-control" name="display_name" autoComplete="name" minLength={1} maxLength={80} required /></label>}
        <label className="field-label">{link ? 'New password' : 'Password'}<input className="field-control" name="password" type="password" autoComplete={link ? 'new-password' : 'current-password'} minLength={link ? 12 : undefined} maxLength={256} required /></label>
        {link && <p className="account-hint">Use 12–256 characters.</p>}
        <button className="btn" data-variant="primary" type="submit" disabled={busy}>{busy ? 'Please wait…' : title}</button>
      </form>
      {!link && <p className="account-hint">Forgot your password? Ask an administrator for a reset link.</p>}
      {link && <a className="btn" data-variant="link" href="#">Back to sign in</a>}
    </section>
  </main>
}
