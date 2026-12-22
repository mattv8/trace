import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from 'react'
import { request, type User } from '../accountApi'
import { MetaRow } from '../MetaRow'
import './Panels.css'

interface Session { id: string; created_at: number; last_seen_at: number; current: boolean }
interface Grant { id: string; client_name: string; created_at: number }
interface ApiToken { id: string; name: string; token_prefix: string; created_at: number; last_used_at: number | null; expires_at: number | null }
interface Member { user_id: string; email: string; display_name: string; role: 'owner' | 'editor' | 'viewer' }
interface Invitation { id: string; email_normalized: string; expires_at: number; accepted_at: number | null; revoked_at: number | null }
interface Usage { user_id: string; email: string; projects: number; revisions: number; jobs: number; duration_ms: number; total_bytes: number; failed_jobs: number; last_active_at: number | null }
interface AuditEvent { id: string; created_at: number; action: string; email: string | null; source: string; outcome: string }
interface Secret { title: string; value: string; hint: string }
type InvitationState = 'pending' | 'accepted' | 'revoked' | 'expired'

export function accountLink(kind: 'invite' | 'reset', token: string): string {
  const base = typeof window === 'undefined' ? '' : `${window.location.origin}${window.location.pathname}`
  return `${base}#/${kind}/${encodeURIComponent(token)}`
}

export function invitationState(invitation: Invitation, now: number): InvitationState {
  if (invitation.accepted_at !== null) return 'accepted'
  if (invitation.revoked_at !== null) return 'revoked'
  if (invitation.expires_at <= now) return 'expired'
  return 'pending'
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit++
  }
  return `${value.toFixed(1)} ${units[unit]}`
}

export function formatDuration(milliseconds: number): string {
  return `${(milliseconds / 1000).toFixed(1)} s`
}

function formatTime(seconds: number | null): string {
  return seconds === null ? 'Never' : new Date(seconds * 1000).toLocaleString()
}

const invitationStatus: Record<InvitationState, { label: string; status: string }> = {
  pending: { label: 'Pending', status: 'info' },
  accepted: { label: 'Accepted', status: 'pass' },
  revoked: { label: 'Revoked', status: 'neutral' },
  expired: { label: 'Expired', status: 'warning' },
}

function messageOf(cause: unknown): string {
  return cause instanceof Error ? cause.message : 'Request failed'
}

interface Resource<T> { data: T | null; error: string | null; reload: () => void }

function useResource<T>(path: string): Resource<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    let current = true
    request<T>(path).then(
      value => { if (current) { setData(value); setError(null) } },
      (cause: unknown) => { if (current) setError(messageOf(cause)) },
    )
    return () => { current = false }
  }, [path, version])
  return { data, error, reload: () => setVersion(value => value + 1) }
}

function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  async function run<T>(task: () => Promise<T>): Promise<T | undefined> {
    setBusy(true)
    setError(null)
    try {
      return await task()
    } catch (cause) {
      setError(messageOf(cause))
      return undefined
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, setError, run }
}

function PageShell({ id, title, subtitle, onClose, children }: { id: string; title: string; subtitle: string; onClose: () => void; children: ReactNode }) {
  return <section className="page account-page" id={id} aria-labelledby={`${id}-title`}>
    <div className="page-header">
      <div>
        <h2 className="page-title" id={`${id}-title`}>{title}</h2>
        <p className="page-subtitle">{subtitle}</p>
      </div>
      <button type="button" className="btn" data-variant="ghost" onClick={onClose}>Close</button>
    </div>
    <div className="page-body">{children}</div>
  </section>
}

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return <section className="account-section" id={id} aria-labelledby={`${id}-title`}>
    <h3 className="account-section-title" id={`${id}-title`}>{title}</h3>
    {children}
  </section>
}

function ErrorBanner({ message, onDismiss }: { message: string | null; onDismiss: () => void }) {
  if (!message) return null
  return <div className="banner" data-tone="error" role="alert">
    <span>{message}</span>
    <button type="button" className="btn banner-actions" data-variant="ghost" onClick={onDismiss}>Dismiss</button>
  </div>
}

