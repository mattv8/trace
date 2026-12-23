import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { beforeEach, expect, test, vi } from 'vitest'
import { AccountPanel, PasswordPanel, tokenExpiryState } from './AccountPanel'

const mockState = vi.hoisted(() => ({
  error: null as string | null,
  resources: {} as Record<string, unknown>,
}))

vi.mock('./shared', async importOriginal => {
  const shared = await importOriginal<typeof import('./shared')>()
  return {
    ...shared,
    useAction: () => ({ busy: false, error: mockState.error, setError: () => {}, run: async () => undefined }),
    useResource: (path: string) => ({ data: mockState.resources[path] ?? null, error: null, loading: false, reload: () => {} }),
  }
})

beforeEach(() => {
  mockState.error = null
  mockState.resources = {}
})

test('account shows its sections and keeps password folded by default', () => {
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  for (const id of ['account-panel', 'account-grants', 'account-tokens', 'account-token-form', 'account-sessions', 'account-password', 'account-archived']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Signed in as a@example.com')
  expect(html).toContain('Changing it also revokes your tokens and MCP clients.')
  expect(html).not.toContain('id="account-password-form"')
  expect(html).toContain('maxLength="256"')
  expect(html).not.toMatch(/role="(menu|menuitem)"/)
})

test('open password form retains its hooks and constraints', () => {
  const html = renderToStaticMarkup(createElement(PasswordPanel, { initialOpen: true }))
  expect(html).toContain('id="account-password-form"')
  expect(html).toContain('id="account-password-hint"')
  expect(html).toContain('minLength="12"')
  expect(html).toContain('maxLength="256"')
  expect(html).toContain('Current password')
  expect(html).toContain('Cancel')
})

test('only the exact incorrect-password error is shown under the field', () => {
  mockState.error = 'Current password is incorrect'
  const html = renderToStaticMarkup(createElement(PasswordPanel, { initialOpen: true }))
  expect(html).toContain('aria-invalid="true"')
  expect(html).toContain('aria-describedby="account-password-error-field"')
  expect(html).toContain('Current password is incorrect.</span>')
  expect(html).not.toContain('role="alert"')

  mockState.error = 'Current password is incorrect elsewhere'
  const other = renderToStaticMarkup(createElement(PasswordPanel, { initialOpen: true }))
  expect(other).toContain('role="alert"')
  expect(other).not.toContain('aria-invalid="true"')
})

test('record actions name their subjects and empty states use the primitive', () => {
  mockState.resources = {
    '/api/auth/grants': [{ id: 'g', client_name: 'Client', created_at: 1 }],
    '/api/auth/tokens': [{ id: 't', name: 'Build', token_prefix: 'abc', last_used_at: null, expires_at: null }],
    '/api/auth/sessions': [{ id: 's', created_at: 1, last_seen_at: 1, current: false }],
    '/api/archived-projects': [{ name: 'old', archived_at: 1 }],
  }
  const render = () => renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  const html = render()
  expect(html).toContain('aria-label="Disconnect Client"')
  expect(html).toContain('aria-label="Revoke Build"')
  expect(html).toContain('aria-label="Sign out other browser"')
  expect(html).toContain('aria-label="Restore old"')
  mockState.resources['/api/auth/grants'] = []
  mockState.resources['/api/archived-projects'] = []
  const empty = render()
  expect(empty).toContain('class="empty-state" data-inline="true">No connected MCP clients.')
  expect(empty).toContain('class="empty-state" data-inline="true">No archived projects.')
})

test('token expiry state includes exact boundaries', () => {
  const now = 1_000_000
  const thirtyDays = 30 * 24 * 60 * 60
  expect(tokenExpiryState(null, now)).toBe('none')
  expect(tokenExpiryState(now, now)).toBe('expired')
  expect(tokenExpiryState(now - 1, now)).toBe('expired')
  expect(tokenExpiryState(now + thirtyDays, now)).toBe('soon')
  expect(tokenExpiryState(now + thirtyDays + 1, now)).toBe('none')
})
