import { useEffect, useRef, useState, type FormEvent, type MouseEvent } from 'react'
import { removeGithubPassword, setGithubPassword, startGithub, unlinkGithub } from '../accountApi'
import { GitHubMark } from '../GitHubMark'
import { ErrorBanner, Panel, useAction } from './shared'

type MethodAction = 'link' | 'unlink' | 'remove-password' | 'set-password'
const VERIFY_WINDOW_MS = 10 * 60 * 1000

export function verificationIsFresh(verifiedAt: number | null, now: number): boolean {
  return verifiedAt !== null && now >= verifiedAt && now - verifiedAt < VERIFY_WINDOW_MS
}

export function SignInMethods({ login, hasPassword, verifiedAt: initialVerifiedAt, githubReturn, onDismissReturn, onChanged }: {
  login: string | null; hasPassword: boolean; verifiedAt: number | null; githubReturn?: string | null; onDismissReturn?: () => void; onChanged: () => void
}) {
  const action = useAction()
  const [form, setForm] = useState<MethodAction | null>(() => initialVerifiedAt !== null || githubReturn === 'verified' ? (hasPassword ? 'remove-password' : 'set-password') : null)
  const [verifiedAt, setVerifiedAt] = useState(initialVerifiedAt)
  const [password, setPassword] = useState('')
  const [announcement, setAnnouncement] = useState('')
  const triggerRef = useRef<HTMLButtonElement>(null)
  const passwordOperation = form === 'remove-password' || form === 'set-password'
  const recentlyVerified = verificationIsFresh(verifiedAt, Date.now())

  useEffect(() => {
    if (githubReturn === 'verified' || initialVerifiedAt !== null) {
      document.getElementById(verificationIsFresh(initialVerifiedAt, Date.now()) ? 'signin-method-password' : 'signin-method-verify')?.focus()
    }
  }, [])
  useEffect(() => {
    if (verifiedAt === null) return
    const expire = () => {
      if (!verificationIsFresh(verifiedAt, Date.now())) {
        const passwordFocused = document.activeElement?.id === 'signin-method-password'
        setVerifiedAt(null)
        setPassword('')
        if (passwordFocused) requestAnimationFrame(() => document.getElementById('signin-method-verify')?.focus())
      }
    }
    const timer = window.setTimeout(expire, Math.max(0, verifiedAt + VERIFY_WINDOW_MS - Date.now()))
    document.addEventListener('visibilitychange', expire)
    return () => { window.clearTimeout(timer); document.removeEventListener('visibilitychange', expire) }
  }, [verifiedAt])

  function open(next: MethodAction, event: MouseEvent<HTMLButtonElement>) {
    triggerRef.current = event.currentTarget
    setPassword('')
    action.setError(null)
    setAnnouncement('')
    onDismissReturn?.()
    setForm(next)
    requestAnimationFrame(() => document.getElementById(next === 'link' || next === 'unlink' || verificationIsFresh(verifiedAt, Date.now()) ? 'signin-method-password' : 'signin-method-verify')?.focus())
  }

  function cancel() {
    setForm(null)
    setPassword('')
    action.setError(null)
    requestAnimationFrame(() => (triggerRef.current ?? document.getElementById('account-signin-methods-title'))?.focus())
  }

  async function verify() {
    const result = await action.run(() => startGithub('verify'))
    if (result) window.location.assign(result.url)
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!form) return
    if (passwordOperation && !verificationIsFresh(verifiedAt, Date.now())) {
      setVerifiedAt(null)
      setPassword('')
      document.getElementById('signin-method-verify')?.focus()
      return
    }
    if (form === 'link') {
      const result = await action.run(() => startGithub('link', { password }))
      if (result) window.location.assign(result.url)
      return
    }
    const operation = form === 'unlink' ? unlinkGithub : form === 'remove-password' ? removeGithubPassword : setGithubPassword
    const result = await action.run(async () => {
      try {
        return await operation(password)
      } catch (error) {
        if (error instanceof Error && error.message === 'Recent GitHub verification required') {
          setVerifiedAt(null)
          setPassword('')
          requestAnimationFrame(() => document.getElementById('signin-method-verify')?.focus())
        }
        throw error
      }
    })
    if (result) {
      setAnnouncement(form === 'unlink' ? 'GitHub account unlinked.' : form === 'remove-password' ? 'Password removed.' : 'Password set.')
      setForm(null)
      setPassword('')
      setVerifiedAt(null)
      onChanged()
      requestAnimationFrame(() => document.getElementById('account-signin-methods-title')?.focus())
    }
  }

  const labels: Record<MethodAction, string> = {
    link: 'Link GitHub account', unlink: 'Unlink GitHub account',
    'remove-password': 'Switch to GitHub only', 'set-password': 'Set password',
  }

  return <Panel id="account-signin-methods" title="Sign-in methods" error={action.error} onDismissError={() => action.setError(null)}>
    <ErrorBanner id="account-github-error" message={githubReturn === 'conflict' ? 'This GitHub account cannot be linked or verified with this account.' : githubReturn === 'error' ? 'GitHub authorization could not be completed. Please try again.' : null} onDismiss={onDismissReturn} />
    <div role="status">{(announcement || githubReturn === 'linked') && <div className="banner" data-tone="info">{announcement || 'GitHub account linked.'}</div>}</div>
    <div id="account-signin-method-list" className="record-list">
    <div id="account-github-method" className="record">
      <div><strong>GitHub</strong><p className="account-muted">{login ? `Linked as @${login}` : 'Not linked'}</p></div>
      {!form && <div id="account-github-actions" className="record-actions">
        {!login && hasPassword && <button type="button" className="btn" data-variant="secondary" onClick={event => open('link', event)}><GitHubMark /> Link GitHub account</button>}
        {login && hasPassword && <button type="button" className="btn" data-variant="secondary" onClick={event => open('unlink', event)}>Unlink GitHub account</button>}
      </div>}
    </div>
    <div id="account-password-method" className="record">
      <div><strong>Password</strong><p className="account-muted">{hasPassword ? 'Available' : 'Not set'}</p></div>
      {!form && login && <div id="account-password-method-actions" className="record-actions">
        {hasPassword ? <button type="button" className="btn" data-variant="secondary" onClick={event => open('remove-password', event)}>Switch to GitHub only</button> : <button type="button" className="btn" data-variant="secondary" onClick={event => open('set-password', event)}>Set password</button>}
      </div>}
    </div>
    </div>
    {form && <form id="account-signin-method-form" className="account-password-form" onSubmit={event => void submit(event)} onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); cancel() } }}>
      {form === 'unlink' && <p className="account-muted">Unlinking GitHub leaves your password as your only sign-in method.</p>}
      {passwordOperation && <>
        <p className="account-muted">{recentlyVerified ? 'GitHub account verified. Verification is valid for 10 minutes.' : 'Verify your GitHub account before continuing. Verification is valid for 10 minutes.'}</p>
        {form === 'remove-password' && <p className="account-muted">If you lose access to GitHub, you will need an administrator to recover your account. The last active administrator with a password cannot switch to GitHub only.</p>}
        {!recentlyVerified && <div><button id="signin-method-verify" type="button" className="btn" data-variant="secondary" disabled={action.busy} onClick={() => void verify()}>Verify GitHub account</button></div>}
      </>}
      {(!passwordOperation || recentlyVerified) && <label className="field-label">{form === 'set-password' ? 'New password' : 'Current password'}
        <input id="signin-method-password" className="field-control" type="password" autoComplete={form === 'set-password' ? 'new-password' : 'current-password'} required minLength={form === 'set-password' ? 12 : undefined} maxLength={256} value={password} onChange={event => setPassword(event.target.value)} />
      </label>}
      <div id="account-signin-method-form-actions" className="account-form">
        {(!passwordOperation || recentlyVerified) && <button type="submit" className="btn" data-variant="primary" disabled={action.busy}>{labels[form]}</button>}
        <button type="button" className="btn" data-variant="ghost" onClick={cancel}>Cancel</button>
      </div>
    </form>}
  </Panel>
}
