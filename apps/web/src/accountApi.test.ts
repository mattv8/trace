import { afterEach, expect, test, vi } from 'vitest'
import { request, startGithub, unlinkGithub, removeGithubPassword, setGithubPassword } from './accountApi'

afterEach(() => vi.unstubAllGlobals())

test('GitHub operations send the expected intent and password payloads', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{"url":"https://github.com/login"}')))
  vi.stubGlobal('fetch', fetcher)
  await startGithub('login', { authorize: 'client_id=test' })
  await startGithub('link', { password: 'current' })
  await startGithub('verify')
  await unlinkGithub('current')
  await removeGithubPassword('current')
  await setGithubPassword('new-password')
  expect(fetcher.mock.calls.map(([path, options]) => [path, JSON.parse(options.body)])).toEqual([
    ['/api/auth/github/start', { intent: 'login', authorize: 'client_id=test' }],
    ['/api/auth/github/start', { intent: 'link', password: 'current' }],
    ['/api/auth/github/start', { intent: 'verify' }],
    ['/api/auth/github/unlink', { password: 'current' }],
    ['/api/auth/github/remove-password', { password: 'current' }],
    ['/api/auth/github/set-password', { password: 'new-password' }],
  ])
})

test('sends cookie mutations with the CSRF header and JSON body', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{"ok":true}'))
  vi.stubGlobal('fetch', fetcher)
  expect(await request('/api/auth/login', 'POST', { email: 'a@example.com', password: 'secret' })).toEqual({ ok: true })
  expect(fetcher).toHaveBeenCalledWith('/api/auth/login', expect.objectContaining({
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-Trace-Request': '1' },
    body: '{"email":"a@example.com","password":"secret"}',
  }))
})

test('surfaces server detail and broadcasts expired authentication', async () => {
  const target = new EventTarget()
  const listener = vi.fn()
  target.addEventListener('trace:unauthorized', listener)
  vi.stubGlobal('window', target)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"detail":"Session expired"}', { status: 401 })))
  await expect(request('/api/auth/sessions')).rejects.toThrow('Session expired')
  expect(listener).toHaveBeenCalledOnce()
})

test('does not broadcast a failed public authentication request', async () => {
  const target = new EventTarget()
  const listener = vi.fn()
  target.addEventListener('trace:unauthorized', listener)
  vi.stubGlobal('window', target)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"detail":"Invalid credentials"}', { status: 401 })))
  await expect(request('/api/auth/login', 'POST', {})).rejects.toThrow('Invalid credentials')
  expect(listener).not.toHaveBeenCalled()
})

test('a failed GitHub login does not broadcast session expiration', async () => {
  const target = new EventTarget()
  const listener = vi.fn()
  target.addEventListener('trace:unauthorized', listener)
  vi.stubGlobal('window', target)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"detail":"Unavailable"}', { status: 401 })))
  await expect(startGithub('login')).rejects.toThrow('Unavailable')
  expect(listener).not.toHaveBeenCalled()
})

test('does not broadcast unauthorized for password recovery', async () => {
  const target = new EventTarget()
  const listener = vi.fn()
  target.addEventListener('trace:unauthorized', listener)
  vi.stubGlobal('window', target)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"detail":"Unavailable"}', { status: 401 })))
  await expect(request('/api/auth/forgot-password', 'POST', { email: 'a@example.com' })).rejects.toThrow('Unavailable')
  expect(listener).not.toHaveBeenCalled()
})

test('exposes reset rejection classification without changing its message', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"detail":"Link unavailable"}', {
    status: 400, headers: { 'X-Trace-Reset-Status': 'expired' },
  })))
  await expect(request('/api/auth/reset', 'POST', {})).rejects.toMatchObject({
    message: 'Link unavailable', resetStatus: 'expired',
  })
})

test('ignores reset classification on non-reset errors and non-400 responses', async () => {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(() => Promise.resolve(new Response('{}', {
    status: 500, headers: { 'X-Trace-Reset-Status': 'invalid' },
  }))))
  await expect(request('/api/auth/reset', 'POST', {})).rejects.toMatchObject({ resetStatus: null })
})
