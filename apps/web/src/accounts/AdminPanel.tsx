import { useRef, useState, type FormEvent } from 'react'
import { request, type User } from '../accountApi'
import { MetaRow } from '../MetaRow'
import { AdminActivity } from './AdminActivity'
import { ConfirmAction, ErrorBanner, PageShell, Panel, ResourceStatus, SecretBanner, formatDate, formatTime, useAction, useResource, type Secret } from './shared'
import './AdminPanel.css'

interface Invitation { id: string; email_normalized: string; expires_at: number; accepted_at: number | null; revoked_at: number | null }
interface GithubRequest { id: string; github_id: string; login: string; email: string; created_at: number }
interface Usage { user_id: string; email: string; projects: number; revisions: number; jobs: number; duration_ms: number; total_bytes: number; failed_jobs: number; last_active_at: number | null }
type InvitationState = 'pending' | 'accepted' | 'revoked' | 'expired'
type View = 'members' | 'usage' | 'activity'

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
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++ }
  return `${value.toFixed(1)} ${units[unit]}`
}

export function formatDuration(milliseconds: number): string {
  return `${(milliseconds / 1000).toFixed(1)} s`
}

const invitationStatus: Record<InvitationState, { label: string; status: string }> = {
  pending: { label: 'Pending', status: 'neutral' },
  accepted: { label: 'Accepted', status: 'pass' },
  revoked: { label: 'Revoked', status: 'neutral' },
  expired: { label: 'Expired', status: 'warning' },
}

