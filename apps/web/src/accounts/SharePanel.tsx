import { useEffect, useRef, useState, type FormEvent } from 'react'
import { request } from '../accountApi'
import { ConfirmAction, ErrorBanner, PageShell, Panel, ResourceStatus, useAction, useResource } from './shared'
import './SharePanel.css'

interface Member { user_id: string; email: string; display_name: string; role: 'owner' | 'editor' | 'viewer' }

export function friendlyShareError(message: string): string {
  if (message === 'User not found') return 'No active Trace account uses this email. Ask an administrator to invite them first.'
  if (message === 'Owner cannot be a member') return 'You already own this project.'
  return message
}

export function SharePanel({ name, onClose, onChanged, onArchived }: { name: string; onClose: () => void; onChanged: () => void; onArchived: (name: string) => void }) {
  const membersPath = `/api/projects/${encodeURIComponent(name)}/members`
  const members = useResource<Member[]>(membersPath)
  const membersAction = useAction()
  const inviteAction = useAction()
  const archiveAction = useAction()
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<'viewer' | 'editor'>('viewer')
  const [status, setStatus] = useState('')
  const mounted = useRef(false)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])

  async function share(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (await inviteAction.run(() => request(membersPath, 'POST', { email: email.trim(), role }))) {
      setEmail('')
      members.reload()
      onChanged()
    }
  }

  async function changeRole(member: Member, nextRole: 'viewer' | 'editor') {
    if (member.role === nextRole) return
    setStatus('')
    if (await membersAction.run(() => request(membersPath, 'POST', { email: member.email, role: nextRole }))) {
      setStatus(`${member.email} can now ${nextRole === 'editor' ? 'edit' : 'view'}.`)
      members.reload()
      onChanged()
    }
  }

  async function remove(member: Member) {
    try {
      if (await membersAction.run(() => request(`${membersPath}/${encodeURIComponent(member.user_id)}`, 'DELETE'))) {
        members.reload()
        onChanged()
      }
    } finally {
      if (mounted.current) document.getElementById('share-members-title')?.focus()
    }
  }

  async function archive() {
    if (await archiveAction.run(() => request(`/api/projects/${encodeURIComponent(name)}/archive`, 'POST', {}))) onArchived(name)
    else if (mounted.current) document.getElementById('share-archive-title')?.focus()
  }

  return <PageShell id="share-panel" title={`Share ${name}`} subtitle="Only you, the owner, can change access." onClose={onClose}>
    <Panel id="share-members" title="People" description="Viewers inspect designs and files. Editors can also save revisions and run jobs." error={membersAction.error ? friendlyShareError(membersAction.error) : null} onDismissError={() => membersAction.setError(null)}>
      <div id="share-invite">
        <form className="account-form share-form" id="share-form" onSubmit={event => void share(event)}>
          <label className="field-label">Email
            <input className="field-control" type="email" required value={email} onChange={event => setEmail(event.target.value)} />
          </label>
          <label className="field-label">Role
            <select className="field-control share-form-role" value={role} onChange={event => setRole(event.target.value === 'editor' ? 'editor' : 'viewer')}>
              <option value="viewer">Viewer</option><option value="editor">Editor</option>
            </select>
          </label>
          <button type="submit" className="btn" data-variant="primary" disabled={inviteAction.busy || email.trim() === ''}>Save access</button>
        </form>
        <ErrorBanner id="share-invite-error" message={inviteAction.error ? friendlyShareError(inviteAction.error) : null} onDismiss={() => inviteAction.setError(null)} />
      </div>
      <ResourceStatus resource={members} label="members" />
      <div role="status">{status}</div>
      {members.data && <div className="record-list" id="share-member-table">{members.data.map(member => <div className="record share-member" key={member.user_id} data-member-id={member.user_id}>
        <div className="share-member-identity"><strong>{member.display_name}</strong> {member.role === 'owner' && <span className="badge" data-status="neutral">You</span>}<div className="account-muted">{member.email}</div></div>
        {member.role === 'owner' ? <span>Owner</span> : <select className="field-control share-member-role" aria-label={`Access for ${member.email}`} value={member.role} disabled={membersAction.busy} onChange={event => void changeRole(member, event.target.value === 'editor' ? 'editor' : 'viewer')}>
          <option value="viewer">Viewer</option><option value="editor">Editor</option>
        </select>}
        <div className="record-actions">{member.role !== 'owner' && <ConfirmAction label="Remove" confirmLabel="Confirm remove" subject={member.email} consequence={`${member.email} loses access. Downloaded copies are not recalled.`} disabled={membersAction.busy} onConfirm={() => void remove(member)} />}</div>
      </div>)}</div>}
    </Panel>
    <Panel id="share-archive" title="Archive project" description="Hides it from you and everyone it is shared with. Files and history are kept, and you can restore it from Account." error={archiveAction.error} onDismissError={() => archiveAction.setError(null)}>
      <div><ConfirmAction label="Archive project" confirmLabel="Confirm archive" subject={name} consequence="Everyone loses access until you restore it." disabled={archiveAction.busy} onConfirm={() => void archive()} /></div>
    </Panel>
  </PageShell>
}
