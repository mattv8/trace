import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { expect, test } from 'vitest'
import { AccountPanel, AdminPanel, SharePanel, formatBytes, formatDuration, invitationState } from './Panels.tsx'

const renderAccount = () => renderToStaticMarkup(createElement(AccountPanel, { onClose: () => {} }))
const renderAdmin = () => renderToStaticMarkup(createElement(AdminPanel, { onClose: () => {} }))
const renderShare = () => renderToStaticMarkup(createElement(SharePanel, { name: 'bench', onClose: () => {}, onChanged: () => {} }))

test('account panel exposes password, browser session and token sections with loading states', () => {
  const html = renderAccount()
  for (const id of ['account-panel', 'account-password', 'account-password-form', 'account-sessions', 'account-tokens', 'account-token-form']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('<h2 class="page-title"')
  expect(html).toContain('Loading sessions')
  expect(html).toContain('Loading API tokens')
  expect(html).toContain('type="password"')
  expect(html).toContain('minLength="12"')
  expect(html).toContain('maxLength="256"')
  expect(html).toContain('id="account-password-hint"')
  expect(html).toContain('Sign-in is required again')
  expect(html).toContain('class="field-label"')
  expect(html).toContain('id="account-grants"')
  expect(html).toContain('Loading connected clients')
  expect(html).not.toMatch(/role="(menu|menuitem)"/)
})

test('admin panel exposes member, invitation, usage and activity sections', () => {
  const html = renderAdmin()
  for (const id of ['admin-panel', 'admin-users', 'admin-invitations', 'admin-invite-form', 'admin-usage', 'admin-audit']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Loading members')
  expect(html).toContain('Loading usage')
  expect(html).toContain('Loading activity')
  expect(html).toContain('class="field-label"')
  expect(html).not.toMatch(/role="(menu|menuitem)"/)
})

test('share panel names the project and loads its members', () => {
  const html = renderShare()
  for (const id of ['share-panel', 'share-members', 'share-invite', 'share-form', 'share-archive']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Share bench')
  expect(html).toContain('Loading members')
  expect(html).toContain('Archive project')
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
