import { act, createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { AdminPanel, formatBytes, formatDuration, invitationState } from './AdminPanel'
import { AccountPanel } from './AccountPanel'
import { SharePanel } from './SharePanel'
import { AdminActivity } from './AdminActivity'
import { waitFor } from './waitForTest'

let root: Root | undefined
afterEach(async () => {
  await act(async () => root?.unmount())
  root = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountAdmin(resources: Record<string, unknown>) {
  const page = createTestPage()
  Object.assign(page.globals.window, { location: { origin: 'https://trace.test', pathname: '/' } })
  Object.assign(page.globals.document, { getElementById: () => null })
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const fetchMock = vi.fn(async (path: string, init: RequestInit) => ({
    ok: true,
    json: async () => init.method === 'GET' ? resources[path] ?? [] : { token: 'invitation-token' },
  }))
  vi.stubGlobal('fetch', fetchMock)
  root = createRoot(page.place as unknown as Element)
  await act(async () => root!.render(createElement(AdminPanel, { onClose: () => {} })))
  await waitFor(() => !page.place.text.includes('Loading') && fetchMock.mock.calls.length >= 3)
  return { page, fetchMock }
}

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

test('member sign-in methods and reset consequences reflect linked identities', async () => {
  const user = { id: 'u1', email: 'a@example.com', display_name: 'Alice', site_role: 'member', status: 'active', last_login_at: null }
  const { page } = await mountAdmin({ '/api/admin/users': [
    { ...user, github_login: 'octocat', has_password: true },
    { ...user, id: 'u2', email: 'b@example.com', display_name: 'Bob', github_login: 'hubot', has_password: false },
    { ...user, id: 'u3', email: 'c@example.com', display_name: 'Cara', github_login: null, has_password: true },
  ] })
  expect(page.place.text).toContain('@octocat')
  expect(page.place.text).toContain('@hubot')
  expect(page.place.text).toContain('Password and GitHub')
  expect(page.place.text).toContain('GitHub only')
  expect(page.place.text).toContain('Password only')
  expect(page.place.text).toContain('unlinks GitHub')
  expect(page.place.all().some(node => (node.handlers as unknown as Record<string, unknown>)?.['aria-label'] === 'Create reset link for a@example.com')).toBe(true)
})

test('access request displays its identity and waiting state', async () => {
  const { page } = await mountAdmin({ '/api/admin/github-requests': [{ id: 'r1', github_id: '123', login: 'octocat', email: 'a@example.com', created_at: 1700000000 }] })
  expect(page.place.text).toContain('@octocat')
  expect(page.place.text).toContain('GitHub ID 123')
  expect(page.place.text).toContain('Requested ')
  expect(page.place.text).toContain('Waiting')
  const labels = page.place.all().map(node => (node.handlers as unknown as Record<string, unknown>)?.['aria-label'])
  expect(labels).toContain('Approve as member octocat')
  expect(labels).toContain('Reject octocat')
})

test('creates invitations and disables then enables a member', async () => {
  const user = { id: 'u1', email: 'a@example.com', display_name: 'Alice', site_role: 'member', status: 'active', last_login_at: null }
  const { page, fetchMock } = await mountAdmin({ '/api/admin/users': [user] })
  await act(async () => page.place.all().find(node => node.nodeName === 'INPUT')!.handlers.onChange({ target: { value: 'new@example.com' } }))
  await act(async () => page.place.all().find(node => node.nodeName === 'FORM')!.handlers.onSubmit({ preventDefault() {} }))
  await waitFor(() => page.place.text.includes('Invitation for new@example.com'))
  expect(fetchMock).toHaveBeenCalledWith('/api/admin/invitations', expect.objectContaining({ method: 'POST', body: JSON.stringify({ email: 'new@example.com' }) }))
  expect(page.place.text).toContain('Invitation for new@example.com')
  await act(async () => page.press('Disable'))
  await waitFor(() => page.place.text.includes('Confirm disable'))
  await act(async () => page.press('Confirm disable'))
  await waitFor(() => fetchMock.mock.calls.some(([path, init]) => path === '/api/admin/users/u1/status' && init.method === 'POST'))
  expect(fetchMock).toHaveBeenCalledWith('/api/admin/users/u1/status', expect.objectContaining({ method: 'POST', body: JSON.stringify({ status: 'disabled' }) }))
  user.status = 'disabled'
  // Reload members by remounting so the changed server state is returned.
  await act(async () => root!.unmount())
  const next = await mountAdmin({ '/api/admin/users': [user] })
  await act(async () => next.page.press('Enable'))
  await waitFor(() => next.fetchMock.mock.calls.some(([path, init]) => path === '/api/admin/users/u1/status' && init.method === 'POST'))
  expect(next.fetchMock).toHaveBeenCalledWith('/api/admin/users/u1/status', expect.objectContaining({ method: 'POST', body: JSON.stringify({ status: 'active' }) }))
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
  for (const id of ['account-grant-list', 'account-session-list', 'account-archived-list']) expect(account).toContain(`id="${id}"`)
  expect(renderToStaticMarkup(createElement(AdminActivity))).toContain('id="admin-audit-category"')
})