function Members({ currentUserId }: { currentUserId?: string }) {
  const requests = useResource<GithubRequest[]>('/api/admin/github-requests')
  const requestsAction = useAction()
  const users = useResource<User[]>('/api/admin/users')
  const invitations = useResource<Invitation[]>('/api/admin/invitations')
  const usersAction = useAction()
  const invitationsAction = useAction()
  const createAction = useAction()
  const [inviteEmail, setInviteEmail] = useState('')
  const [filter, setFilter] = useState<'pending' | 'all'>('pending')
  const [userSecret, setUserSecret] = useState<Secret | null>(null)
  const [invitationSecret, setInvitationSecret] = useState<Secret | null>(null)
  const resetButton = useRef<HTMLButtonElement | null>(null)
  const emailField = useRef<HTMLInputElement>(null)

  async function setStatus(user: User, status: 'active' | 'disabled') {
    const result = await usersAction.run(() => request(`/api/admin/users/${encodeURIComponent(user.id)}/status`, 'POST', { status }))
    if (result) users.reload()
    document.getElementById('admin-users-title')?.focus()
  }

  async function decideRequest(item: GithubRequest, decision: 'approve' | 'reject') {
    const result = await requestsAction.run(() => request(`/api/admin/github-requests/${encodeURIComponent(item.id)}`, 'POST', { decision }))
    if (result) { requests.reload(); users.reload() }
    document.getElementById('admin-github-requests-title')?.focus()
  }

  async function issueReset(user: User, button: HTMLButtonElement) {
    const issued = await usersAction.run(() => request<{ token: string }>(`/api/admin/users/${encodeURIComponent(user.id)}/reset`, 'POST', {}))
    if (issued) {
      resetButton.current = button
      setUserSecret({ title: `Reset link for ${user.email}`, value: accountLink('reset', issued.token), hint: user.github_login ? 'Works once. Share it only with this member. Redeeming it unlinks GitHub.' : 'Works once. Share it only with this member.' })
    }
  }

  async function createInvitation(email: string) {
    const issued = await createAction.run(async () => {
      try {
        return await request<{ token: string }>('/api/admin/invitations', 'POST', { email })
      } catch (error) {
        if (error instanceof Error && error.message === 'Email already registered or invited') throw new Error('This email already has an account or a pending invitation.')
        throw error
      }
    })
    if (issued) {
      setInvitationSecret({ title: `Invitation for ${email}`, value: accountLink('invite', issued.token), hint: 'Valid for 7 days and works once. Share it privately.' })
      invitations.reload()
    }
    return issued
  }

  function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const email = inviteEmail.trim()
    void createInvitation(email).then(issued => {
      if (issued) setInviteEmail(current => current.trim() === email ? '' : current)
    })
  }

  async function revokeInvitation(id: string) {
    const result = await invitationsAction.run(() => request(`/api/admin/invitations/${encodeURIComponent(id)}`, 'DELETE'))
    if (result) invitations.reload()
    document.getElementById('admin-invitations-title')?.focus()
  }

  const now = Math.floor(Date.now() / 1000)
  const visibleInvitations = invitations.data?.filter(item => filter === 'all' || invitationState(item, now) === 'pending')
  return <>
    <Panel id="admin-github-requests" title="Access requests" description="People signing in with GitHub need approval before joining as members." error={requestsAction.error} onDismissError={() => requestsAction.setError(null)} action={<button type="button" className="btn" data-variant="secondary" disabled={requests.loading} onClick={requests.reload}>Refresh requests</button>}>
      <ResourceStatus resource={requests} label="access requests" />
      {requests.data?.length === 0 && <div className="empty-state" data-inline>No pending access requests.</div>}
      <div id="admin-github-request-list" className="record-list">{requests.data?.map(item => <div className="record" data-request-id={item.id} key={item.id}>
        <div><strong>@{item.login}</strong> <span className="badge" data-status="neutral">Waiting</span><span className="admin-sub">{item.email}</span><MetaRow items={[`GitHub ID ${item.github_id}`, `Requested ${formatDate(item.created_at)}`]} /></div>
        <div className="record-actions">
          <ConfirmAction label="Approve as member" confirmLabel="Confirm approval" subject={item.login} consequence="Creates a member account." disabled={requestsAction.busy} onConfirm={() => void decideRequest(item, 'approve')} />
          <ConfirmAction label="Reject" confirmLabel="Confirm rejection" subject={item.login} consequence="This access request will be rejected." disabled={requestsAction.busy} onConfirm={() => void decideRequest(item, 'reject')} />
        </div>
      </div>)}</div>
    </Panel>
    <Panel error={usersAction.error} onDismissError={() => usersAction.setError(null)} id="admin-users" title="Members">
      {userSecret && <SecretBanner secret={userSecret} secretFor="reset" copyLabel="Copy reset link" onDismiss={() => { setUserSecret(null); resetButton.current?.focus() }} />}
      <ResourceStatus resource={users} label="members" />
      {users.data && <div id="admin-user-table" className="record-list">{users.data.map(user => <div className="record admin-member" key={user.id} data-user-id={user.id}>
        <div><strong>{user.display_name}</strong>{user.id === currentUserId && <> <span className="badge" data-status="neutral" data-variant="tag">You</span></>}<span className="admin-sub">{user.email}</span>
          <span className="admin-sub">{user.github_login ? `${user.has_password === false ? 'GitHub only' : 'Password and GitHub'} (@${user.github_login})` : user.has_password === false ? 'No sign-in method' : 'Password only'}</span>
          {user.github_login && user.status === 'active' && <span className="admin-sub">Redeeming a reset link unlinks GitHub.</span>}
        </div>
        <span>{user.site_role === 'admin' ? 'Admin' : 'Member'}</span>
        <span className="badge" data-status={user.status === 'active' ? 'pass' : 'warning'}>{user.status === 'active' ? 'Active' : 'Disabled'}</span>
        <span className="account-muted">{formatTime(user.last_login_at)}</span>
        <div className="record-actions">
          {user.status === 'active' ? <>
            <button type="button" className="btn" data-variant="secondary" aria-label={`Create reset link for ${user.email}`} disabled={usersAction.busy} onClick={event => void issueReset(user, event.currentTarget)}>Reset link</button>
            {user.id !== currentUserId && <ConfirmAction label="Disable" confirmLabel="Confirm disable" subject={user.email} consequence={`Signs ${user.email} out everywhere and revokes their tokens and MCP clients.`} disabled={usersAction.busy} onConfirm={() => void setStatus(user, 'disabled')} />}
          </> : <button type="button" className="btn" data-variant="secondary" aria-label={`Enable ${user.email}`} disabled={usersAction.busy} onClick={() => void setStatus(user, 'active')}>Enable</button>}
        </div>
      </div>)}</div>}
    </Panel>
    <Panel error={invitationsAction.error} onDismissError={() => invitationsAction.setError(null)} id="admin-invitations" title="Invitations" description="Links are shown once. If one is lost, revoke it and invite again." action={<div id="admin-invitation-filter" className="segmented" role="group" aria-label="Invitation filter">
      <button type="button" aria-pressed={filter === 'pending'} onClick={() => setFilter('pending')}>Pending</button>
      <button type="button" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>All</button>
    </div>}>
      <form className="account-form" id="admin-invite-form" onSubmit={invite}>
        <label className="field-label">Email<input ref={emailField} className="field-control" type="email" required value={inviteEmail} onChange={event => setInviteEmail(event.target.value)} /></label>
        <button type="submit" className="btn" data-variant="primary" disabled={createAction.busy || inviteEmail.trim() === ''}>Create invitation</button>
      </form>
      <ErrorBanner id="admin-invite-error" message={createAction.error} onDismiss={() => createAction.setError(null)} />
      {invitationSecret && <SecretBanner secret={invitationSecret} secretFor="invite" copyLabel="Copy invitation link" onDismiss={() => { setInvitationSecret(null); emailField.current?.focus() }} />}
      <ResourceStatus resource={invitations} label="invitations" />
      {visibleInvitations?.length === 0 && <div className="empty-state" data-inline>{filter === 'pending' ? 'No pending invitations.' : 'No invitations.'}</div>}
      {visibleInvitations && <div id="admin-invitation-table" className="record-list">{visibleInvitations.map(item => {
        const state = invitationState(item, now)
        const date = state === 'accepted' ? item.accepted_at : state === 'revoked' ? item.revoked_at : item.expires_at
        return <div className="record admin-invitation" key={item.id} data-invitation-id={item.id}>
          <strong>{item.email_normalized}</strong>
          <span className="badge" data-status={invitationStatus[state].status}>{invitationStatus[state].label}</span>
          <span className="account-muted">{state === 'pending' ? 'Expires' : invitationStatus[state].label} {date !== null && formatDate(date)}</span>
          <div className="record-actions">
            {state === 'pending' && <ConfirmAction label="Revoke" confirmLabel="Confirm revoke" subject={item.email_normalized} consequence="The link stops working." disabled={invitationsAction.busy} onConfirm={() => void revokeInvitation(item.id)} />}
            {(state === 'expired' || state === 'revoked') && <button type="button" className="btn" data-variant="secondary" aria-label={`Invite again ${item.email_normalized}`} disabled={createAction.busy} onClick={() => void createInvitation(item.email_normalized)}>Invite again</button>}
          </div>
        </div>
      })}</div>}
    </Panel>
  </>
}

