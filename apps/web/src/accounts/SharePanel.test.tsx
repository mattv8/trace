import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test, vi } from 'vitest'
import { friendlyShareError, SharePanel } from './SharePanel'
import { ArchivedPanel } from './ArchivedPanel'
import { ConfirmAction, useResource } from './shared'

vi.mock('./shared', async importOriginal => {
  const actual = await importOriginal<typeof import('./shared')>()
  return { ...actual, ConfirmAction: vi.fn(actual.ConfirmAction), useResource: vi.fn(actual.useResource) }
})

const owner = { user_id: 'owner', email: 'owner@example.com', display_name: 'Owner', role: 'owner' as const }
const member = { user_id: 'member', email: 'member@example.com', display_name: 'Member', role: 'viewer' as const, status: 'disabled' as const }
const data = { name: 'bench', role: 'owner' as const, direct_role: null, access_source: 'owner' as const, general_access: 'private' as const, owner, members: [owner, member], notifications_available: true }
const renderShare = (listRole?: 'owner' | 'editor' | 'viewer', listAccessSource?: 'owner' | 'direct' | 'workspace') => renderToStaticMarkup(createElement(SharePanel, { name: 'bench', currentUserId: 'owner', listRole, listAccessSource, onClose: () => {}, onChanged: () => {}, onArchived: () => {}, onLeft: () => {} }))
function withData(value: unknown) { vi.mocked(useResource).mockReturnValueOnce({ data: value, error: null, loading: false, reload: () => {} }) }

test('loading uses neutral subtitle', () => {
  const html = renderShare()
  expect(html).toMatch(/^<section\b[^>]*id="share-panel"/)
  expect(html).toContain('Manage access to bench.')
  expect(html).toContain('Loading sharing')
  expect(html).not.toContain('Owned by you')
})
test('owner can manage access, members, transfer and archive', () => {
  withData(data)
  const html = renderShare()
  for (const id of ['share-access', 'share-access-level', 'share-members', 'share-form', 'share-member-picker', 'share-notify', 'share-transfer', 'share-transfer-open', 'share-archive']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('aria-autocomplete="list"')
  expect(html).toContain('<label for="share-member-picker">Name or email</label>')
  expect(html).not.toContain('aria-controls="share-member-options"')
  expect(html).toContain('aria-label="Access for member@example.com"')
  expect(html).toContain('aria-label="Remove member@example.com"')
  expect(html).toContain('Disabled')
  expect(html).not.toContain('id="share-transfer-form"')
})
test('notification checkbox is omitted when unavailable', () => {
  withData({ ...data, notifications_available: false })
  expect(renderShare()).not.toContain('id="share-notify"')
})
test.each(['private', 'viewer'] as const)('direct collaborator can leave with %s access', general_access => {
  withData({ ...data, role: 'viewer', direct_role: 'viewer', access_source: 'direct', general_access })
  const html = renderShare()
  expect(html).toContain('id="share-copy-link"')
  expect(html).toContain('aria-label="Leave bench"')
  expect(html).not.toContain('id="share-access-level"')
  expect(html).not.toContain('id="share-form"')
  expect(html).not.toContain('id="share-transfer"')
  expect(html).not.toContain('id="share-archive"')
})
test('workspace access hides member details and leave action', () => {
  withData({ ...data, owner: { display_name: 'Owner' }, role: 'viewer', access_source: 'workspace', general_access: 'viewer' })
  const html = renderShare()
  expect(html).toContain('Only the owner can see or change the member list.')
  expect(html).not.toContain('member@example.com')
  expect(html).not.toContain('owner@example.com')
  expect(html).not.toContain('Leave bench')
  expect(html).toContain('data-member-id="owner"')
})
test('workspace summary hides stale direct member details after refresh failure', () => {
  vi.mocked(useResource).mockReturnValueOnce({ data: { ...data, role: 'viewer', direct_role: 'viewer', access_source: 'direct', general_access: 'viewer' }, error: 'Offline', loading: false, reload: () => {} })
  const html = renderShare('viewer', 'workspace')
  expect(html).toContain('Offline')
  expect(html).toContain('through access for all Trace members')
  expect(html).toContain('Only the owner can see or change the member list.')
  expect(html).not.toContain('member@example.com')
  expect(html).not.toContain('owner@example.com')
  expect(html).not.toContain('Leave bench')
})
test('refresh errors retain sharing data and show retry', () => {
  vi.mocked(useResource).mockReturnValueOnce({ data, error: 'Offline', loading: false, reload: () => {} })
  const html = renderShare()
  expect(html).toContain('Offline')
  expect(html).toContain('Retry')
  expect(html).toContain('id="share-members"')
})
test('summary role immediately removes stale owner controls', () => {
  withData(data)
  const html = renderShare('editor')
  expect(html).not.toContain('id="share-access-level"')
  expect(html).not.toContain('id="share-transfer"')
  expect(html).not.toContain('id="share-form"')
})
test.each(['viewer', 'editor'] as const)('workspace %s access hides owner-only empty hint', general_access => {
  withData({ ...data, general_access, members: [owner] })
  expect(renderShare()).not.toContain('Only you have access.')
})
test.each(['viewer', 'editor'] as const)('removal explains retained workspace %s access', general_access => {
  vi.mocked(ConfirmAction).mockClear()
  withData({ ...data, general_access })
  renderShare()
  const remove = vi.mocked(ConfirmAction).mock.calls.find(([props]) => props.label === 'Remove')
  expect(remove?.[0].consequence).toBe(`Removes direct access for member@example.com. They will still have ${general_access === 'editor' ? 'edit' : 'view'} access because all Trace members have it.`)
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
