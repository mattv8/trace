export const categories = [
  { label: 'All', value: '' },
  { label: 'Sign-ins', value: 'sign-ins' },
  { label: 'Access', value: 'access' },
  { label: 'Projects', value: 'projects' },
  { label: 'Jobs', value: 'jobs' },
] as const

export type Category = typeof categories[number]['value']
export const PAGE_SIZE = 25
export const API_PAGE_SIZE = 100

export function activityPaging(visible: number, loaded: number, hasMore: boolean): 'reveal' | 'fetch' | 'end' {
  if (visible < loaded) return 'reveal'
  return hasMore ? 'fetch' : 'end'
}

export function revealActivity(visible: number, loaded: number): number {
  return Math.min(visible + PAGE_SIZE, loaded)
}
export interface AuditEvent {
  id: string
  created_at: number
  action: string
  email: string | null
  source: string
  outcome: string
  target_email: string | null
  project: string | null
}

export function activityActor(email: string | null, source: string): string {
  return email || (source === 'cli' ? 'Command line' : 'Unknown account')
}

const labels: Record<string, string> = {
  login: 'Signed in', logout: 'Signed out', 'logout-all': 'Signed out everywhere',
  'password.change': 'Changed password', 'session.revoke': 'Signed out a browser',
  'recovery.request': 'Requested password recovery', 'user.password_reset': 'Reset password',
  'account.recover': 'Recovered account', 'account.bootstrap': 'Created first administrator',
  'oauth.issue': 'Connected MCP client', 'oauth.refresh': 'Refreshed MCP access',
  'oauth.revoke': 'Disconnected MCP client', 'oauth.consent': 'Answered MCP access request',
  'token.create': 'Created API token', 'token.revoke': 'Revoked API token',
  'invitation.create': 'Invited someone', 'invitation.revoke': 'Revoked invitation',
  'invitation.accept': 'Accepted invitation', 'user.status': 'Changed account status',
  'github.login': 'Signed in with GitHub', 'github.verify': 'Verified GitHub account',
  'github.password': 'Confirmed password for GitHub', 'github.request': 'Requested GitHub access',
  'github.link': 'Linked GitHub account', 'github.unlink': 'Unlinked GitHub account',
  'github.password.remove': 'Removed password', 'github.password.set': 'Set password',
  'github.request.approve': 'Approved GitHub access', 'github.request.reject': 'Rejected GitHub access',
  'user.reset': 'Created reset link', 'project.adopt': 'Adopted project',
  'project.save': 'Saved revision', 'project.restore': 'Restored revision',
  'project.archive': 'Archived project', 'project.unarchive': 'Restored archived project',
  'project.member.grant': 'Shared project', 'project.member.revoke': 'Removed project access',
  'project.access.update': 'Changed project general access',
  'project.member.leave': 'Left shared project',
  'project.owner.transfer': 'Transferred project ownership',
  'project.notification.queue': 'Queued share email', 'project.note.remove': 'Removed project note',
  'job.submit': 'Started job', 'job.sign_off': 'Signed off a package', 'simulation.start': 'Started simulation',
  'first_article.approve': 'Approved a first article',
  'simulation.finish': 'Finished simulation', 'firmware.run': 'Ran firmware',
}

export function activityLabel(action: string, outcome: string): string {
  if (action === 'login' && outcome !== 'success') return 'Sign-in attempt'
  if (action.startsWith('github.') && labels[action] && outcome !== 'success') return `Failed: ${labels[action]}`
  return labels[action] ?? action
}

export function activityQuery(category: Category, failures: boolean, before?: string): string {
  const params = new URLSearchParams()
  if (category) params.set('category', category)
  if (failures) params.set('failures', 'true')
  if (before) params.set('before', before)
  const query = params.toString()
  return `/api/admin/audit${query ? `?${query}` : ''}`
}

export function mergeActivity(existing: AuditEvent[], page: AuditEvent[]): AuditEvent[] {
  const seen = new Set(existing.map(event => event.id))
  return [...existing, ...page.filter(event => {
    if (seen.has(event.id)) return false
    seen.add(event.id)
    return true
  })]
}