function UsagePanel() {
  const usage = useResource<Usage[]>('/api/admin/usage')
  return <Panel id="admin-usage" title="Usage" description="Jobs, time and failures cover the last 30 days. The rest are current totals for owned projects." action={<button type="button" className="btn" data-variant="secondary" disabled={usage.loading} onClick={usage.reload}>Measure again</button>}>
    <ResourceStatus resource={usage} label="usage" />
    {usage.data && <div className="table-scroll"><table id="admin-usage-table" className="data-table" data-reflow="cards">
      <thead><tr><th>Member</th><th>Projects</th><th>Revisions</th><th>Storage</th><th>Jobs</th><th>Job time</th><th>Failed</th><th>Last active</th></tr></thead>
      <tbody>{usage.data.map(row => <tr className="admin-usage-row" key={row.user_id} data-usage-user-id={row.user_id}>
        <td data-label="Member"><strong>{row.email}</strong></td><td className="num" data-label="Projects">{row.projects}</td><td className="num" data-label="Revisions">{row.revisions}</td><td className="num" data-label="Storage">{formatBytes(row.total_bytes)}</td><td className="num" data-label="Jobs">{row.jobs}</td><td className="num" data-label="Job time">{formatDuration(row.duration_ms)}</td><td className="num" data-label="Failed">{row.failed_jobs}</td><td data-label="Last active">{formatTime(row.last_active_at)}</td>
      </tr>)}</tbody>
    </table></div>}
  </Panel>
}

export function AdminPanel({ onClose, currentUserId }: { onClose: () => void; currentUserId?: string }) {
  const [view, setView] = useState<View>('members')
  const [opened, setOpened] = useState<View[]>(['members'])
  function selectView(next: View) {
    setView(next)
    setOpened(previous => previous.includes(next) ? previous : [...previous, next])
  }
  return <PageShell id="admin-panel" title="Administration" onClose={onClose} controls={<div id="admin-views" className="segmented" role="group" aria-label="Administration view">
    {(['members', 'usage', 'activity'] as const).map(item => <button key={item} type="button" aria-pressed={view === item} onClick={() => selectView(item)}>{item[0].toUpperCase() + item.slice(1)}</button>)}
  </div>}>
    <div data-admin-view="members" hidden={view !== 'members'} className="admin-view"><Members currentUserId={currentUserId} /></div>
    {opened.includes('usage') && <div data-admin-view="usage" hidden={view !== 'usage'} className="admin-view"><UsagePanel /></div>}
    {opened.includes('activity') && <div data-admin-view="activity" hidden={view !== 'activity'} className="admin-view"><AdminActivity /></div>}
  </PageShell>
}
