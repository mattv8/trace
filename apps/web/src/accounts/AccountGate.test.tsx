import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, test, vi } from 'vitest'
import { createTestPage } from '../reactTestPage'
import { AccountGate, githubCallbackState, githubAccountReturn, signInSubtitle } from './AccountGate'
import { waitFor } from './waitForTest'

let root: Root | undefined
afterEach(async () => {
  await act(async () => root?.unmount())
  root = undefined
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

async function mountGate(hash = '') {
  const page = createTestPage()
  Object.assign(page.globals.window, { location: { hash, search: '', pathname: '/', origin: 'https://trace.test', href: `https://trace.test/${hash}` } })
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('history', { replaceState: vi.fn() })
  root = createRoot(page.place as unknown as Element)
  await act(async () => root!.render(createElement(AccountGate, { children: user => createElement('p', null, `Welcome ${user?.email}`) })))
  await waitFor(() => page.place.all().some(node => node.nodeName === 'FORM'))
  return page
}

function submitValues(page: ReturnType<typeof createTestPage>, values: Record<string, string>) {
  vi.stubGlobal('FormData', class { get(key: string) { return values[key] ?? null } })
  page.place.all().find(node => node.nodeName === 'FORM')!.handlers.onSubmit({ preventDefault() {}, currentTarget: {} })
}

test('recognizes only known unauthenticated callback states', () => {
  expect(githubCallbackState('?github=waiting')).toBe('waiting')
  expect(githubCallbackState('?github=rejected')).toBe('rejected')
  expect(githubCallbackState('?github=conflict')).toBe('conflict')
  expect(githubCallbackState('?github=error')).toBe('error')
  expect(githubCallbackState('?github=verified')).toBeNull()
  expect(githubCallbackState('?github=anything')).toBeNull()
})

test('authenticated account callbacks open Account, including failures', () => {
  expect(githubAccountReturn('?github=linked')).toBe(true)
  expect(githubAccountReturn('?github=verified')).toBe(true)
  expect(githubAccountReturn('?github=conflict')).toBe(true)
  expect(githubAccountReturn('?github=error')).toBe(true)
  expect(githubAccountReturn('?github=waiting')).toBe(false)
  expect(githubAccountReturn('')).toBe(false)
})

test('sign-in copy describes administrator approval only when GitHub is enabled', () => {
  expect(signInSubtitle(true)).toContain('New accounts need administrator approval.')
  expect(signInSubtitle(false)).toContain('Accounts are invitation only.')
})

test('sign-in submits credentials and renders server errors', async () => {
  const fetchMock = vi.fn(async (path: string) => path === '/api/auth/me'
    ? { ok: true, json: async () => ({ mode: 'accounts', user: null }) }
    : { ok: false, status: 401, json: async () => ({ detail: 'Invalid credentials' }) })
  vi.stubGlobal('fetch', fetchMock)
  const page = await mountGate()
  await act(async () => submitValues(page, { email: 'alice@example.com', password: 'wrong' }))
  await waitFor(() => page.place.text.includes('Invalid credentials'))
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/login', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ email: 'alice@example.com', password: 'wrong' }),
  }))
  expect(page.place.text).toContain('Invalid credentials')
})

test('invitation submits account details and returns to the signed-in app', async () => {
  let accepted = false
  const fetchMock = vi.fn(async (path: string) => {
    if (path === '/api/auth/accept') accepted = true
    return { ok: true, json: async () => path === '/api/auth/me'
      ? { mode: 'accounts', user: accepted ? { email: 'alice@example.com' } : null } : {} }
  })
  vi.stubGlobal('fetch', fetchMock)
  const page = await mountGate('#/invite/token-1')
  expect(page.place.text).toContain('Accept invitation')
  await act(async () => submitValues(page, { display_name: ' Alice ', password: 'long-password-123' }))
  await waitFor(() => page.place.text.includes('Welcome alice@example.com'))
  expect(fetchMock).toHaveBeenCalledWith('/api/auth/accept', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ token: 'token-1', display_name: 'Alice', password: 'long-password-123' }),
  }))
  expect(page.place.text).toContain('Welcome alice@example.com')
})
