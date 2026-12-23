import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { request } from '../accountApi'
import type { AccessSource, GeneralAccess } from '../types'
import { MemberPicker, type Candidate } from './MemberPicker'
import { ConfirmAction, CopyButton, ErrorBanner, InlineConfirm, PageShell, Panel, ResourceStatus, useAction, useResource } from './shared'
import './SharePanel.css'

interface Member { user_id: string; email: string; display_name: string; role: 'owner' | 'editor' | 'viewer'; status?: 'active' | 'disabled' }
interface SharingData {
  name: string; role: 'owner' | 'editor' | 'viewer'; direct_role: 'editor' | 'viewer' | null
  access_source: 'owner' | 'direct' | 'workspace'; general_access: GeneralAccess
  owner: { user_id?: string; display_name: string; email?: string }; members: Member[]; notifications_available: boolean
}

export function friendlyShareError(message: string): string {
  if (message === 'User not found') return 'No active Trace account uses this email. Ask an administrator to invite them first.'
  if (message === 'Owner cannot be a member' || message === 'You already own this project') return 'You already own this project.'
  if (message === 'New owner must already be a project member') return 'Add this person to the project before transferring ownership.'
  if (message === 'Owner cannot leave project') return 'Transfer ownership before leaving this project.'
  if (message === 'No direct membership to leave') return 'You are not on this project’s member list.'
  return message
}

