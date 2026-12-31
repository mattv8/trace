import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { RequestError, request, startGithub } from '../accountApi'
import type { User } from '../accountApi'
import { GitHubMark } from '../GitHubMark'
import { formatCountdown, isStatusTimingUncertain, remainingSeconds } from './resetClock'
import type { ResetClock } from './resetClock'
import { LogoMark } from '../LogoMark.tsx'
import './AccountGate.css'

type AuthState = { mode: 'local' } | { mode: 'accounts'; user: User | null; password_recovery?: boolean; github_enabled?: boolean }
type Link = { kind: 'invite' | 'reset'; token: string } | null
type View = 'sign-in' | 'forgot' | 'sent'
type Page = View | 'invite' | 'reset'
type GithubCallback = 'waiting' | 'rejected' | 'conflict' | 'error'

export function githubCallbackState(search: string): GithubCallback | null {
  const value = new URLSearchParams(search).get('github')
  return value === 'waiting' || value === 'rejected' || value === 'conflict' || value === 'error' ? value : null
}

export function githubAccountReturn(search: string): boolean {
  const value = new URLSearchParams(search).get('github')
  return value === 'linked' || value === 'verified' || value === 'conflict' || value === 'error'
}

const githubMessages: Record<GithubCallback, string> = {
  waiting: 'Your access request is waiting for an administrator to review it.',
  rejected: 'Your access request was rejected. Contact an administrator for help.',
  conflict: 'This GitHub account cannot be used here. Sign in with your existing account and link it from Account.',
  error: 'GitHub sign-in could not be completed. Please try again.',
}

const pageCopy: Record<Page, { title: string; subtitle: string | null }> = {
  'sign-in': { title: 'Sign in', subtitle: 'Sign in to your account. Accounts are invitation only.' },
  forgot: { title: 'Forgot password', subtitle: "Enter your account email and we'll send a reset link." },
  sent: { title: 'Check your email', subtitle: null },
  invite: { title: 'Accept invitation', subtitle: 'Set your account details to continue.' },
  reset: { title: 'Reset password', subtitle: 'Choose a new password before the link expires.' },
}

export function signInSubtitle(githubEnabled: boolean): string {
  return githubEnabled ? 'Sign in to your account. New accounts need administrator approval.' : pageCopy['sign-in'].subtitle!
}

type ResetState = { token: string; status: 'checking' | 'error' | 'active' | 'expired' | 'invalid'; clock?: ResetClock }
type ResetResponse = { status: 'active' | 'expired' | 'invalid'; server_time: number; expires_at: number | null }

