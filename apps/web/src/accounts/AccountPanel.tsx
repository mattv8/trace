import { useEffect, useRef, useState, type FormEvent } from 'react'
import { request } from '../accountApi'
import { MetaRow } from '../MetaRow'
import { SignInMethods } from './SignInMethods'
import { ConfirmAction, PageShell, Panel, ResourceStatus, SecretBanner, formatDate, formatTime, useAction, useResource, type Secret } from './shared'
import './AccountPanel.css'

interface Session { id: string; created_at: number; last_seen_at: number; current: boolean }
interface Grant { id: string; client_name: string; created_at: number }
interface ApiToken { id: string; name: string; token_prefix: string; last_used_at: number | null; expires_at: number | null }
interface ArchivedProject { name: string; archived_at: number }

const THIRTY_DAYS_SECONDS = 30 * 24 * 60 * 60
const INCORRECT_PASSWORD = 'Current password is incorrect'
const GITHUB_VERIFICATION_WINDOW_SECONDS = 10 * 60

export function tokenExpiryState(expiresAt: number | null, now = Date.now() / 1000): 'expired' | 'soon' | 'none' {
  if (expiresAt === null) return 'none'
  if (expiresAt <= now) return 'expired'
  return expiresAt <= now + THIRTY_DAYS_SECONDS ? 'soon' : 'none'
}

function focusPanel(id: string) {
  document.getElementById(`${id}-title`)?.focus()
}

export function PasswordPanel({ initialOpen = false }: { initialOpen?: boolean }) {
  const action = useAction()
  const [open, setOpen] = useState(initialOpen)
  const [passwords, setPasswords] = useState({ current: '', next: '' })
  const currentRef = useRef<HTMLInputElement>(null)
  const buttonRef = useRef<HTMLButtonElement>(null)
  const incorrect = action.error === INCORRECT_PASSWORD

  useEffect(() => { if (incorrect) currentRef.current?.focus() }, [incorrect])

  function openForm() {
    setOpen(true)
    requestAnimationFrame(() => currentRef.current?.focus())
  }
  function cancel() {
    setOpen(false)
    setPasswords({ current: '', next: '' })
    action.setError(null)
    requestAnimationFrame(() => buttonRef.current?.focus())
  }
  async function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const done = await action.run(() => request('/api/auth/password', 'POST', { current_password: passwords.current, password: passwords.next }))
    if (done) {
      setPasswords({ current: '', next: '' })
      window.dispatchEvent(new Event('trace:unauthorized'))
    }
  }

  return <Panel id="account-password" title="Password" description={open ? undefined : 'Changing it also revokes your tokens and MCP clients.'}
    action={!open && <button ref={buttonRef} type="button" className="btn" data-variant="secondary" onClick={openForm}>Change password</button>}
    error={incorrect ? null : action.error} onDismissError={() => action.setError(null)}>
    {open && <form className="account-password-form" id="account-password-form" onSubmit={event => void changePassword(event)}>
      <div className="account-form account-password-fields">
        <label className="field-label">Current password
          <input ref={currentRef} className="field-control" type="password" autoComplete="current-password" required aria-invalid={incorrect || undefined} aria-describedby={incorrect ? 'account-password-error-field' : undefined} value={passwords.current} onChange={event => setPasswords({ ...passwords, current: event.target.value })} />
          {incorrect && <span className="account-field-error" id="account-password-error-field">{INCORRECT_PASSWORD}.</span>}
        </label>
        <label className="field-label">New password
          <input className="field-control" type="password" autoComplete="new-password" required minLength={12} maxLength={256} aria-describedby="account-password-hint" value={passwords.next} onChange={event => setPasswords({ ...passwords, next: event.target.value })} />
        </label>
      </div>
      <p className="account-muted" id="account-password-hint">Use 12 to 256 characters. This signs you out of every browser and revokes your API tokens and connected MCP clients.</p>
      <div className="account-form">
        <button type="submit" className="btn" data-variant="primary" disabled={action.busy}>Change password</button>
        <button type="button" className="btn" data-variant="ghost" onClick={cancel}>Cancel</button>
      </div>
    </form>}
  </Panel>
}