export function SharePanel({ name, currentUserId, listRole, listDirectRole, listAccessSource, listGeneralAccess, onClose, onChanged, onArchived, onLeft }: {
  name: string; currentUserId: string; listRole?: 'owner' | 'editor' | 'viewer'; listDirectRole?: 'editor' | 'viewer' | null; listAccessSource?: AccessSource; listGeneralAccess?: GeneralAccess
  onClose: () => void; onChanged: () => void; onArchived: (name: string) => void
  onLeft: (name: string, remainingRole: 'viewer' | 'editor' | null) => void
}) {
  const base = `/api/projects/${encodeURIComponent(name)}`
  const membersPath = `${base}/members`
  const sharing = useResource<SharingData>(`${base}/sharing`)
  const membersAction = useAction(), inviteAction = useAction(), archiveAction = useAction(), accessAction = useAction(), transferAction = useAction()
  const [query, setQuery] = useState('')
  const [picked, setPicked] = useState<Candidate | null>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  const [role, setRole] = useState<'viewer' | 'editor'>('viewer')
  const [notify, setNotify] = useState(true)
  const [status, setStatus] = useState('')
  const [armEditAccess, setArmEditAccess] = useState(false)
  const [transferOpen, setTransferOpen] = useState(false)
  const [transferId, setTransferId] = useState('')
  const [armedTransferId, setArmedTransferId] = useState<string | null>(null)
  const mounted = useRef(false)
  const initialList = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => { if (initialList.current) initialList.current = false; else sharing.reload() }, [listRole, listDirectRole, listAccessSource, listGeneralAccess, sharing.reload])
  const data = sharing.data
  const isOwner = data?.role === 'owner' && (listRole === undefined || listRole === 'owner')
  const workspaceOnly = data?.access_source === 'workspace' || listAccessSource === 'workspace'
  const targetEmail = picked?.email ?? query.trim()
  async function share(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!data || !targetEmail) return
    const label = picked?.display_name ?? targetEmail
    const result = await inviteAction.run(() => request<{ notification?: 'queued' | 'skipped' }>(membersPath, 'POST', { email: targetEmail, role, notify: data.notifications_available && notify }))
    if (result) { setQuery(''); setPicked(null); setStatus(`${label} can now ${role === 'editor' ? 'edit' : 'view'}. ${result.notification === 'queued' ? 'Email notification queued.' : 'Send them the link.'}`); sharing.reload(); onChanged() }
  }
  async function changeRole(member: Member, nextRole: 'viewer' | 'editor') {
    if (member.role === nextRole) return
    if (await membersAction.run(() => request(membersPath, 'POST', { email: member.email, role: nextRole, notify: false }))) { setStatus(`${member.display_name} can now ${nextRole === 'editor' ? 'edit' : 'view'}.`); sharing.reload(); onChanged() }
  }
  async function remove(member: Member) {
    try { if (await membersAction.run(() => request(`${membersPath}/${encodeURIComponent(member.user_id)}`, 'DELETE'))) { setStatus(`${member.display_name} no longer has ${data?.general_access === 'private' ? 'access' : 'direct access'}.`); sharing.reload(); onChanged() } }
    finally { if (mounted.current) document.getElementById('share-members-title')?.focus() }
  }
  async function leave() {
    const result = await membersAction.run(() => request<{ remaining_role: 'viewer' | 'editor' | null }>(`${base}/leave`, 'POST', {}))
    if (!result) return
    onLeft(name, result.remaining_role)
    if (result.remaining_role) { sharing.reload(); setStatus(`You left the member list. You can still ${result.remaining_role === 'editor' ? 'edit' : 'view'} through access for all Trace members.`); document.getElementById('share-panel-title')?.focus() }
  }
  async function updateGeneralAccess(general_access: GeneralAccess) {
    if (await accessAction.run(() => request(`${base}/access`, 'POST', { general_access }))) { setArmEditAccess(false); sharing.reload(); onChanged() }
  }
  async function transfer(target: Member) {
    if (await transferAction.run(() => request(`${base}/transfer`, 'POST', { user_id: target.user_id }))) { setTransferOpen(false); setArmedTransferId(null); sharing.reload(); onChanged(); setStatus(`${target.display_name} now owns ${name}. You can edit.`); document.getElementById('share-panel-title')?.focus() }
  }
  async function archive() {
    if (await archiveAction.run(() => request(`${base}/archive`, 'POST', {}))) onArchived(name)
    else if (mounted.current) document.getElementById('share-archive-title')?.focus()
  }
  const subtitle = !data ? `Manage access to ${name}.` : isOwner ? 'Owned by you.' : `Owned by ${data.owner.display_name}. You can ${data.role === 'editor' ? 'edit' : 'view'}${workspaceOnly ? ' through access for all Trace members' : ''}.`
  const projectLink = typeof window === 'undefined' ? `#/projects/${encodeURIComponent(name)}` : `${window.location.origin}${window.location.pathname}#/projects/${encodeURIComponent(name)}`
  const eligible = data?.members.filter(member => member.role !== 'owner' && member.status !== 'disabled') ?? []
  const target = eligible.find(member => member.user_id === transferId) ?? eligible[0]
  const armedTarget = eligible.find(member => member.user_id === armedTransferId) ?? null
  useEffect(() => {
    if (armedTransferId !== null && (!armedTarget || transferId !== armedTransferId)) setArmedTransferId(null)
  }, [armedTransferId, armedTarget, transferId])
  useEffect(() => {
    if (!transferOpen) return
    const frame = requestAnimationFrame(() => (document.getElementById('share-transfer-select') ?? document.getElementById('share-transfer-cancel'))?.focus())
    return () => cancelAnimationFrame(frame)
  }, [transferOpen])
  function handleKeyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key !== 'Escape') return
    if (event.currentTarget.querySelector('#share-member-options')) {
      event.preventDefault(); event.stopPropagation(); setPickerOpen(false); document.getElementById('share-member-picker')?.focus()
    } else {
      const armed = (event.target instanceof Element ? event.target.closest('.confirm-action[data-armed="true"]') : null) ?? event.currentTarget.querySelector('.confirm-action[data-armed="true"]')
      if (armed) { event.stopPropagation(); armed.querySelector<HTMLButtonElement>('[data-variant="ghost"]')?.click() }
      else if (event.target instanceof HTMLInputElement && event.target.id === 'share-member-picker') {
        event.stopPropagation()
        if (event.target.value) { setQuery(''); setPicked(null) }
        else onClose()
      }
    }
  }
  const sorted = [...(data?.members ?? [])].sort((a, b) => Number(b.role === 'owner') - Number(a.role === 'owner') || Number(b.user_id === currentUserId) - Number(a.user_id === currentUserId) || a.display_name.localeCompare(b.display_name))
  return <PageShell id="share-panel" title={`Share ${name}`} subtitle={subtitle} onClose={onClose} onKeyDownCapture={handleKeyDown}>
    {(!data || sharing.error) && <ResourceStatus resource={sharing} label="sharing" />}
    {data && <>
      <Panel id="share-access" title="General access" description="Applies to Trace members not listed under People. A copied link opens only for people with access." action={<CopyButton id="share-copy-link" text={projectLink} idleText="Copy link" label="Copy project link" />} error={accessAction.error ? friendlyShareError(accessAction.error) : null} onDismissError={() => accessAction.setError(null)}>
        {isOwner ? <><div id="share-access-level" className="segmented" role="group" aria-label="General access">{(['private', 'viewer', 'editor'] as const).map(level => <button key={level} type="button" data-access-level={level} aria-pressed={data.general_access === level} disabled={accessAction.busy} onClick={() => { if (level === 'editor' && data.general_access !== 'editor') setArmEditAccess(true); else { setArmEditAccess(false); if (level !== data.general_access) void updateGeneralAccess(level) } }}>{level === 'private' ? 'Private' : level === 'viewer' ? 'Can view' : 'Can edit'}</button>)}</div>
          {armEditAccess && <InlineConfirm id="share-access-confirm" consequence="Every active Trace member can save revisions and run jobs." confirmLabel="Allow editing" disabled={accessAction.busy} onConfirm={() => void updateGeneralAccess('editor')} onCancel={() => { setArmEditAccess(false); document.querySelector<HTMLButtonElement>('[data-access-level="editor"]')?.focus() }} />}</> : null}
        <p id="share-access-summary" className="account-muted">{data.general_access === 'private' ? 'Only the people listed below can open this project.' : data.general_access === 'viewer' ? 'All Trace members can view this project.' : 'All Trace members can edit this project and run jobs.'}</p>
      </Panel>
      <Panel id="share-members" title="People" description={isOwner ? 'Viewers inspect designs and files. Editors also save revisions and run jobs.' : 'Only the owner can add people or change roles.'} error={membersAction.error ? friendlyShareError(membersAction.error) : null} onDismissError={() => membersAction.setError(null)}>
        {isOwner && <div id="share-invite"><form className="account-form share-form" id="share-form" onSubmit={event => void share(event)}>
          <MemberPicker projectName={name} value={query} picked={picked} disabled={inviteAction.busy} open={pickerOpen} onOpenChange={setPickerOpen} onValueChange={setQuery} onPick={setPicked} />
          <label className="field-label">Role <select className="field-control share-form-role" value={role} onChange={event => setRole(event.target.value === 'editor' ? 'editor' : 'viewer')}><option value="viewer">Viewer</option><option value="editor">Editor</option></select></label>
          {data.notifications_available && <label className="share-notify-label"><input id="share-notify" className="share-notify-checkbox" type="checkbox" checked={notify} onChange={event => setNotify(event.target.checked)} /><span>Email them about this</span></label>}
          <button type="submit" className="btn" data-variant="primary" disabled={inviteAction.busy || targetEmail === ''}>Save access</button>
          <ErrorBanner id="share-invite-error" message={inviteAction.error ? friendlyShareError(inviteAction.error) : null} onDismiss={() => inviteAction.setError(null)} />
        </form></div>}
        <div id="share-status" role="status">{status}</div>
        <div className="record-list" id="share-member-table">{workspaceOnly ? <><div className="record share-member" data-member-id={data.owner.user_id ?? 'owner'}><strong>{data.owner.display_name}</strong><span>Owner</span></div><p className="account-muted">You have access because all Trace members can {data.role === 'editor' ? 'edit' : 'view'}. Only the owner can see or change the member list.</p></> : sorted.map(member => <div className="record share-member" key={member.user_id} data-member-id={member.user_id}>
          <div className="share-member-identity"><strong>{member.display_name}</strong> {member.user_id === currentUserId && <span className="badge" data-status="neutral" data-variant="tag">You</span>} {member.status === 'disabled' && <span className="badge" data-status="warning">Disabled</span>}<div className="account-muted">{member.email}</div></div>
          {member.role === 'owner' ? <span>Owner</span> : isOwner ? <select className="field-control share-member-role" aria-label={`Access for ${member.email}`} value={member.role} disabled={membersAction.busy} onChange={event => void changeRole(member, event.target.value === 'editor' ? 'editor' : 'viewer')}><option value="viewer">Viewer</option><option value="editor">Editor</option></select> : <span>{member.role === 'editor' ? 'Editor' : 'Viewer'}</span>}
          <div className="record-actions">{isOwner && member.role !== 'owner' && <ConfirmAction label="Remove" confirmLabel="Confirm remove" subject={member.email} consequence={data.general_access === 'private' ? `${member.email} loses access. Downloaded copies are not recalled.` : `Removes direct access for ${member.email}. They will still have ${data.general_access === 'editor' ? 'edit' : 'view'} access because all Trace members have it.`} disabled={membersAction.busy} onConfirm={() => void remove(member)} />}{!workspaceOnly && !isOwner && member.user_id === currentUserId && data.direct_role !== null && <ConfirmAction label="Leave" confirmLabel="Confirm leave" subject={name} consequence={data.general_access === 'private' ? `You lose access to ${name}. The owner can add you again.` : `You'll keep ${data.general_access === 'editor' ? 'edit' : 'view'} access because all Trace members have it.`} disabled={membersAction.busy} onConfirm={() => void leave()} />}</div>
        </div>)}</div>
        {isOwner && data.general_access === 'private' && data.members.length === 1 && <p className="account-muted">Only you have access. Add people or change General access.</p>}
      </Panel>
      {isOwner && <><Panel id="share-transfer" title="Transfer ownership" description="Hand over sharing and archive control to an existing project member. You become an Editor." action={!transferOpen && <button id="share-transfer-open" type="button" className="btn" data-variant="secondary" onClick={() => setTransferOpen(true)}>Transfer ownership…</button>} error={transferAction.error ? friendlyShareError(transferAction.error) : null} onDismissError={() => transferAction.setError(null)}>
        {transferOpen && <div id="share-transfer-form" className="share-transfer-form">{target ? <><label className="field-label">New owner <select id="share-transfer-select" className="field-control" value={target.user_id} disabled={armedTransferId !== null} onChange={event => setTransferId(event.target.value)}>{eligible.map(member => <option key={member.user_id} value={member.user_id}>{member.display_name} ({member.email})</option>)}</select></label>{armedTransferId !== null && armedTarget && transferId === armedTransferId ? <InlineConfirm confirmLabel="Confirm transfer" subject={armedTarget.email} consequence={`${armedTarget.display_name} becomes the owner. You become an Editor. Only ${armedTarget.display_name} can transfer it back.`} disabled={transferAction.busy} onConfirm={() => void transfer(armedTarget)} onCancel={() => { setArmedTransferId(null); requestAnimationFrame(() => document.getElementById('share-transfer-submit')?.focus()) }} /> : armedTransferId === null && <button id="share-transfer-submit" type="button" className="btn" data-variant="secondary" disabled={transferAction.busy} onClick={() => { setTransferId(target.user_id); setArmedTransferId(target.user_id) }}>Transfer to {target.display_name}</button>}</> : <p className="account-muted">Add someone to this project before transferring ownership.</p>}{armedTransferId === null && <button id="share-transfer-cancel" type="button" className="btn" data-variant="ghost" onClick={() => { setTransferOpen(false); requestAnimationFrame(() => document.getElementById('share-transfer-open')?.focus()) }}>Cancel</button>}</div>}
      </Panel>
      <Panel id="share-archive" title="Archive project" description="Hides it from you and everyone it is shared with. Files and history are kept, and you can restore it from Account." error={archiveAction.error} onDismissError={() => archiveAction.setError(null)}><div><ConfirmAction label="Archive project" confirmLabel="Confirm archive" subject={name} consequence="Everyone loses access until you restore it." disabled={archiveAction.busy} onConfirm={() => void archive()} /></div></Panel></>}
    </>}
  </PageShell>
}
