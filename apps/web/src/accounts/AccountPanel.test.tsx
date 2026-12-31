import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { AccountPanel, PasswordPanel } from './AccountPanel'
import { SignInMethods, verificationIsFresh } from './SignInMethods'
import { waitFor } from './waitForTest'

let root: Root | undefined
afterEach(async () => {
  await act(async () => root?.unmount())
  root = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountAccount(resources: Record<string, unknown> = {}, search = '') {
  const page = createTestPage()
  const dispatchEvent = vi.fn()
  Object.assign(page.globals.window, { location: { search, href: `https://trace.test/${search}` }, history: { replaceState: vi.fn() }, dispatchEvent })
  Object.assign(page.globals.document, { getElementById: () => null, removeEventListener: () => {} })
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  const defaults: Record<string, unknown> = {
    '/api/auth/me': { github_enabled: false, user: { has_password: true } },
    '/api/auth/sessions': [{ id: 's', created_at: 1, last_seen_at: 1, current: true }],
    '/api/auth/grants': [{ id: 'g', client_name: 'Client', created_at: 1 }],
    '/api/archived-projects': [],
    '/api/account/firmware-storage': { used_bytes: 0, reserved_bytes: 0, available_bytes: 0, limit_bytes: 0, records: [] },
    ...resources,
  }
  const fetchMock = vi.fn(async (path: string, init: RequestInit) => ({
    ok: true, json: async () => init.method === 'GET' ? defaults[path] : {},
  }))
  vi.stubGlobal('fetch', fetchMock)
  root = createRoot(page.place as unknown as Element)
  await act(async () => root!.render(createElement(AccountPanel, { email: 'a@example.com', onClose: () => {}, onProjectRestored: () => {} })))
  await waitFor(() => page.place.text.includes('Client') && !page.place.text.includes('Loading'))
  return { page, fetchMock, dispatchEvent }
}

function props(node: { handlers: unknown }): Record<string, unknown> {
  return node.handlers as Record<string, unknown>
}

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
})

test('open password form retains its hooks and constraints', () => {
  const html = renderToStaticMarkup(createElement(PasswordPanel, { initialOpen: true }))
  expect(html).toContain('id="account-password-form"')
  expect(html).toContain('id="account-password-hint"')
  expect(html).toContain('minLength="12"')
  expect(html).toContain('maxLength="256"')
  expect(html).toContain('Current password')
})

test('sign out and disconnect a connected client use real actions', async () => {
  const { page, fetchMock, dispatchEvent } = await mountAccount()
  expect(page.place.text).toContain('Signed in as a@example.com')
  await act(async () => page.press('Disconnect'))
  await waitFor(() => page.place.text.includes('Confirm disconnect'))
  await act(async () => page.press('Confirm disconnect'))
  await waitFor(() => fetchMock.mock.calls.some(([path, init]) => path === '/api/auth/grants/g' && init.method === 'DELETE'))
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/grants/g', expect.objectContaining({ method: 'DELETE' }))
  await act(async () => page.press('Sign out'))
  await waitFor(() => dispatchEvent.mock.calls.length > 0)
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/logout', expect.objectContaining({ method: 'POST' }))
  expect(dispatchEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'trace:unauthorized' }))
})

test('password change submits both passwords and signs out', async () => {
  const { page, fetchMock, dispatchEvent } = await mountAccount()
  await act(async () => page.press('Change password'))
  await waitFor(() => page.place.all().some(node => props(node)?.id === 'account-password-form'))
  const inputs = page.place.all().filter(node => node.nodeName === 'INPUT' && props(node)?.type === 'password')
  await act(async () => inputs[0].handlers.onChange({ target: { value: 'old-password' } }))
  await act(async () => inputs[1].handlers.onChange({ target: { value: 'new-password-123' } }))
  await act(async () => page.place.all().find(node => props(node)?.id === 'account-password-form')!.handlers.onSubmit({ preventDefault() {} }))
  await waitFor(() => dispatchEvent.mock.calls.length > 0)
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/password', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ current_password: 'old-password', password: 'new-password-123' }),
  }))
  expect(dispatchEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'trace:unauthorized' }))
})

test('passwordless GitHub accounts do not offer change password', async () => {
  const { page } = await mountAccount({ '/api/auth/me': { github_enabled: true, user: { github_login: 'octocat', has_password: false } } })
  expect(page.place.text).toContain('@octocat')
  expect(page.place.text).toContain('Set password')
  expect(page.place.all().some(node => props(node)?.id === 'account-password')).toBe(false)
})

test.each([
  [false, null, false, false],
  [true, null, true, false],
  [true, 'octocat', false, true],
] as const)('GitHub controls follow provider and identity state', async (enabled, login, canLink, canUnlink) => {
  const { page } = await mountAccount({ '/api/auth/me': { github_enabled: enabled, user: { github_login: login, has_password: true } } })
  expect(page.place.text.includes('Link GitHub account')).toBe(canLink)
  expect(page.place.text.includes('Unlink GitHub account')).toBe(canUnlink)
  expect(page.place.all().some(node => props(node)?.id === 'account-signin-methods')).toBe(enabled)
})

test.each(['conflict', 'error', 'linked'])('authenticated GitHub %s callback is announced', async result => {
  const { page } = await mountAccount({ '/api/auth/me': { github_enabled: true, user: { github_login: result === 'linked' ? 'octocat' : null, has_password: true } } }, `?github=${result}`)
  const node = page.place.all().find(item => result === 'linked'
    ? props(item)?.role === 'status' && item.text.includes('GitHub account linked.')
    : props(item)?.id === 'account-github-error')
  expect(node).toBeDefined()
  expect(props(node!)?.role).toBe(result === 'linked' ? 'status' : 'alert')
})

test.each([
  [undefined, undefined, false],
  [501, undefined, false],
  [500, 500, false],
  [499, 500, false],
  [500.5, 500, false],
  [501, 500, true],
] as const)('verified callback with deadline %s and server time %s requires fresh verification', async (deadline, serverTime, fresh) => {
  const { page } = await mountAccount({ '/api/auth/me': {
    github_enabled: true, github_verified_until: deadline, server_time: serverTime,
    user: { github_login: 'octocat', has_password: false },
  } }, '?github=verified')
  const ids = page.place.all().map(node => props(node)?.id)
  expect(ids).toContain(fresh ? 'signin-method-password' : 'signin-method-verify')
})

test('incorrect current password is shown under the password field', async () => {
  const { page } = await mountAccount()
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 400, json: async () => ({ detail: 'Current password is incorrect' }) })))
  await act(async () => page.press('Change password'))
  await waitFor(() => page.place.all().some(node => props(node)?.id === 'account-password-form'))
  await act(async () => page.place.all().find(node => props(node)?.id === 'account-password-form')!.handlers.onSubmit({ preventDefault() {} }))
  await waitFor(() => page.place.text.includes('Current password is incorrect.'))
  expect(page.place.text).toContain('Current password is incorrect.')
  expect(page.place.all().some(node => props(node)?.['aria-invalid'] === true)).toBe(true)
})