function ResourceStatus({ resource, label }: { resource: Resource<unknown>; label: string }) {
  if (resource.data) return null
  if (resource.error) return <div className="banner" data-tone="error" role="alert">
    <span>Couldn't load {label}. {resource.error}</span>
    <button type="button" className="btn banner-actions" data-variant="secondary" onClick={resource.reload}>Retry</button>
  </div>
  return <div className="empty-state" data-inline role="status">
    <span className="spinner" aria-hidden="true" />
    <span>Loading {label}…</span>
  </div>
}

function ConfirmAction({ label, confirmLabel, disabled, onConfirm }: { label: string; confirmLabel: string; disabled: boolean; onConfirm: () => void }) {
  const [armed, setArmed] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const cancelRef = useRef<HTMLButtonElement>(null)
  const restoreFocus = useRef(false)
  useEffect(() => {
    if (armed) cancelRef.current?.focus()
    else if (restoreFocus.current) {
      restoreFocus.current = false
      triggerRef.current?.focus()
    }
  }, [armed])

  function cancel() {
    restoreFocus.current = true
    setArmed(false)
  }

  function onKeyDown(event: KeyboardEvent<HTMLSpanElement>) {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    cancel()
  }

  if (!armed) return <button ref={triggerRef} type="button" className="btn" data-variant="secondary" disabled={disabled} onClick={() => setArmed(true)}>{label}</button>
  return <span className="confirm-action" onKeyDown={onKeyDown}>
    <button type="button" className="btn account-destructive" data-variant="secondary" disabled={disabled} onClick={() => { setArmed(false); onConfirm() }}>{confirmLabel}</button>
    <button ref={cancelRef} type="button" className="btn" data-variant="ghost" onClick={cancel}>Cancel</button>
  </span>
}

function CopyButton({ text, autoFocus = false }: { text: string; autoFocus?: boolean }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setState('copied')
    } catch {
      setState('failed')
    }
  }
  const label = state === 'copied' ? 'Copied' : state === 'failed' ? 'Copy failed' : 'Copy'
  return <button type="button" className="btn" data-variant="secondary" autoFocus={autoFocus} onClick={() => void copy()}>{label}</button>
}

function SecretBanner({ secret, onDismiss }: { secret: Secret; onDismiss: () => void }) {
  return <div className="banner account-secret" data-tone="info">
    <div className="account-secret-body">
      <strong>{secret.title}</strong>
      <code className="mono secret-value">{secret.value}</code>
      <span className="account-muted">{secret.hint}</span>
    </div>
    <div className="banner-actions account-secret-actions">
      <CopyButton text={secret.value} autoFocus />
      <button type="button" className="btn" data-variant="ghost" onClick={onDismiss}>Dismiss</button>
    </div>
  </div>
}