function deadlineTime(expiresAt: number): string {
  const deadline = new Date(expiresAt * 1000)
  const today = new Date()
  const date = deadline.toDateString() === today.toDateString() ? {} : { year: 'numeric', month: 'short', day: 'numeric' } as const
  return new Intl.DateTimeFormat(undefined, { ...date, hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }).format(deadline)
}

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
  const [githubOpening, setGithubOpening] = useState(false)
  const [view, setView] = useState<View>('sign-in')
  const [email, setEmail] = useState('')
  const [emailOpen, setEmailOpen] = useState(false)
  const [githubState, setGithubState] = useState(() => githubCallbackState(window.location.search))
  const titleRef = useRef<HTMLHeadingElement>(null)
  const formRef = useRef<HTMLFormElement>(null)
  const emailRef = useRef<HTMLInputElement>(null)
  const page = link?.kind ?? view
  const previousPage = useRef<string>(page)
  const generation = useRef(0)
  const recoveryRequest = useRef<symbol | null>(null)
  const [reset, setReset] = useState<ResetState | null>(null)
  const [resetRetry, setResetRetry] = useState(0)
  const [remaining, setRemaining] = useState(0)
  const [announcement, setAnnouncement] = useState('')
  const resetGeneration = useRef(0)
  const resetSubmit = useRef<symbol | null>(null)
  const resetToken = link?.kind === 'reset' ? link.token : null
  const resetStatus = reset?.token === resetToken ? reset.status : 'checking'
  const focusPage = githubState && !link ? `github:${githubState}` : page === 'reset' ? `${page}:${resetStatus}` : page

  useEffect(() => {
    if (previousPage.current !== focusPage && titleRef.current) {
      titleRef.current.focus()
      previousPage.current = focusPage
    }
  }, [focusPage, auth])

  useEffect(() => {
    if (!resetToken || !auth || auth.mode !== 'accounts') return
    const current = ++resetGeneration.current
    const hash = window.location.hash
    setReset({ token: resetToken, status: 'checking' })
    setAnnouncement('')
    const check = async () => {
      try {
        for (let attempt = 0; attempt < 2; attempt++) {
          const startedAt = performance.now()
          const result = await request<ResetResponse>('/api/auth/reset-status', 'POST', { token: resetToken })
          if (current !== resetGeneration.current || window.location.hash !== hash) return
          const clock = result.expires_at === null ? undefined : { serverTime: result.server_time, expiresAt: result.expires_at, startedAt }
          if (result.status === 'active' && clock && isStatusTimingUncertain(clock, performance.now())) {
            if (attempt === 0) continue
            setReset({ token: resetToken, status: 'error' })
            return
          }
          setReset({ token: resetToken, status: result.status, clock })
          if (result.status === 'active' && clock) {
            const seconds = remainingSeconds(clock, performance.now())
            setRemaining(seconds)
            setAnnouncement(`Reset link expires at ${deadlineTime(clock.expiresAt)}, in ${Math.ceil(seconds / 60)} minutes.`)
          }
          return
        }
      } catch {
        if (current === resetGeneration.current && window.location.hash === hash) setReset({ token: resetToken, status: 'error' })
      }
    }
    void check()
    return () => { resetGeneration.current++ }
  }, [link, resetToken, resetRetry, auth])

  useEffect(() => {
    if (!reset || reset.status !== 'active' || !reset.clock || reset.token !== resetToken) return
    const clock = reset.clock
    let previous = remainingSeconds(clock, performance.now())
    const update = () => {
      const next = remainingSeconds(clock, performance.now())
      setRemaining(next)
      if (next === 0) {
        setAnnouncement('')
        if (resetSubmit.current) formRef.current?.reset()
        else setReset({ ...reset, status: 'expired' })
      } else if (previous > 60 && next <= 60) {
        setAnnouncement('1 minute left to reset your password.')
      } else if (previous > 300 && next <= 300) {
        setAnnouncement('5 minutes left to reset your password.')
      }
      previous = next
    }
    const onVisible = () => { if (document.visibilityState === 'visible') update() }
    update()
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') update() }, 1000)
    document.addEventListener('visibilitychange', onVisible)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', onVisible) }
  }, [reset, resetToken])

  const refresh = useCallback(async () => {
    const current = ++generation.current
    setAuth(null)
    setError('')
    try {
      const result = await request<AuthState>('/api/auth/me')
      if (current !== generation.current) return
      if (result.mode === 'accounts' && result.user) setEmail('')
      const pending = new URLSearchParams(window.location.search).get('authorize')
      if (pending && result.mode === 'accounts' && result.user && !githubAccountReturn(window.location.search)) {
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
    const onHashChange = () => {
      resetGeneration.current++
      resetSubmit.current = null
      setReset(null)
      setBusy(false)
      setGithubOpening(false)
      if (recoveryRequest.current) {
        recoveryRequest.current = null
        setBusy(false)
      }
      setLink(authLink(window.location.hash))
      setView('sign-in')
      setError('')
    }
    window.addEventListener('trace:unauthorized', onUnauthorized)
    window.addEventListener('hashchange', onHashChange)
    return () => {
      generation.current++
      recoveryRequest.current = null
      window.removeEventListener('trace:unauthorized', onUnauthorized)
      window.removeEventListener('hashchange', onHashChange)
    }
  }, [refresh])

  const logout = () => {
    ++generation.current
    setAuth({ mode: 'accounts', user: null })
    void request('/api/auth/logout', 'POST', {}).catch(() => {}).finally(() => { void refresh() })
  }

  function switchView(next: View) {
    setError('')
    setView(next)
  }

  function backToSignIn() {
    const url = new URL(window.location.href)
    url.searchParams.delete('github')
    history.replaceState(null, '', `${url.pathname}${url.search}${url.hash}`)
    setGithubState(null)
    setEmailOpen(false)
    switchView('sign-in')
  }

  async function signInWithGithub() {
    setBusy(true)
    setGithubOpening(true)
    setError('')
    try {
      const authorize = new URLSearchParams(window.location.search).get('authorize')
      const result = await startGithub('login', authorize ? { authorize } : {})
      window.location.assign(result.url)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Unable to start GitHub sign-in')
      setGithubOpening(false)
      setBusy(false)
    }
  }

  async function submitRecovery(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const submittedEmail = email
    const hash = window.location.hash
    const current = Symbol()
    recoveryRequest.current = current
    setBusy(true)
    setError('')
    try {
      await request('/api/auth/forgot-password', 'POST', { email: submittedEmail })
      if (recoveryRequest.current !== current || window.location.hash !== hash) return
      setEmail(submittedEmail)
      switchView('sent')
    } catch (failure) {
      if (recoveryRequest.current === current && window.location.hash === hash) {
        setError(failure instanceof Error && !(failure instanceof TypeError) && failure.message ? failure.message : 'Unable to send reset link. Try again.')
      }
    } finally {
      if (recoveryRequest.current === current) {
        recoveryRequest.current = null
        setBusy(false)
      }
    }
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
    const submittedLink = link
    const hash = window.location.hash
    const submittedReset = link?.kind === 'reset' ? Symbol() : null
    if (submittedReset) resetSubmit.current = submittedReset
    try {
      if (link?.kind === 'invite') {
        await request('/api/auth/accept', 'POST', { token: link.token, display_name: displayName, password })
      } else if (link?.kind === 'reset') {
        await request('/api/auth/reset', 'POST', { token: link.token, password })
      } else {
        await request('/api/auth/login', 'POST', { email: String(data.get('email') ?? ''), password })
      }
      if (submittedReset && (resetSubmit.current !== submittedReset || window.location.hash !== hash)) return
      setEmail('')
      if (link) {
        history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
        setLink(null)
        setReset(null)
      }
      await refresh()
    } catch (failure) {
      if (submittedReset && (resetSubmit.current !== submittedReset || window.location.hash !== hash)) return
      if (submittedReset && submittedLink && failure instanceof RequestError && failure.resetStatus) {
        setAnnouncement('')
        setReset(previous => ({ token: submittedLink.token, status: failure.resetStatus!, clock: previous?.clock }))
      } else {
        setError(failure instanceof Error ? failure.message : 'Unable to sign in')
        if (submittedReset) setReset(previous => previous?.clock && remainingSeconds(previous.clock, performance.now()) === 0
          ? { ...previous, status: 'expired' } : previous)
      }
    } finally {
      if (!submittedReset || resetSubmit.current === submittedReset) {
        if (submittedReset) resetSubmit.current = null
        setBusy(false)
      }
    }
  }

  if (!auth) return <main id="account-gate" className="account-gate">
    <section id="account-loading" className="account-card">
      {error ? <><div className="banner" data-tone="error" role="alert">{error}</div><button className="btn" data-variant="secondary" onClick={() => void refresh()}>Retry</button></> : <p role="status">Checking account…</p>}
    </section>
  </main>
  if (auth.mode === 'local') return <>{children(null, logout)}</>
  if (auth.user && !link && view === 'sign-in') return <>{children(auth.user, logout)}</>

  const copy = pageCopy[page]
  const showGithubState = !link && view === 'sign-in' && githubState
  const showGithubChoice = !link && view === 'sign-in' && auth.github_enabled === true && !showGithubState
  const showEmailForm = !showGithubChoice || emailOpen
  const title = showGithubState ? (githubState === 'waiting' ? 'Request awaiting approval' : githubState === 'rejected' ? 'Request rejected' : 'GitHub sign-in') : page === 'reset' && resetStatus === 'expired' ? 'Reset link expired'
    : page === 'reset' && resetStatus === 'invalid' ? "Reset link can't be used" : copy.title
  const subtitle = showGithubState || (page === 'reset' && resetStatus !== 'active') ? null
    : page === 'sign-in' ? signInSubtitle(auth.github_enabled === true) : copy.subtitle
  return <main id="account-gate" className="account-gate">
    <section id="account-sign-in" className="account-card" aria-labelledby="account-title">
      <p className="account-brand"><LogoMark size={24} />Trace</p>
      <h2 id="account-title" className="page-title" tabIndex={-1} ref={titleRef} aria-describedby={page === 'reset' && (resetStatus === 'expired' || resetStatus === 'invalid') ? `account-reset-${resetStatus}` : undefined}>{title}</h2>
      {subtitle && <p className="page-subtitle">{subtitle}</p>}
      {error && !(page === 'reset' && (resetStatus === 'expired' || resetStatus === 'invalid')) && <div className="banner" data-tone="error" role="alert">{error}</div>}
      {showGithubState && <><div id="account-github-result" className="banner" data-tone={githubState === 'waiting' ? 'info' : 'error'} role={githubState === 'waiting' ? 'status' : 'alert'}>{githubMessages[githubState]}</div><button type="button" className="btn" data-variant="secondary" onClick={backToSignIn}>Back to sign in</button></>}
      {showGithubChoice && <div id="account-github-choice" className="sign-in-form">
        <button type="button" className="btn account-github-button" data-variant="primary" aria-label="Continue with GitHub" disabled={busy} onClick={() => void signInWithGithub()}><GitHubMark /> {githubOpening ? <span role="status">Opening GitHub…</span> : 'Continue with GitHub'}</button>
        {!emailOpen && <button type="button" className="btn" data-variant="secondary" disabled={busy} onClick={() => { setEmailOpen(true); requestAnimationFrame(() => emailRef.current?.focus()) }}>Use email and password</button>}
        <p className="account-hint">Already have an account? Sign in with email and password, then link GitHub in Account.</p>
      </div>}
      {page === 'reset' && <span id="account-reset-announcer" className="sr-only" role="status">{resetStatus === 'active' ? announcement : ''}</span>}
      {page === 'reset' && resetStatus === 'checking' && <p role="status">Checking reset link…</p>}
      {page === 'reset' && resetStatus === 'active' && remaining === 0 && busy && <p role="status">Submitting new password…</p>}
      {page === 'reset' && resetStatus === 'error' && <><div className="banner" data-tone="error" role="alert">Couldn't check this reset link.</div><button className="btn" data-variant="secondary" type="button" onClick={() => setResetRetry(value => value + 1)}>Retry</button></>}
      {page === 'reset' && resetStatus === 'active' && reset?.clock && <>
        <div id="account-reset-deadline" className="banner" data-tone={remaining <= 300 ? 'warning' : 'info'}>
          <span>{remaining <= 300 ? 'Expires soon: ' : ''}Link expires at {deadlineTime(reset.clock.expiresAt)}</span>{' '}
          <span role="timer">(in <span className="mono">{formatCountdown(remaining)}</span>)</span>
        </div>
      </>}
      {page === 'reset' && resetStatus === 'expired' && <div id="account-reset-expired" className="banner" data-tone="warning">This link expired{reset?.clock ? ` at ${deadlineTime(reset.clock.expiresAt)}` : ''}. You need a new link to reset your password.</div>}
      {page === 'reset' && resetStatus === 'invalid' && <div id="account-reset-invalid" className="banner" data-tone="warning">This link has already been used or isn't valid.</div>}
      {page === 'reset' && (resetStatus === 'expired' || resetStatus === 'invalid') && (auth.password_recovery === true
        ? <button id="account-reset-request" className="btn" data-variant="primary" type="button" disabled={busy} onClick={() => {
          history.replaceState(null, '', `${window.location.pathname}${window.location.search}`)
          setLink(null)
          setReset(null)
          switchView('forgot')
        }}>Request a new link</button>
        : <p className="account-hint">Ask an administrator for a new reset link.</p>)}
      {!showGithubState && (!link && view === 'forgot' ? <form id="account-forgot-form" className="sign-in-form" onSubmit={submitRecovery}>
        <label className="field-label">Email<input className="field-control" name="email" type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} readOnly={busy} required /></label>
        <button className="btn" data-variant="primary" type="submit" disabled={busy}>{busy ? 'Please wait…' : 'Send reset link'}</button>
      </form> : !link && view === 'sent' ? <>
        <div id="account-recovery-sent" className="banner" data-tone="info" role="status">If an active account uses <strong>{email}</strong>, a reset link is on its way. It expires in 30 minutes.</div>
        <p className="account-hint">Didn't get it? Check spam, try again in a few minutes, or ask an administrator.</p>
      </> : showEmailForm && (page !== 'reset' || (resetStatus === 'active' && (remaining > 0 || busy))) && <form id="account-form" className="sign-in-form" onSubmit={submit} ref={formRef}>
        {!link && <label className="field-label">Email<input ref={emailRef} className="field-control" name="email" type="email" autoComplete="username" value={email} onChange={(event) => setEmail(event.target.value)} required /></label>}
        {link?.kind === 'invite' && <label className="field-label">Display name<input className="field-control" name="display_name" autoComplete="name" minLength={1} maxLength={80} required /></label>}
        <label className="field-label">{link ? 'New password' : 'Password'}<input className="field-control" name="password" type="password" autoComplete={link ? 'new-password' : 'current-password'} minLength={link ? 12 : undefined} maxLength={256} disabled={page === 'reset' && busy && remaining === 0} required /></label>
        {link && <p className="account-hint">Use 12–256 characters.</p>}
        <button className="btn" data-variant={showGithubChoice ? 'secondary' : 'primary'} type="submit" disabled={busy}>{busy ? 'Please wait…' : title}</button>
      </form>)}
      {!showGithubState && !link && (view !== 'sign-in'
        ? <button className="btn" data-variant="link" type="button" disabled={busy} onClick={() => switchView('sign-in')}>Back to sign in</button>
        : showEmailForm && (auth.password_recovery === true
          ? <button id="account-forgot-link" className="btn" data-variant="link" type="button" disabled={busy} onClick={() => switchView('forgot')}>Forgot password?</button>
          : <p className="account-hint">Forgot your password? Ask an administrator for a reset link.</p>))}
      {link && <a className="btn" data-variant="link" href="#">Back to sign in</a>}
    </section>
  </main>
}
