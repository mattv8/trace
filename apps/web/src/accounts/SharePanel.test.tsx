import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { friendlyShareError, SharePanel } from './SharePanel'
import { ArchivedPanel } from './ArchivedPanel'
import { waitFor } from './waitForTest'

const owner = { user_id: 'owner', email: 'owner@example.com', display_name: 'Owner', role: 'owner' as const }
const member = { user_id: 'member', email: 'member@example.com', display_name: 'Member', role: 'viewer' as const, status: 'disabled' as const }
const data = { name: 'bench', role: 'owner' as const, direct_role: null, access_source: 'owner' as const, general_access: 'private' as const, owner, members: [owner, member], notifications_available: true }
let root: Root | undefined

afterEach(async () => {
  await act(async () => root?.unmount())
  root = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountShare(value: unknown = data, listRole?: 'owner' | 'editor' | 'viewer', listAccessSource?: 'owner' | 'direct' | 'workspace') {
  const page = createTestPage()
  Object.assign(page.globals.window, { location: { origin: 'https://trace.test', pathname: '/' } })
  Object.assign(page.globals.document, { getElementById: () => null })
  const createElementNode = page.globals.document.createElement as (name: string) => import('../reactTestPage').FakeNode
  page.globals.document.createElement = (name: string) => {
    const node = createElementNode(name)
    if (name === 'select') Object.defineProperty(node, 'options', { get: () => node.childNodes })
    return node
  }
  for (const [name, global] of Object.entries(page.globals)) vi.stubGlobal(name, global)
  const fetchMock = vi.fn(async (path: string, init: RequestInit) => ({
    ok: true, json: async () => init.method === 'GET' ? (path.endsWith('/sharing') ? value : []) : { notification: 'queued' },
  }))
  vi.stubGlobal('fetch', fetchMock)
  const onChanged = vi.fn()
  root = createRoot(page.place as unknown as Element)
  await act(async () => root!.render(createElement(SharePanel, { name: 'bench', currentUserId: 'owner', listRole, listAccessSource, onClose: () => {}, onChanged, onArchived: () => {}, onLeft: () => {} })))
  await waitFor(() => !page.place.text.includes('Loading sharing') && fetchMock.mock.calls.length > 0)
  return { page, fetchMock, onChanged }
}

function props(node: { handlers: unknown }): Record<string, unknown> {
  return node.handlers as Record<string, unknown>
}

test('owner sees member and sharing controls', async () => {
  const { page } = await mountShare()
  const ids = page.place.all().map(node => props(node)?.id)
  for (const id of ['share-access', 'share-access-level', 'share-members', 'share-form', 'share-member-picker', 'share-notify', 'share-transfer', 'share-archive']) expect(ids).toContain(id)
  expect(page.place.text).toContain('Disabled')
  expect(page.place.all().some(node => props(node)?.['aria-label'] === 'Remove member@example.com')).toBe(true)
})

test('initial render uses a neutral loading subtitle', () => {
  const html = renderToStaticMarkup(createElement(SharePanel, {
    name: 'bench', currentUserId: 'owner', onClose: () => {}, onChanged: () => {}, onArchived: () => {}, onLeft: () => {},
  }))
  expect(html).toContain('Manage access to bench.')
  expect(html).toContain('Loading sharing')
  expect(html).not.toContain('Owned by you')
})

test('owner shares, changes role, and removes a member through real actions', async () => {
  const { page, fetchMock, onChanged } = await mountShare()
  const picker = page.place.all().find(node => props(node)?.id === 'share-member-picker')!
  await act(async () => picker.handlers.onChange({ target: { value: 'new@example.com' } }))
  await act(async () => page.place.all().find(node => props(node)?.id === 'share-form')!.handlers.onSubmit({ preventDefault() {} }))
  await waitFor(() => page.place.text.includes('Email notification queued.'))
  expect(fetchMock).toHaveBeenCalledWith('/api/projects/bench/members', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ email: 'new@example.com', role: 'viewer', notify: true }),
  }))
  expect(page.place.text).toContain('Email notification queued.')
  await act(async () => page.place.all().find(node => props(node)?.['aria-label'] === 'Access for member@example.com')!.handlers.onChange({ target: { value: 'editor' } }))
  await waitFor(() => onChanged.mock.calls.length >= 2)
  expect(fetchMock).toHaveBeenCalledWith('/api/projects/bench/members', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ email: 'member@example.com', role: 'editor', notify: false }),
  }))
  await act(async () => page.press('Remove'))
  await waitFor(() => page.place.text.includes('member@example.com loses access.'))
  expect(page.place.text).toContain('member@example.com loses access.')
  await act(async () => page.press('Confirm remove'))
  await waitFor(() => onChanged.mock.calls.length >= 3)
  expect(fetchMock).toHaveBeenCalledWith('/api/projects/bench/members/member', expect.objectContaining({ method: 'DELETE' }))
  expect(onChanged).toHaveBeenCalledTimes(3)
})