export function AccountPanel({ onClose }: { onClose: () => void }) {
  const sessions = useResource<Session[]>('/api/auth/sessions')
  const grants = useResource<Grant[]>('/api/auth/grants')
  const tokens = useResource<ApiToken[]>('/api/auth/tokens')
  const action = useAction()
  const [passwords, setPasswords] = useState({ current: '', next: '' })
  const [tokenName, setTokenName] = useState('')
  const [secret, setSecret] = useState<Secret | null>(null)

  async function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const done = await action.run(() => request('/api/auth/password', 'POST', { current_password: passwords.current, password: passwords.next }))
    if (done) {
      setPasswords({ current: '', next: '' })
      window.dispatchEvent(new Event('trace:unauthorized'))
    }
  }

  async function signOut(path: '/api/auth/logout' | '/api/auth/logout-all') {
    if (await action.run(() => request(path, 'POST', {}))) window.dispatchEvent(new Event('trace:unauthorized'))
  }

  async function revokeSession(session: Session) {
    if (await action.run(() => request(`/api/auth/sessions/${encodeURIComponent(session.id)}`, 'DELETE'))) {
      if (session.current) window.dispatchEvent(new Event('trace:unauthorized'))
      else sessions.reload()
    }
  }

  async function createToken(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const issued = await action.run(() => request<{ token: string }>('/api/auth/tokens', 'POST', { name: tokenName.trim() }))
    if (issued) {
      setTokenName('')
      setSecret({ title: 'API token created', value: issued.token, hint: 'Copy it now. It will not be shown again.' })
      tokens.reload()
    }
  }

  async function revokeToken(id: string) {
    if (await action.run(() => request(`/api/auth/tokens/${encodeURIComponent(id)}`, 'DELETE'))) tokens.reload()
  }

  return <PageShell id="account-panel" title="Account" subtitle="Your password, signed-in browsers and API tokens." onClose={onClose}>
    <ErrorBanner message={action.error} onDismiss={() => action.setError(null)} />

    <Section id="account-password" title="Password">
      <form className="account-form" id="account-password-form" onSubmit={event => void changePassword(event)}>
        <label className="field-label">Current password
          <input className="field-control" type="password" autoComplete="current-password" required value={passwords.current} onChange={event => setPasswords({ ...passwords, current: event.target.value })} />
        </label>
        <label className="field-label">New password
          <input className="field-control" type="password" autoComplete="new-password" required minLength={12} maxLength={256} aria-describedby="account-password-hint" value={passwords.next} onChange={event => setPasswords({ ...passwords, next: event.target.value })} />
        </label>
        <button type="submit" className="btn" data-variant="primary" disabled={action.busy}>Change password</button>
      </form>
      <p className="account-muted" id="account-password-hint">Use 12 to 256 characters. Sign-in is required again after you change your password, so you will be signed out here.</p>
    </Section>

    <Section id="account-sessions" title="Signed-in browsers">
      <ResourceStatus resource={sessions} label="sessions" />
      {sessions.data?.length === 0 && <div className="empty-state" data-inline>No signed-in browsers.</div>}
      {sessions.data?.map(item => <div className="record-row" data-session-id={item.id} key={item.id}>
        <span className="badge" data-status="neutral">{item.current ? 'Current' : 'Other'}</span>
        <MetaRow items={[`Started ${formatTime(item.created_at)}`, `Last seen ${formatTime(item.last_seen_at)}`]} />
        <ConfirmAction label="Revoke" confirmLabel="Confirm revoke" disabled={action.busy} onConfirm={() => void revokeSession(item)} />
      </div>)}
      <div className="account-form">
        <button type="button" className="btn" data-variant="secondary" disabled={action.busy} onClick={() => void signOut('/api/auth/logout')}>Sign out</button>
        <ConfirmAction label="Sign out everywhere" confirmLabel="Confirm sign out everywhere" disabled={action.busy} onConfirm={() => void signOut('/api/auth/logout-all')} />
      </div>
    </Section>

    <Section id="account-grants" title="Connected MCP clients">
      <ResourceStatus resource={grants} label="connected clients" />
      {grants.data?.length === 0 && <p className="account-muted">No connected clients.</p>}
      {grants.data?.map(grant => <div className="record-row" data-grant-id={grant.id} key={grant.id}>
        <strong>{grant.client_name}</strong>
        <span>Approved {formatTime(grant.created_at)}</span>
        <ConfirmAction label="Revoke" confirmLabel="Confirm revoke" disabled={action.busy} onConfirm={async () => {
          if (await action.run(() => request(`/api/auth/grants/${grant.id}`, 'DELETE'))) grants.reload()
        }} />
      </div>)}
    </Section>

    <Section id="account-tokens" title="API tokens">
      <form className="account-form" id="account-token-form" onSubmit={event => void createToken(event)}>
        <label className="field-label">Token name
          <input className="field-control" type="text" required value={tokenName} onChange={event => setTokenName(event.target.value)} />
        </label>
        <button type="submit" className="btn" data-variant="primary" disabled={action.busy || tokenName.trim() === ''}>Create token</button>
      </form>
      {secret && <SecretBanner key={secret.value} secret={secret} onDismiss={() => setSecret(null)} />}
      <ResourceStatus resource={tokens} label="API tokens" />
      {tokens.data?.length === 0 && <div className="empty-state" data-inline>No API tokens.</div>}
      {tokens.data?.map(item => <div className="record-row" data-token-id={item.id} key={item.id}>
        <code className="mono">{item.token_prefix}</code>
        <div>
          <strong>{item.name}</strong>
          <MetaRow items={[`Created ${formatTime(item.created_at)}`, `Last used ${formatTime(item.last_used_at)}`, item.expires_at === null ? 'No expiry' : `Expires ${formatTime(item.expires_at)}`]} />
        </div>
        <ConfirmAction label="Revoke" confirmLabel="Confirm revoke" disabled={action.busy} onConfirm={() => void revokeToken(item.id)} />
      </div>)}
    </Section>
  </PageShell>
}

