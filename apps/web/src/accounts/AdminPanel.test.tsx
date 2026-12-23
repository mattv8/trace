import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { AdminPanel, formatBytes, formatDuration, invitationState } from './AdminPanel'
import { AccountPanel } from './AccountPanel'
import { SharePanel } from './SharePanel'
import { AdminActivity } from './AdminActivity'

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