test('workspace summaries hide private member details and owner controls', async () => {
  const { page } = await mountShare({ ...data, role: 'viewer', direct_role: 'viewer', access_source: 'direct', general_access: 'viewer' }, 'viewer', 'workspace')
  expect(page.place.text).toContain('through access for all Trace members')
  expect(page.place.text).toContain('Only the owner can see or change the member list.')
  expect(page.place.text).not.toContain('member@example.com')
  expect(page.place.all().some(node => props(node)?.id === 'share-form')).toBe(false)
})

test('workspace-only access hides owner email and leave action', async () => {
  const { page } = await mountShare({ ...data, role: 'viewer', access_source: 'workspace', general_access: 'viewer' })
  expect(page.place.text).toContain('Only the owner can see or change the member list.')
  expect(page.place.text).not.toContain('owner@example.com')
  expect(page.place.text).not.toContain('member@example.com')
  expect(page.place.text).not.toContain('Leave')
})

test('a failed refresh retains sharing data and offers retry', async () => {
  const { page } = await mountShare()
  vi.stubGlobal('fetch', vi.fn(async (_path: string, init: RequestInit) => init.method === 'GET'
    ? { ok: false, status: 503, statusText: 'Offline', json: async () => ({ detail: 'Offline' }) }
    : { ok: true, json: async () => ({}) }))
  await act(async () => page.place.all().find(node => props(node)?.['aria-label'] === 'Access for member@example.com')!.handlers.onChange({ target: { value: 'editor' } }))
  await waitFor(() => page.place.text.includes('Offline'))
  expect(page.place.text).toContain('Offline')
  expect(page.place.text).toContain('Retry')
  expect(page.place.text).toContain('member@example.com')
})

test('notification control is absent when notifications are unavailable', async () => {
  const { page } = await mountShare({ ...data, notifications_available: false })
  expect(page.place.all().some(node => props(node)?.id === 'share-notify')).toBe(false)
})

test('summary role immediately removes stale owner controls', async () => {
  const { page } = await mountShare(data, 'editor')
  const ids = page.place.all().map(node => props(node)?.id)
  expect(ids).not.toContain('share-form')
  expect(ids).not.toContain('share-transfer')
  expect(ids).not.toContain('share-access-level')
})

test.each(['private', 'viewer'] as const)('direct collaborator can leave with %s access', async general_access => {
  const { page } = await mountShare({ ...data, role: 'viewer', direct_role: 'viewer', access_source: 'direct', general_access })
  expect(page.place.all().some(node => props(node)?.['aria-label'] === 'Leave bench')).toBe(true)
  expect(page.place.all().some(node => props(node)?.id === 'share-form')).toBe(false)
})

test.each(['viewer', 'editor'] as const)('removal explains retained workspace %s access', async general_access => {
  const { page } = await mountShare({ ...data, general_access })
  await act(async () => page.press('Remove'))
  await waitFor(() => page.place.text.includes('They will still have'))
  expect(page.place.text).toContain(`They will still have ${general_access === 'editor' ? 'edit' : 'view'} access because all Trace members have it.`)
})

test('sharing errors explain constraints', () => {
  expect(friendlyShareError('User not found')).toContain('No active Trace account')
  expect(friendlyShareError('Owner cannot be a member')).toBe('You already own this project.')
  for (const message of ['New owner must already be a project member', 'Owner cannot leave project', 'No direct membership to leave', 'You already own this project']) expect(friendlyShareError(message)).not.toBe(message)
  expect(friendlyShareError('Other error')).toBe('Other error')
})

test('archived page offers a restore action', () => {
  const html = renderToStaticMarkup(createElement(ArchivedPanel, { name: 'bench', onClose: () => {}, onRestored: () => {} }))
  expect(html).toContain('id="share-archived-state"')
  expect(html).toContain('bench is archived')
  expect(html).toContain('Restore')
})