export function AdminPanel({ onClose, currentUserId }: { onClose: () => void; currentUserId?: string }) {
  const users = useResource<User[]>('/api/admin/users')
  const invitations = useResource<Invitation[]>('/api/admin/invitations')
  const usage = useResource<Usage[]>('/api/admin/usage')
  const audit = useResource<AuditEvent[]>('/api/admin/audit')
  const action = useAction()
  const [inviteEmail, setInviteEmail] = useState('')
  const [secret, setSecret] = useState<Secret | null>(null)

  async function setStatus(user: User, status: 'active' | 'disabled') {
    if (await action.run(() => request(`/api/admin/users/${encodeURIComponent(user.id)}/status`, 'POST', { status }))) users.reload()
  }

  async function issueReset(user: User) {
    const issued = await action.run(() => request<{ token: string }>(`/api/admin/users/${encodeURIComponent(user.id)}/reset`, 'POST', {}))
    if (issued) setSecret({ title: `Reset link for ${user.email}`, value: accountLink('reset', issued.token), hint: 'Share it only with this member. It can be used once.' })
  }

  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const email = inviteEmail.trim()
    const issued = await action.run(() => request<{ token: string }>('/api/admin/invitations', 'POST', { email }))
    if (issued) {
      setInviteEmail('')
      setSecret({ title: `Invitation for ${email}`, value: accountLink('invite', issued.token), hint: 'Valid for 7 days. Share it privately.' })
      invitations.reload()
    }
  }

  async function revokeInvitation(id: string) {
    if (await action.run(() => request(`/api/admin/invitations/${encodeURIComponent(id)}`, 'DELETE'))) invitations.reload()
  }

  const now = Math.floor(Date.now() / 1000)

  return <PageShell id="admin-panel" title="Administration" subtitle="Members, invitations, usage and recent activity." onClose={onClose}>
    <ErrorBanner message={action.error} onDismiss={() => action.setError(null)} />
    {secret && <SecretBanner key={secret.value} secret={secret} onDismiss={() => setSecret(null)} />}

    <Section id="admin-users" title="Members">
      <ResourceStatus resource={users} label="members" />
      {users.data && <div className="table-scroll"><table id="admin-user-table" className="data-table">
        <thead><tr><th>Email</th><th>Name</th><th>Role</th><th>Status</th><th>Last sign-in</th><th>Actions</th></tr></thead>
        <tbody>{users.data.map(user => <tr key={user.id} data-user-id={user.id}>
          <td>{user.email}</td>
          <td>{user.display_name}</td>
          <td><span className="badge" data-status="neutral">{user.site_role}</span></td>
          <td><span className="badge" data-status={user.status === 'active' ? 'pass' : 'warning'}>{user.status}</span></td>
          <td>{formatTime(user.last_login_at)}</td>
          <td className="account-actions">
            {user.id === currentUserId
              ? <button type="button" className="btn" data-variant="secondary" disabled title="You can't disable your own account" aria-label={`Disable ${user.email} (your account)`}>Disable</button>
              : user.status === 'active'
                ? <ConfirmAction label="Disable" confirmLabel="Confirm disable" disabled={action.busy} onConfirm={() => void setStatus(user, 'disabled')} />
                : <button type="button" className="btn" data-variant="secondary" disabled={action.busy} onClick={() => void setStatus(user, 'active')}>Enable</button>}
            <button type="button" className="btn" data-variant="ghost" disabled={action.busy} onClick={() => void issueReset(user)}>Reset link</button>
          </td>
        </tr>)}</tbody>
      </table></div>}
    </Section>

    <Section id="admin-invitations" title="Invitations">
      <form className="account-form" id="admin-invite-form" onSubmit={event => void invite(event)}>
        <label className="field-label">Email
          <input className="field-control" type="email" required value={inviteEmail} onChange={event => setInviteEmail(event.target.value)} />
        </label>
        <button type="submit" className="btn" data-variant="primary" disabled={action.busy || inviteEmail.trim() === ''}>Create invitation</button>
      </form>
      <ResourceStatus resource={invitations} label="invitations" />
      {invitations.data?.length === 0 && <div className="empty-state" data-inline>No invitations.</div>}
      {invitations.data && invitations.data.length > 0 && <div className="table-scroll"><table id="admin-invitation-table" className="data-table">
        <thead><tr><th>Email</th><th>Status</th><th>Expires</th><th>Actions</th></tr></thead>
        <tbody>{invitations.data.map(item => {
          const state = invitationState(item, now)
          return <tr key={item.id} data-invitation-id={item.id}>
            <td>{item.email_normalized}</td>
            <td><span className="badge" data-status={invitationStatus[state].status}>{invitationStatus[state].label}</span></td>
            <td>{formatTime(item.expires_at)}</td>
            <td>{state === 'pending' && <ConfirmAction label="Revoke" confirmLabel="Confirm revoke" disabled={action.busy} onConfirm={() => void revokeInvitation(item.id)} />}</td>
          </tr>
        })}</tbody>
      </table></div>}
    </Section>

    <Section id="admin-usage" title="Usage (jobs in the last 30 days)">
      <ResourceStatus resource={usage} label="usage" />
      {usage.data && <div className="table-scroll"><table id="admin-usage-table" className="data-table">
        <thead><tr><th>Email</th><th>Projects</th><th>Revisions</th><th>Jobs</th><th>Job time</th><th>Storage</th><th>Failed jobs</th><th>Last active</th></tr></thead>
        <tbody>{usage.data.map(row => <tr key={row.user_id} data-usage-user-id={row.user_id}>
          <td>{row.email}</td>
          <td className="num">{row.projects}</td>
          <td className="num">{row.revisions}</td>
          <td className="num">{row.jobs}</td>
          <td className="num">{formatDuration(row.duration_ms)}</td>
          <td className="num">{formatBytes(row.total_bytes)}</td>
          <td className="num">{row.failed_jobs}</td>
          <td>{formatTime(row.last_active_at)}</td>
        </tr>)}</tbody>
      </table></div>}
    </Section>

    <Section id="admin-audit" title="Recent activity">
      <ResourceStatus resource={audit} label="activity" />
      {audit.data && <div className="table-scroll"><table id="admin-audit-table" className="data-table">
        <thead><tr><th>Time</th><th>Action</th><th>User</th><th>Source</th><th>Outcome</th></tr></thead>
        <tbody>{audit.data.map(event => <tr key={event.id} data-audit-id={event.id}>
          <td>{formatTime(event.created_at)}</td>
          <td className="mono">{event.action}</td>
          <td>{event.email ?? 'No user'}</td>
          <td>{event.source}</td>
          <td><span className="badge" data-status={event.outcome === 'success' ? 'pass' : 'fail'}>{event.outcome}</span></td>
        </tr>)}</tbody>
      </table></div>}
    </Section>
  </PageShell>
}

