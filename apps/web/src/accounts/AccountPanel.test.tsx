import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { AccountPanel, PasswordPanel } from './AccountPanel'
import { SignInMethods, verificationIsFresh } from './SignInMethods'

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
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })

test.each(['conflict', 'error'])('shows an alert for authenticated GitHub %s callbacks', result => {
  vi.stubGlobal('window', { location: { search: `?github=${result}` } })
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, user: { github_login: null, has_password: true } }
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  const panel = html.split('id="account-signin-methods"')[1].split('</section>')[0]
  expect(panel).toContain('role="alert"')
  expect(panel).toContain('id="account-github-error"')
})

test('linked callback announces success within sign-in methods', () => {
  vi.stubGlobal('window', { location: { search: '?github=linked' } })
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, user: { github_login: 'octocat', has_password: true } }
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  const panel = html.split('id="account-signin-methods"')[1].split('</section>')[0]
  expect(panel).toContain('role="status"')
})

test('verification expires at ten minutes and never accepts future timestamps', () => {
  expect(verificationIsFresh(1000, 1000)).toBe(true)
  expect(verificationIsFresh(1000, 600999)).toBe(true)
  expect(verificationIsFresh(1000, 601000)).toBe(false)
  expect(verificationIsFresh(1000, 999)).toBe(false)
  expect(verificationIsFresh(null, 1000)).toBe(false)
})

test('verified callback opens password entry only while verification is fresh', () => {
  vi.spyOn(Date, 'now').mockReturnValue(1000)
  const render = (verifiedAt: number | null) => renderToStaticMarkup(createElement(SignInMethods, { login: 'octocat', hasPassword: false, verifiedAt, onChanged: () => {} }))
  expect(render(1000)).toContain('id="signin-method-password"')
  expect(render(-600000)).not.toContain('id="signin-method-password"')
  vi.restoreAllMocks()
})

test('verified callback requires a fresh server deadline before password entry', () => {
  vi.stubGlobal('window', { location: { search: '?github=verified' } })
  vi.spyOn(Date, 'now').mockReturnValue(1_000_000)
  const render = (deadline?: number, serverTime?: number) => {
    mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, github_verified_until: deadline, server_time: serverTime, user: { github_login: 'octocat', has_password: false } }
    return renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  }
  expect(render()).not.toContain('id="signin-method-password"')
  expect(render()).toContain('id="signin-method-verify"')
  expect(render(501)).toContain('id="signin-method-verify"')
  expect(render(500, 500)).toContain('id="signin-method-verify"')
  expect(render(499, 500)).not.toContain('id="signin-method-password"')
  expect(render(500.5, 500)).not.toContain('id="signin-method-password"')
  expect(render(501, 500)).toContain('id="signin-method-password"')
  vi.restoreAllMocks()
})

test('account shows its sections and keeps password folded by default', () => {
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  for (const id of ['account-panel', 'account-grants', 'account-sessions', 'account-password', 'account-archived']) expect(html).toContain(`id="${id}"`)
  expect(html).toContain('Signed in as a@example.com')
  expect(html).toContain('Changing it signs you out everywhere and disconnects your MCP clients.')
  expect(html).not.toContain('id="account-password-form"')
  expect(html).not.toMatch(/token/i)
  expect(html).not.toMatch(/role="(menu|menuitem)"/)
})

test('passwordless accounts do not offer the change-password panel', () => {
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, user: { github_login: 'octocat', has_password: false } }
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  expect(html).not.toContain('id="account-password"')
  expect(html).toContain('@octocat')
  expect(html).toContain('Set password')
})

test('GitHub actions follow provider and linked identity state', () => {
  const render = () => renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: false, user: { github_login: null, has_password: true } }
  expect(render()).not.toContain('id="account-signin-methods"')
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, user: { github_login: null, has_password: true } }
  expect(render()).toContain('Link GitHub account')
  expect(render()).not.toContain('Unlink GitHub account')
  mockState.resources['/api/auth/me'] = { mode: 'accounts', github_enabled: true, user: { github_login: 'octocat', has_password: true } }
  expect(render()).toContain('Unlink GitHub account')
  expect(render()).toContain('Switch to GitHub only')
  expect(render()).not.toContain('Link GitHub account')
})

test('open password form retains its hooks and constraints', () => {
  const html = renderToStaticMarkup(createElement(PasswordPanel, { initialOpen: true }))
  expect(html).toContain('id="account-password-form"')
  expect(html).toContain('id="account-password-hint"')
  expect(html).toContain('Use 12 to 256 characters. This signs you out of every browser and disconnects your MCP clients.')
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
    '/api/auth/sessions': [{ id: 's', created_at: 1, last_seen_at: 1, current: false }],
    '/api/archived-projects': [{ name: 'old', archived_at: 1 }],
  }
  const render = () => renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  const html = render()
  expect(html).toContain('aria-label="Disconnect Client"')
  expect(html).toContain('aria-label="Sign out other browser"')
  expect(html).toContain('aria-label="Restore old"')
  mockState.resources['/api/auth/grants'] = []
  mockState.resources['/api/archived-projects'] = []
  const empty = render()
  expect(empty).toContain('class="empty-state" data-inline="true">No connected MCP clients.')
  expect(empty).toContain('class="empty-state" data-inline="true">No archived projects.')
})

test('account columns keep their panels in order', () => {
  mockState.resources['/api/auth/me'] = { github_enabled: true, user: { has_password: true } }
  const html = renderToStaticMarkup(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} }))
  const left = html.split('id="account-access-column"')[1].split('id="account-security-column"')[0]
  const right = html.split('id="account-security-column"')[1]
  expect(left.indexOf('id="account-grants"')).toBeLessThan(left.indexOf('id="account-sessions"'))
  expect(left).not.toContain('id="account-password"')
  expect(right.indexOf('id="account-signin-methods"')).toBeLessThan(right.indexOf('id="account-password"'))
  expect(right.indexOf('id="account-password"')).toBeLessThan(right.indexOf('id="account-archived"'))
})