export function AccountPanel({ email, onClose, onProjectRestored }: { email: string; onClose: () => void; onProjectRestored: (name: string) => void }) {
  const [githubReturn, setGithubReturn] = useState(() => typeof window === 'undefined' ? null : new URLSearchParams(window.location.search).get('github'))
  const [identityRequestedAt] = useState(() => Date.now())
  useEffect(() => {
    if (!['linked', 'verified', 'conflict', 'error'].includes(githubReturn ?? '')) return
    const url = new URL(window.location.href)
    url.searchParams.delete('github')
    window.history.replaceState(window.history.state, '', url)
  }, [githubReturn])
  const identity = useResource<{ github_enabled?: boolean; github_verified_until?: number | null; server_time?: number; user: { github_login?: string | null; has_password?: boolean } | null }>('/api/auth/me')
  const deadline = identity.data?.github_verified_until
  const serverTime = identity.data?.server_time
  const remaining = typeof deadline === 'number' && Number.isInteger(deadline) && typeof serverTime === 'number' && Number.isInteger(serverTime) ? deadline - serverTime : 0
  const verifiedAt = githubReturn === 'verified' && remaining > 0 ? identityRequestedAt + (Math.min(remaining, GITHUB_VERIFICATION_WINDOW_SECONDS) - GITHUB_VERIFICATION_WINDOW_SECONDS) * 1000 : null
  const sessions = useResource<Session[]>('/api/auth/sessions')
  const grants = useResource<Grant[]>('/api/auth/grants')
  const tokens = useResource<ApiToken[]>('/api/auth/tokens')
  const archived = useResource<ArchivedProject[]>('/api/archived-projects')
  const sessionsAction = useAction()
  const grantsAction = useAction()
  const tokensAction = useAction()
  const archivedAction = useAction()
  const [tokenName, setTokenName] = useState('')
  const [secret, setSecret] = useState<Secret | null>(null)
  const [announcement, setAnnouncement] = useState('')
  const tokenNameRef = useRef<HTMLInputElement>(null)

  async function signOut(path: '/api/auth/logout' | '/api/auth/logout-all') {
    if (await sessionsAction.run(() => request(path, 'POST', {}))) window.dispatchEvent(new Event('trace:unauthorized'))
    focusPanel('account-sessions')
  }
  async function revokeSession(session: Session) {
    if (await sessionsAction.run(() => request(`/api/auth/sessions/${encodeURIComponent(session.id)}`, 'DELETE'))) sessions.reload()
    focusPanel('account-sessions')
  }
  async function disconnectGrant(grant: Grant) {
    if (await grantsAction.run(() => request(`/api/auth/grants/${encodeURIComponent(grant.id)}`, 'DELETE'))) grants.reload()
    focusPanel('account-grants')
  }
  async function createToken(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const issued = await tokensAction.run(() => request<{ token: string }>('/api/auth/tokens', 'POST', { name: tokenName.trim() }))
    if (issued) {
      setTokenName('')
      setSecret({ title: 'API token created', value: issued.token, hint: 'Copy it now. It will not be shown again.' })
      tokens.reload()
    }
  }
  async function revokeToken(id: string) {
    if (await tokensAction.run(() => request(`/api/auth/tokens/${encodeURIComponent(id)}`, 'DELETE'))) tokens.reload()
    focusPanel('account-tokens')
  }
  async function restoreProject(name: string) {
    const restored = await archivedAction.run(() => request(`/api/projects/${encodeURIComponent(name)}/unarchive`, 'POST', {}))
    if (restored) {
      archived.reload()
      onProjectRestored(name)
      setAnnouncement(`${name} is back in your projects.`)
    }
    focusPanel('account-archived')
  }

  return <PageShell id="account-panel" title="Account" subtitle={`Signed in as ${email}`} onClose={onClose}>
    <div className="account-columns" id="account-columns">
      <div className="account-column" id="account-access-column">
        <Panel id="account-grants" title="Connected MCP clients" description="They act with your project permissions." error={grantsAction.error} onDismissError={() => grantsAction.setError(null)}>
          <ResourceStatus resource={grants} label="connected clients" />
          {grants.data?.length === 0 && <div className="empty-state" data-inline>No connected MCP clients.</div>}
          <div id="account-grant-list" className="record-list">{grants.data?.map(grant => <div className="record" data-grant-id={grant.id} key={grant.id}>
            <div><strong>{grant.client_name}</strong><MetaRow items={[`Connected ${formatDate(grant.created_at)}`]} /></div>
            <div className="record-actions"><ConfirmAction label="Disconnect" confirmLabel="Confirm disconnect" subject={grant.client_name} consequence={`${grant.client_name} loses access until you connect it again.`} disabled={grantsAction.busy} onConfirm={() => void disconnectGrant(grant)} /></div>
          </div>)}</div>
        </Panel>
        <Panel id="account-tokens" title="API tokens" description="For clients that need a bearer token. Valid for 365 days." error={tokensAction.error} onDismissError={() => tokensAction.setError(null)}>
          <form className="account-form" id="account-token-form" onSubmit={event => void createToken(event)}>
            <label className="field-label">Token name<input ref={tokenNameRef} className="field-control" type="text" required maxLength={256} value={tokenName} onChange={event => setTokenName(event.target.value)} /></label>
            <button type="submit" className="btn" data-variant="primary" disabled={tokensAction.busy || tokenName.trim() === ''}>Create token</button>
          </form>
          {secret && <SecretBanner secret={secret} secretFor="token" copyLabel="Copy API token" onDismiss={() => { setSecret(null); tokenNameRef.current?.focus() }} />}
          <ResourceStatus resource={tokens} label="API tokens" />
          {tokens.data?.length === 0 && <div className="empty-state" data-inline>No API tokens.</div>}
          <div id="account-token-list" className="record-list">{tokens.data?.map(item => {
            const state = tokenExpiryState(item.expires_at)
            return <div className="record" data-token-id={item.id} key={item.id}>
              <div><span className="account-token-title"><strong>{item.name}</strong>{state !== 'none' && <span className="badge" data-status={state === 'expired' ? 'fail' : 'warning'}>{state === 'expired' ? 'Expired' : 'Expires soon'}</span>}</span>
                <MetaRow items={[<code className="mono" key="prefix">{item.token_prefix}</code>, item.last_used_at === null ? 'Never used' : `Last used ${formatTime(item.last_used_at)}`, item.expires_at === null ? 'No expiry' : `${state === 'expired' ? 'Expired' : 'Expires'} ${formatDate(item.expires_at)}`]} />
              </div>
              <div className="record-actions"><ConfirmAction label="Revoke" confirmLabel="Confirm revoke" subject={item.name} consequence="Clients using this token stop working." disabled={tokensAction.busy} onConfirm={() => void revokeToken(item.id)} /></div>
            </div>
          })}</div>
        </Panel>
      </div>
      <div className="account-column" id="account-security-column">
        <Panel id="account-sessions" title="Signed-in browsers" description="Signed out after 7 idle days or 30 days in total." error={sessionsAction.error} onDismissError={() => sessionsAction.setError(null)}>
          <ResourceStatus resource={sessions} label="sessions" />
          {sessions.data?.length === 0 && <div className="empty-state" data-inline>No signed-in browsers.</div>}
          <div id="account-session-list" className="record-list">{sessions.data?.map(item => <div className="record" data-session-id={item.id} key={item.id}>
            <div><strong>{item.current ? 'This browser' : 'Other browser'}</strong><MetaRow items={[item.current ? `Since ${formatTime(item.created_at)}` : `Last seen ${formatTime(item.last_seen_at)}`]} /></div>
            <div className="record-actions">{item.current ? <button type="button" className="btn" data-variant="secondary" disabled={sessionsAction.busy} onClick={() => void signOut('/api/auth/logout')}>Sign out</button> : <ConfirmAction label="Sign out" confirmLabel="Confirm sign out" subject="other browser" consequence="That browser must sign in again." disabled={sessionsAction.busy} onConfirm={() => void revokeSession(item)} />}</div>
          </div>)}</div>
          <div><ConfirmAction label="Sign out everywhere" confirmLabel="Confirm sign out everywhere" consequence="Signs out every browser, including this one." disabled={sessionsAction.busy} onConfirm={() => void signOut('/api/auth/logout-all')} /></div>
        </Panel>
        {identity.data?.github_enabled && <SignInMethods login={identity.data.user?.github_login ?? null} hasPassword={identity.data.user?.has_password !== false} verifiedAt={githubReturn === 'verified' ? verifiedAt : null} githubReturn={githubReturn} onDismissReturn={() => setGithubReturn(null)} onChanged={() => { setGithubReturn(null); identity.reload() }} />}
        {identity.data?.user?.has_password !== false && <PasswordPanel />}
        <Panel id="account-archived" title="Archived projects" description="Only you can see these." error={archivedAction.error} onDismissError={() => archivedAction.setError(null)}>
          <ResourceStatus resource={archived} label="archived projects" />
          {archived.data?.length === 0 && <div className="empty-state" data-inline>No archived projects.</div>}
          <div id="account-archived-list" className="record-list">{archived.data?.map(project => <div className="record" data-archived-project={project.name} key={project.name}>
            <div><strong className="mono">{project.name}</strong><MetaRow items={[`Archived ${formatDate(project.archived_at)}`]} /></div>
            <div className="record-actions"><button type="button" className="btn" data-variant="secondary" aria-label={`Restore ${project.name}`} disabled={archivedAction.busy} onClick={() => void restoreProject(project.name)}>Restore</button></div>
          </div>)}</div>
          <span role="status">{announcement}</span>
        </Panel>
      </div>
    </div>
  </PageShell>
}