const roleLabels: Record<'viewer' | 'editor', string> = { viewer: 'Viewer', editor: 'Editor' }

export function SharePanel({ name, onClose, onChanged }: { name: string; onClose: () => void; onChanged: () => void }) {
  const membersPath = `/api/projects/${encodeURIComponent(name)}/members`
  const members = useResource<Member[]>(membersPath)
  const action = useAction()
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<'viewer' | 'editor'>('viewer')
  const [archived, setArchived] = useState(false)

  async function share(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const target = email.trim()
    if (await action.run(() => request(membersPath, 'POST', { email: target, role }))) {
      setEmail('')
      members.reload()
      onChanged()
    }
  }

  async function changeRole(member: Member, nextRole: 'viewer' | 'editor') {
    if (member.role === nextRole) return
    if (await action.run(() => request(membersPath, 'POST', { email: member.email, role: nextRole }))) {
      members.reload()
      onChanged()
    }
  }

  async function remove(member: Member) {
    if (await action.run(() => request(`${membersPath}/${encodeURIComponent(member.user_id)}`, 'DELETE'))) {
      members.reload()
      onChanged()
    }
  }

  async function archive() {
    if (await action.run(() => request(`/api/projects/${encodeURIComponent(name)}/archive`, 'POST', {}))) {
      setArchived(true)
      onChanged()
    }
  }

  return <PageShell id="share-panel" title={`Share ${name}`} subtitle="Owners choose who can view or edit this project." onClose={onClose}>
    <ErrorBanner message={action.error} onDismiss={() => action.setError(null)} />
    {archived && <div className="banner" data-tone="warning" role="status"><span>This project is archived.</span></div>}

    <Section id="share-members" title="People">
      <ResourceStatus resource={members} label="members" />
      {members.data && <div className="table-scroll"><table id="share-member-table" className="data-table">
        <thead><tr><th>Person</th><th>Role</th><th>Actions</th></tr></thead>
        <tbody>{members.data.map(member => <tr key={member.user_id} data-member-id={member.user_id}>
          <td><strong>{member.display_name}</strong><div className="account-muted">{member.email}</div></td>
          <td>
            <span className="badge" data-status="neutral">{member.role === 'owner' ? 'Owner' : roleLabels[member.role]}</span>
            {member.role !== 'owner' && <select className="field-control" aria-label={`Role for ${member.email}`} value={member.role} disabled={action.busy || archived} onChange={event => void changeRole(member, event.target.value === 'editor' ? 'editor' : 'viewer')}>
              <option value="viewer">Viewer</option>
              <option value="editor">Editor</option>
            </select>}
          </td>
          <td>{member.role !== 'owner' && <ConfirmAction label="Remove" confirmLabel="Confirm remove" disabled={action.busy || archived} onConfirm={() => void remove(member)} />}</td>
        </tr>)}</tbody>
      </table></div>}
    </Section>

    <Section id="share-invite" title="Add or change a person">
      <form className="account-form" id="share-form" onSubmit={event => void share(event)}>
        <label className="field-label">Email
          <input className="field-control" type="email" required value={email} onChange={event => setEmail(event.target.value)} />
        </label>
        <label className="field-label">Role
          <select className="field-control" value={role} onChange={event => setRole(event.target.value === 'editor' ? 'editor' : 'viewer')}>
            <option value="viewer">Viewer</option>
            <option value="editor">Editor</option>
          </select>
        </label>
        <button type="submit" className="btn" data-variant="primary" disabled={action.busy || archived || email.trim() === ''}>Save access</button>
      </form>
    </Section>

    <Section id="share-archive" title="Archive">
      <p className="account-muted">Archiving stops changes to this project.</p>
      <div>
        <ConfirmAction label="Archive project" confirmLabel="Confirm archive" disabled={action.busy || archived} onConfirm={() => void archive()} />
      </div>
    </Section>
  </PageShell>
}
