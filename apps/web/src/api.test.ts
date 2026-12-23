import { afterEach, expect, test, vi } from 'vitest'
import { createApi, ApiError, NetworkError, isUnreachable, projectFromHash, isProjectHomeHash, matchesComponent, currentFindings, groupFindings, viewerProject } from './api'
import type { Project } from './types'
import { pinTrace } from './labFirmware.fixtures.test-utils'

test('uses encoded chip routes and posts statements with mutation headers', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('secret')
  await api.firmwareChips('a/b', 'rev 1')
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/firmware/chips?revision=rev%201', expect.anything())
  await api.firmwareChipSuppliers('a/b', 'U/1', 'rev 1')
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/firmware/chips/U%2F1/suppliers?revision=rev%201', expect.objectContaining({
    method: 'POST', headers: expect.objectContaining({ 'X-Trace-Request': '1', Authorization: 'Bearer secret' }),
  }))
  const body = { expected: 'rev 1', statements: { U1: { reason: 'Relay.', source: 'https://example.org' } } }
  await api.firmwareDeclare('a/b', body)
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/firmware/declare', expect.objectContaining({
    method: 'POST', body: JSON.stringify(body), headers: expect.objectContaining({ 'X-Trace-Request': '1', Authorization: 'Bearer secret' }),
  }))
})

test('allows supplier lookups for read-only users', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{}'))
  vi.stubGlobal('fetch', fetcher)
  await createApi('', () => false).firmwareChipSuppliers('board', 'U1', 'rev')
  expect(fetcher).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ method: 'POST' }))
})

test('reads firmware evidence for the revision and keeps a null answer as null', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('null', { status: 200 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(createApi('secret').labFirmware('garage/controller', 'rev 1')).resolves.toBeNull()
  expect(fetcher).toHaveBeenCalledWith('/api/projects/garage%2Fcontroller/lab/firmware?revision=rev%201', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
})
test('rejects a firmware evidence response that is not the expected shape', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('{"revision":"r1"}', { status: 200 })))
  await expect(createApi('').labFirmware('board', 'r1')).rejects.toThrow('Unexpected firmware evidence response.')
})
test('reads one pin trace by digest and surfaces a missing file as a not-found error', async () => {
  const digest = 'b'.repeat(64)
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(pinTrace({ sha256: digest })), { status: 200 }))
    .mockResolvedValueOnce(new Response('Not found', { status: 404 }))
  vi.stubGlobal('fetch', fetcher)
  await expect(createApi('').labPinTrace('board', digest)).resolves.toMatchObject({ sha256: digest })
  expect(fetcher).toHaveBeenLastCalledWith(`/api/projects/board/lab/pin-traces/${digest}`, expect.anything())
  await expect(createApi('').labPinTrace('board', digest)).rejects.toMatchObject({ status: 404 } satisfies Partial<ApiError>)
})

test('reads a pin trace at the selected revision', async () => {
  const digest = 'b'.repeat(64)
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(pinTrace({ sha256: digest }))))
  vi.stubGlobal('fetch', fetcher)
  await expect(createApi('').labPinTrace('board', digest, 'rev 1')).resolves.toMatchObject({ sha256: digest })
  expect(fetcher).toHaveBeenCalledWith(`/api/projects/board/lab/pin-traces/${digest}?revision=rev%201`, expect.anything())
})

test('parses project deep links safely', () => {
  expect(projectFromHash('#/projects/led-circuit')).toBe('led-circuit')
  expect(projectFromHash('#/projects/a%20b')).toBe('a b')
  expect(projectFromHash('#/projects/%broken')).toBe('')
  expect(projectFromHash('#/projects/a/extra')).toBe('')
})

test('recognizes only project home hashes', () => {
  for (const hash of ['', '#/projects', '#/projects/']) expect(isProjectHomeHash(hash)).toBe(true)
  for (const hash of ['#/projects/a', '#/projects/%broken', '#/reset/token']) expect(isProjectHomeHash(hash)).toBe(false)
})

test('matches component net names', () => {
  expect(matchesComponent({ ref: 'R1', value: 'resistor', footprint: 'R', x: 0, y: 0, rotation: 0, pins: { '1': 'DOOR_LED' } }, 'door_led')).toBe(true)
})

test('uses findings only from current revision and preserves completed preview', () => {
  const project = { revision: 'r2', findings: [], jobs: [
    { id: 'new', revision: 'r2', kind: 'preview', status: 'running', files: ['pcb.svg'], findings: [] },
    { id: 'old', revision: 'r1', kind: 'checks', status: 'ready', files: [], findings: [{ code: 'OLD' }] },
    { id: 'ready', revision: 'r2', kind: 'preview', status: 'ready', files: ['pcb.svg'], findings: [{ code: 'CURRENT' }] },
  ] } as unknown as Project
  expect(currentFindings(project).map(item => item.code)).toEqual(['CURRENT'])
  expect(viewerProject(project).jobs.map(job => job.id)).toEqual(['old', 'ready'])
})

test('keeps failed previews with artifacts and excludes unfinished previews', () => {
  const project = { jobs: [
    { id: 'running', kind: 'preview', status: 'running', files: ['pcb.svg'] },
    { id: 'failed', kind: 'preview', status: 'failed', files: ['pcb.svg'] },
  ] } as unknown as Project
  expect(viewerProject(project).jobs.map(job => job.id)).toEqual(['failed'])
})

