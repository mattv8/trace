import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, test, vi } from 'vitest'
import { AdminPanel, formatBytes, formatDuration, invitationState } from './AdminPanel'
import { AccountPanel } from './AccountPanel'
import { SharePanel } from './SharePanel'
import { AdminActivity } from './AdminActivity'

const mockResources = vi.hoisted(() => ({} as Record<string, unknown>))
vi.mock('./shared', async importOriginal => {
  const shared = await importOriginal<typeof import('./shared')>()
  return {
    ...shared,
    useResource: (path: string) => path in mockResources
      ? { data: mockResources[path], error: null, loading: false, reload: () => {} }
      : shared.useResource(path),
  }
})
beforeEach(() => { for (const path of Object.keys(mockResources)) delete mockResources[path] })

const renderAdmin = () => renderToStaticMarkup(createElement(AdminPanel, { onClose: () => {} }))
const renderAccount = () => renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
const renderShare = () => renderToStaticMarkup(createElement(SharePanel, { name: 'bench', currentUserId: 'u1', onClose: () => {}, onChanged: () => {}, onArchived: () => {}, onLeft: () => {} }))

test('admin panel starts on members without opening expensive views', () => {
  const html = renderAdmin()
  for (const id of ['admin-panel', 'admin-views', 'admin-users', 'admin-invitations', 'admin-invite-form']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Loading members')
  expect(html).not.toContain('id="admin-usage"')
  expect(html).not.toContain('id="admin-audit"')
  expect(html).toContain('data-admin-view="members"')
  expect(html).toContain('class="field-label"')
  expect(html).not.toMatch(/role="(menu|menuitem)"/)
})

test('members view requests access applications and offers refresh', () => {
  const html = renderAdmin()
  expect(html).toContain('id="admin-github-requests"')
  expect(html).toContain('Loading access requests')
  expect(html).toContain('Refresh requests')
})

test('member sign-in methods and reset consequences reflect linked identities', () => {
  const user = { id: 'u1', email: 'a@example.com', display_name: 'Alice', site_role: 'member', status: 'active', last_login_at: null }
  mockResources['/api/admin/users'] = [
    { ...user, github_login: 'octocat', has_password: true },
    { ...user, id: 'u2', email: 'b@example.com', display_name: 'Bob', github_login: 'hubot', has_password: false },
    { ...user, id: 'u3', email: 'c@example.com', display_name: 'Cara', github_login: null, has_password: true },
  ]
  const html = renderAdmin()
  expect(html).toContain('@octocat')
  expect(html).toContain('@hubot')
  expect(html).toContain('Password and GitHub')
  expect(html).toContain('GitHub only')
  expect(html).toContain('Password only')
  expect(html).toContain('unlinks GitHub')
  expect(html).toContain('aria-label="Create reset link for a@example.com"')
})

test('access request displays its identity and waiting state', () => {
  mockResources['/api/admin/github-requests'] = [{ id: 'r1', github_id: '123', login: 'octocat', email: 'a@example.com', created_at: 1700000000 }]
  const html = renderAdmin()
  expect(html).toContain('@octocat')
  expect(html).toContain('GitHub ID 123')
  expect(html).toContain('Requested ')
  expect(html).toContain('>Waiting</span>')
  expect(html).toContain('aria-label="Approve as member octocat"')
  expect(html).toContain('aria-label="Reject octocat"')
})

test('helpers format usage and invitation state without separator glyphs', () => {
  expect(formatBytes(512)).toBe('512 B')
  expect(formatBytes(1536)).toBe('1.5 KB')
  expect(formatDuration(2500)).toBe('2.5 s')
  const base = { id: 'i', email_normalized: 'a@example.com', expires_at: 1000, accepted_at: null, revoked_at: null }
  expect(invitationState(base, 500)).toBe('pending')
  expect(invitationState(base, 1000)).toBe('expired')
  expect(invitationState({ ...base, accepted_at: 400 }, 500)).toBe('accepted')
  expect(invitationState({ ...base, revoked_at: 400 }, 500)).toBe('revoked')
  for (const html of [renderAccount(), renderAdmin(), renderShare()]) expect(html).not.toMatch(/[·•|]/)
})

test('management lists and activity category have stable hooks', () => {
  const account = renderAccount()
  for (const id of ['account-grant-list', 'account-token-list', 'account-session-list', 'account-archived-list']) expect(account).toContain(`id="${id}"`)
  expect(renderToStaticMarkup(createElement(AdminActivity))).toContain('id="admin-audit-category"')
})