test('groups identical findings and orders errors first', () => {
  const warning = { severity: 'warning' as const, code: 'W', message: 'Warning' }
  const error = { severity: 'error' as const, code: 'E', message: 'Error', ref: 'R1' }
  expect(groupFindings([warning, error, error])).toEqual([{ finding: error, count: 2 }, { finding: warning, count: 1 }])
})

afterEach(() => vi.unstubAllGlobals())
test('loads onboarding details with bearer authentication', async () => {
  const payload = { mode: 'local', project_count: null }
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify(payload)))
  vi.stubGlobal('fetch', fetcher)
  expect(await createApi('secret').onboarding()).toEqual(payload)
  expect(fetcher).toHaveBeenCalledWith('/api/onboarding', expect.objectContaining({ headers: { Authorization: 'Bearer secret' } }))
})
test('encodes project and revision and sends bearer authentication', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ name: 'a/b' }), { status: 200 }))
  vi.stubGlobal('fetch', fetcher)
  await createApi('secret').project('a/b', 'rev 1')
  expect(fetcher).toHaveBeenCalledWith('/api/projects/a%2Fb/revisions/rev%201', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
})
test('sends a job request for the selected revision', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }))
  vi.stubGlobal('fetch', fetcher)
  await createApi('').startJob('board', 'r1', 'preview')
  expect(fetcher).toHaveBeenCalledWith('/api/projects/board/jobs', expect.objectContaining({ method: 'POST', body: JSON.stringify({ revision: 'r1', kind: 'preview' }) }))
})
test('surfaces unauthorized responses', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('Unauthorized', { status: 401 })))
  await expect(createApi('').projects()).rejects.toMatchObject({ status: 401 } satisfies Partial<ApiError>)
})
test('notifies the account gate on unauthorized responses', async () => {
  vi.stubGlobal('window', new EventTarget())
  const listener = vi.fn()
  window.addEventListener('trace:unauthorized', listener)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('Unauthorized', { status: 401 })))
  await expect(createApi('').projects()).rejects.toMatchObject({ status: 401 })
  expect(listener).toHaveBeenCalledOnce()
  window.removeEventListener('trace:unauthorized', listener)
})
test('blocks viewer job and lab submissions before fetch', async () => {
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => false)
  await expect(api.startJob('board', 'r1', 'preview')).rejects.toMatchObject({ status: 403 })
  await expect(api.labRun('board', 'r1', { voltage: 3.3 })).rejects.toMatchObject({ status: 403 })
  expect(fetcher).not.toHaveBeenCalled()
})
test('sends the request header on mutations', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{}'))
  vi.stubGlobal('fetch', fetcher)
  await createApi('').startJob('board', 'r1', 'preview')
  expect(fetcher).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ headers: expect.objectContaining({ 'X-Trace-Request': '1' }) }))
})
test('reports a rejected fetch as an unreachable network error', async () => {
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
  const error = await createApi('').projects().catch((caught: unknown) => caught)
  expect(error).toBeInstanceOf(NetworkError)
  expect(error).toHaveProperty('message', 'Failed to fetch')
  expect(isUnreachable(error)).toBe(true)
})
test('treats gateway statuses as unreachable and ordinary failures as reachable', async () => {
  for (const status of [502, 503, 504]) {
    expect(isUnreachable(new ApiError(status, 'down'))).toBe(true)
  }
  for (const status of [401, 404, 409, 500]) {
    expect(isUnreachable(new ApiError(status, 'failed'))).toBe(false)
  }
  expect(isUnreachable(new Error('boom'))).toBe(false)
  expect(isUnreachable(new TypeError('bug'))).toBe(false)
  expect(isUnreachable(undefined)).toBe(false)
})
test('downloads authenticated files as blobs', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('content'))
  vi.stubGlobal('fetch', fetcher)
  const blob = await createApi('secret').file('board', 'job/1', 'pcb.svg')
  expect(await blob.text()).toBe('content')
  expect(fetcher).toHaveBeenCalledWith('/api/projects/board/jobs/job%2F1/files/pcb.svg', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
})
test('inspects lab capabilities for the selected revision', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ revision: 'r 1', profile: 'led', models: [], backends: [], defaults: { voltage: 3.3 } }), { status: 200 }))
  vi.stubGlobal('fetch', fetcher)
  const info = await createApi('secret').labInspect('board', 'r 1')
  expect(info.profile).toBe('led')
  expect(fetcher).toHaveBeenCalledWith('/api/projects/board/lab?revision=r%201', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
})
test('runs a lab simulation with revision and settings', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({ revision: 'r1', settings: { voltage: 3.3 }, status: 'simulated', engine: 'spice', axis: 'V', x: [], traces: [], checks: [], limitations: [], events: [] }), { status: 200 }))
  vi.stubGlobal('fetch', fetcher)
  const report = await createApi('secret').labRun('board', 'r1', { voltage: 3.3 })
  expect(report.status).toBe('simulated')
  expect(fetcher).toHaveBeenCalledWith('/api/projects/board/lab', expect.objectContaining({ method: 'POST', body: JSON.stringify({ revision: 'r1', settings: { voltage: 3.3 } }), headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
})
