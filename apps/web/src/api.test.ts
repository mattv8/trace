import { afterEach, expect, test, vi } from 'vitest'
import { createApi, ApiError, DATA_RECEIVED, NetworkError, isUnreachable, projectFromHash, isProjectHomeHash, matchesComponent, currentFindings, groupFindings, viewerProject, toBase64 } from './api'
import type { Project } from './types'
import { openRun } from './labOpenRunsTestRuns'
import { pinTrace } from './labFirmware.fixtures.test-utils'

test('reads and records revision-bound release decisions', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => true, true, 'alice')
  await api.releaseDecisions('a/b', 'rev 1')
  expect(fetcher.mock.lastCall![0]).toBe('/api/projects/a%2Fb/release-decisions?revision=rev%201')
  await api.recordReleaseDecision('a/b', { expected: 'rev 1', fingerprint: 'fp', item_id: 'item', kind: 'risk', reason: 'reason' })
  expect(JSON.parse(fetcher.mock.lastCall![1].body)).toEqual({ expected: 'rev 1', fingerprint: 'fp', item_id: 'item', kind: 'risk', reason: 'reason' })
  expect(new Headers(fetcher.mock.lastCall![1].headers).get('X-Trace-Account')).toBe('alice')
  await api.withdrawReleaseDecision('a/b', { expected: 'rev 1', fingerprint: 'fp', withdraw: 'decision' })
  expect(JSON.parse(fetcher.mock.lastCall![1].body)).toEqual({ expected: 'rev 1', fingerprint: 'fp', withdraw: 'decision' })
})

test('updates the manufacturing target with a normalized vendor', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{"name":"board"}'))
  vi.stubGlobal('fetch', fetcher)
  await createApi('').updateFabrication('a/b', { expected: 'rev', profile: 'generic', scope: 'bare_board', vendor: ' Vendor ' })
  expect(fetcher).toHaveBeenCalledWith('/api/projects/a%2Fb/fabrication', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ expected: 'rev', profile: 'generic', scope: 'bare_board', vendor: 'Vendor' }),
  }))
})

test('sends PCBWay choices only for the PCBWay profile', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response('{}'))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('')
  const pcbway = { process: 'standard' as const, outer_copper_oz: null, solder_mask_color: 'black' as const }
  await api.updateFabrication('board', { expected: 'r', profile: 'pcbway', scope: 'assembly', pcbway })
  expect(JSON.parse(fetcher.mock.lastCall![1].body).pcbway).toEqual(pcbway)
  await api.updateFabrication('board', { expected: 'r', profile: 'pcbway', scope: 'assembly' })
  expect(JSON.parse(fetcher.mock.lastCall![1].body)).not.toHaveProperty('pcbway')
  await api.updateFabrication('board', { expected: 'r', profile: 'pcbway', scope: 'assembly', pcbway: { process: null } })
  expect(JSON.parse(fetcher.mock.lastCall![1].body).pcbway).toEqual({ process: null })
  await api.updateFabrication('board', { expected: 'r', profile: 'pcbway', scope: 'assembly', pcbway: null })
  expect(JSON.parse(fetcher.mock.lastCall![1].body).pcbway).toBeNull()
  await api.updateFabrication('board', { expected: 'r', profile: 'generic', scope: 'assembly', pcbway })
  expect(JSON.parse(fetcher.mock.lastCall![1].body)).not.toHaveProperty('pcbway')
})

test('sends a null vendor for a generic target whose vendor is blank or omitted', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response('{}'))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('')
  const expected = JSON.stringify({ expected: 'rev', profile: 'generic', scope: 'assembly', vendor: null })
  await api.updateFabrication('board', { expected: 'rev', profile: 'generic', scope: 'assembly', vendor: '   ' })
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/board/fabrication', expect.objectContaining({ body: expected }))
  await api.updateFabrication('board', { expected: 'rev', profile: 'generic', scope: 'assembly' })
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/board/fabrication', expect.objectContaining({ body: expected }))
})

test('clears vendors for named profiles, forwards signals and reports conflicts', async () => {
  const fetcher = vi.fn().mockResolvedValueOnce(new Response('{}')).mockResolvedValueOnce(new Response('{"detail":"Manufacturing target conflict"}', { status: 409 }))
  vi.stubGlobal('fetch', fetcher)
  const signal = new AbortController().signal
  const api = createApi('')
  const body = { expected: 'rev', profile: 'jlcpcb' as const, scope: 'assembly' as const, vendor: 'ignored' }
  await api.updateFabrication('board', body, signal)
  expect(fetcher).toHaveBeenCalledWith('/api/projects/board/fabrication', expect.objectContaining({
    signal, body: JSON.stringify({ ...body, vendor: null }),
  }))
  await expect(api.updateFabrication('board', body)).rejects.toMatchObject({ status: 409, message: 'Manufacturing target conflict' })
})

test('retries a job using encoded project and job identifiers', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{"id":"new"}'))
  vi.stubGlobal('fetch', fetcher)
  await expect(createApi('').retryJob('a/b', 'job /1')).resolves.toEqual({ id: 'new' })
  expect(fetcher).toHaveBeenCalledWith('/api/projects/a%2Fb/jobs/job%20%2F1/retry', expect.objectContaining({ method: 'POST' }))
})

test('keeps a legacy release type when retrying an explicit first-article job', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => true, true, 'alice')
  await api.startJob('a/b', 'rev 3', 'manufacturing', 'first_article')
  expect(JSON.parse(fetcher.mock.lastCall![1].body).release).toBe('first_article')
})

test('loads the engineering review for the encoded project and revision', async () => {
  const fetcher = vi.fn().mockResolvedValue(new Response('{"revision":"rev / 1"}'))
  vi.stubGlobal('fetch', fetcher)
  const signal = new AbortController().signal
  await expect(createApi('secret').projectReview('a/b', 'rev / 1', signal)).resolves.toEqual({ revision: 'rev / 1' })
  expect(fetcher).toHaveBeenCalledWith('/api/projects/a%2Fb/review?revision=rev%20%2F%201', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }), signal }))
})

test('groups identical findings whatever record they are about, as the findings table shows them', () => {
  const finding = { severity: 'warning' as const, code: 'open', message: 'Open record' }
  expect(groupFindings([
    { ...finding, evidence: 'first' }, { ...finding, evidence: 'first' },
    { ...finding, evidence: 'second' }, finding,
  ]).map(group => group.count)).toEqual([4])
})

test('retains one pad-spacing finding per component from the latest authoritative job after a preview', () => {
  const finding = (ref: string, message: string) => ({ severity: 'warning' as const, code: 'pcbway_pad_spacing', ref, message })
  const stored = [finding('IC1', 'old'), finding('IC2', 'stored')]
  const fresh = finding('IC1', 'new')
  const project = {
    revision: 'r1', findings: stored,
    jobs: [
      { revision: 'r1', status: 'ready', kind: 'preview', findings: [] },
      { revision: 'r1', status: 'ready', kind: 'checks', pad_spacing_checked: true, findings: [fresh] },
    ],
  } as unknown as Project
  expect(currentFindings(project)).toEqual([fresh])
  expect(groupFindings([finding('IC1', 'same'), finding('IC2', 'same')])).toHaveLength(2)
  project.jobs[1].kind = 'manufacturing'
  expect(currentFindings(project)).toEqual([fresh])
  project.jobs[0].findings = [finding('IC2', 'preview')]
  expect(currentFindings(project)).toEqual([fresh])
  project.jobs.push({ ...project.jobs[1], findings: stored })
  expect(currentFindings(project)).toEqual([fresh])
  project.jobs[1].findings = []
  expect(currentFindings(project)).toEqual([])
  project.jobs = [{ ...project.jobs[1], pad_spacing_checked: undefined }]
  expect(currentFindings(project)).toEqual(stored)
})

test('binds only system notes requests to the current account', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => false, true, 'alice')
  await api.systemNotes()
  await api.systemNotesVersion(2)
  await api.saveSystemNotes('parts', 2)
  for (const [, init] of fetcher.mock.calls) expect(new Headers(init.headers).get('X-Trace-Account')).toBe('alice')
  await api.projects()
  expect(new Headers(fetcher.mock.lastCall![1].headers).has('X-Trace-Account')).toBe(false)
  await createApi('').systemNotes()
  await createApi('').systemNotesVersion(2)
  await createApi('').saveSystemNotes('parts', 2)
  for (const [, init] of fetcher.mock.calls.slice(-3)) expect(new Headers(init.headers).has('X-Trace-Account')).toBe(false)
})

test('reads and saves personal system notes even for a project viewer', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('', () => false)
  await api.systemNotes()
  expect(fetcher).toHaveBeenLastCalledWith('/api/system-notes', expect.objectContaining({ headers: expect.anything() }))
  const controller = new AbortController()
  await api.systemNotes(controller.signal)
  expect(fetcher).toHaveBeenLastCalledWith('/api/system-notes', expect.objectContaining({ headers: expect.anything(), signal: controller.signal }))
  await api.systemNotesVersion(3)
  expect(fetcher).toHaveBeenLastCalledWith('/api/system-notes/versions/3', expect.objectContaining({ headers: expect.anything() }))
  await api.saveSystemNotes('parts', 3)
  expect(fetcher).toHaveBeenLastCalledWith('/api/system-notes', expect.objectContaining({
    method: 'POST', body: '{"text":"parts","version":3}', headers: expect.objectContaining({ 'Content-Type': 'application/json', 'X-Trace-Request': '1' }),
  }))
})

test('uses the project notes endpoints with encoded names and mutation headers', async () => {
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(new Response('{"total":1,"notes":[{"id":"one"}]}')))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('secret')
  await expect(api.notes('a/b')).resolves.toEqual([{ id: 'one' }])
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/notes', expect.objectContaining({ headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
  await api.addNote('a/b', 'hello')
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/notes', expect.objectContaining({
    method: 'POST', body: '{"text":"hello"}', headers: { Authorization: 'Bearer secret', 'Content-Type': 'application/json', 'X-Trace-Request': '1' },
  }))
  await api.editNote('a/b', 'x/y', 'changed', 2)
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/notes/x%2Fy', expect.objectContaining({
    method: 'POST', body: '{"text":"changed","version":2}', headers: { Authorization: 'Bearer secret', 'Content-Type': 'application/json', 'X-Trace-Request': '1' },
  }))
  await expect(api.removeNote('a/b', 'x/y', 2)).resolves.toBeUndefined()
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/notes/x%2Fy?version=2', expect.objectContaining({
    method: 'DELETE', headers: { Authorization: 'Bearer secret', 'X-Trace-Request': '1' },
  }))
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

test('keeps routed path findings of the latest checks job when a newer preview finished', () => {
  const routed = { severity: 'error', code: 'routed_path', message: 'Routed path too long', ref: 'U17', rule_id: 'decouple' }
  const project = { revision: 'r2', findings: [], jobs: [
    { id: 'preview', revision: 'r2', kind: 'preview', status: 'ready', files: ['pcb.svg'], findings: [] },
    { id: 'checks', revision: 'r2', kind: 'checks', status: 'partial', files: [], findings: [routed] },
  ] } as unknown as Project
  expect(currentFindings(project)).toEqual([routed])
})

test('keeps two routed rules with the same message as two rows', () => {
  const base = { severity: 'error' as const, code: 'routed_path', message: 'Routed path too long', ref: 'U17' }
  const groups = groupFindings([{ ...base, rule_id: 'decouple' }, { ...base, rule_id: 'filter' }, { ...base, rule_id: 'filter' }])
  expect(groups.map(group => [group.finding.rule_id, group.count])).toEqual([['decouple', 1], ['filter', 2]])
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})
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
  for (const send of [
    () => api.labRunStart('board', { id: 'x', revision: 'r1', settings: {} }, 1), () => api.labRunStop('board', 'x'),
    () => api.labLimit('board', { max_seconds: 60 }), () => api.labFieldsStop('board', 'x'),
  ]) await expect(send()).rejects.toMatchObject({ status: 403 })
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
test.each([[200, false], [200, true], [404, false], [404, true]])('reports an answer with status %i that is cut in the middle as an unreachable network error, with a signal: %s', async (status, hasSignal) => {
  const cut = new ReadableStream<Uint8Array>({
    start: body => body.enqueue(new TextEncoder().encode('{"state":')),
    pull: body => body.error(new TypeError('terminated')),
  }, { highWaterMark: 0 })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(cut, { status })))
  const error = await createApi('').labFields('board', 'one', hasSignal ? new AbortController().signal : undefined).catch((caught: unknown) => caught)
  expect(error).toBeInstanceOf(NetworkError)
  expect(isUnreachable(error)).toBe(true)
})
test('tells the account gate about a 401 before its body, which may never arrive whole', async () => {
  vi.stubGlobal('window', new EventTarget())
  const listener = vi.fn()
  window.addEventListener('trace:unauthorized', listener)
  let body!: ReadableStreamDefaultController<Uint8Array>
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(new ReadableStream<Uint8Array>({ start: controller => { body = controller } }), { status: 401 })))
  const failed = createApi('').projects().catch((caught: unknown) => caught)
  await vi.waitFor(() => expect(listener).toHaveBeenCalledOnce())
  body.error(new TypeError('terminated'))
  expect(await failed).toBeInstanceOf(NetworkError)
  expect(listener).toHaveBeenCalledOnce()
})
test('hands the parts of an answer on as they arrive', async () => {
  const PART_COUNT = 50
  let sent = 0, mostAhead = 0, heard = 0
  const request = new AbortController()
  request.signal.addEventListener(DATA_RECEIVED, () => { heard++ })
  const parts = new ReadableStream<Uint8Array>({
    pull: body => {
      mostAhead = Math.max(mostAhead, ++sent - heard)
      if (sent > PART_COUNT) body.close()
      else body.enqueue(new Uint8Array(1000))
    },
  }, { highWaterMark: 0 })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(parts)))
  const constructed = vi.spyOn(globalThis, 'Response')
  await expect(createApi('').labFieldsData('board', 'one', 'data', request.signal)).resolves.toHaveProperty('byteLength', PART_COUNT * 1000)
  expect(heard).toBe(PART_COUNT)
  expect(mostAhead).toBeLessThan(5)
  expect(constructed).toHaveBeenCalled()
  for (const [body] of constructed.mock.calls) expect(body).toBeInstanceOf(ReadableStream)
})
test('says that a whole answer without JSON is a fault of the server, not of the connection', async () => {
  vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => new Response('<html>')))
  for (const signal of [undefined, new AbortController().signal]) {
    await expect(createApi('').labFields('board', 'one', signal)).rejects.toBeInstanceOf(SyntaxError)
  }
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
test('starts a simulation and tells its report from a run that goes on', async () => {
  const report = { revision: 'r1', settings: { voltage: 3.3 }, status: 'simulated', engine: 'spice', axis: 'V', x: [], traces: [], checks: [], limitations: [], events: [] }
  const run = openRun()
  const fetcher = vi.fn().mockResolvedValueOnce(new Response(JSON.stringify(report))).mockResolvedValueOnce(new Response(JSON.stringify({ run }), { status: 202 }))
  vi.stubGlobal('fetch', fetcher)
  const request = { id: 'a'.repeat(32), revision: 'r1', settings: { voltage: 3.3 } }
  await expect(createApi('secret').labRunStart('a/b', request, 1)).resolves.toEqual({ report })
  expect(fetcher).toHaveBeenCalledWith('/api/projects/a%2Fb/lab?wait=1', expect.objectContaining({ method: 'POST', body: JSON.stringify(request), headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }))
  await expect(createApi('secret').labRunStart('a/b', request, 1)).resolves.toEqual({ run })
})

test('asks for open runs, stops them and changes the time limit', async () => {
  const run = openRun()
  const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify({ run, runs: [run], max_seconds: 1800, default_seconds: 600 })))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('')
  const { signal } = new AbortController()
  await expect(api.labOpenRuns('a/b', signal)).resolves.toMatchObject({ runs: [run], max_seconds: 1800 })
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/runs', expect.objectContaining({ signal }))
  await expect(api.labOpenRun('a/b', 'x/1')).resolves.toMatchObject({ run })
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/runs/x%2F1', expect.anything())
  await expect(api.labRunStop('a/b', 'x/1')).resolves.toEqual(run)
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/runs/x%2F1/stop', expect.objectContaining({ method: 'POST' }))
  await expect(api.labLimit('a/b', { max_seconds: 1800, run: 'x' })).resolves.toMatchObject({ max_seconds: 1800 })
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/limit', expect.objectContaining({ method: 'POST', body: '{"max_seconds":1800,"run":"x"}' }))
  for (const ask of [
    () => api.labRunStart('a/b', { id: 'x', revision: 'r', settings: {} }, 1, signal), () => api.labOpenRun('a/b', 'x', signal), () => api.labRunStop('a/b', 'x', signal),
    () => api.labLimit('a/b', { max_seconds: 60 }, signal), () => api.labResults('a/b', signal), () => api.labResult('a/b', 'x', signal),
    () => api.labFields('a/b', 'x', signal), () => api.labFieldsRun('a/b', 'x', {}, signal), () => api.labFieldsStop('a/b', 'x', signal),
    () => api.labFieldsData('a/b', 'x', 'data', signal), () => api.labTraces('a/b', 'x', null, signal),
  ]) {
    await ask()
    expect(fetcher).toHaveBeenLastCalledWith(expect.any(String), expect.objectContaining({ signal }))
  }
  await api.labFieldsData('a/b', 'x', 'k/1')
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/results/x/fields/data?data_id=k%2F1', expect.anything())
  await api.labFieldsStop('a/b', 'r/1')
  expect(fetcher).toHaveBeenLastCalledWith('/api/projects/a%2Fb/lab/results/r%2F1/fields/stop', expect.objectContaining({ method: 'POST' }))
})

test('decodes API error details and retains fallback messages', async () => {
  for (const [body, statusText, message, code] of [
    ['{"detail":"Demo sentence.","code":"demo"}', 'Bad Request', 'Demo sentence.', 'demo'],
    ['plain text', 'Bad Request', 'plain text', undefined],
    ['', 'Bad Request', 'Bad Request', undefined],
    ['{"detail":42}', 'Bad Request', '{"detail":42}', undefined],
  ]) {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { status: 400, statusText })))
    const error = await createApi('').projects().catch((caught: unknown) => caught)
    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 400, message, code })
  }
})

test('encodes large byte arrays in base64', () => {
  const bytes = Uint8Array.from({ length: 70_000 }, (_, index) => index % 256)
  const encoded = toBase64(bytes)
  const decoded = atob(encoded)
  expect(encoded.length).toBe(4 * Math.ceil(bytes.length / 3))
  expect(Uint8Array.from(decoded, char => char.charCodeAt(0))).toEqual(bytes)
})

test('new firmware and lab routes encode paths, bodies, and results', async () => {
  const fetcher = vi.fn().mockImplementation(async () => new Response('{"results":[{"id":"result"}]}'))
  vi.stubGlobal('fetch', fetcher)
  const api = createApi('')
  const name = 'a/b'
  const base = '/api/projects/a%2Fb'
  const bytes = new Uint8Array([0, 1, 255])
  const cases: [() => Promise<unknown>, string, object][] = [
    [() => api.firmwareRegister(name, { expected: 'r', ref: 'U1', flash: bytes }), '/firmware/register', { expected: 'r', ref: 'U1', flash_b64: 'AAH/' }],
    [() => api.firmwareBuild(name, { expected: 'r', ref: 'U1', bootloader: bytes, partitions: bytes, firmware: bytes }), '/firmware/build', { expected: 'r', ref: 'U1', bootloader_b64: 'AAH/', partitions_b64: 'AAH/', firmware_b64: 'AAH/' }],
    [() => api.firmwareRun(name, { expected: 'r', ref: 'U1', scenario_id: 's' }), '/firmware/run', { expected: 'r', ref: 'U1', scenario_id: 's' }],
    [() => api.firmwareStart(name, { expected: 'r', ref: 'U1' }), '/firmware/start', { expected: 'r', ref: 'U1' }],
    [() => api.firmwareReuse(name, { expected: 'r', ref: 'U1', from_revision: 'old' }), '/firmware/reuse', { expected: 'r', ref: 'U1', from_revision: 'old' }],
    [() => api.firmwareLive(name, { expected: 'r', ref: 'U1' }), '/firmware/live', { expected: 'r', ref: 'U1' }],
    [() => api.firmwareStop(name, 'run/1'), '/firmware/stop', { run_id: 'run/1' }],
  ]
  for (const [call, path, body] of cases) {
    await call()
    expect(fetcher).toHaveBeenLastCalledWith(base + path, expect.objectContaining({ method: 'POST', body: JSON.stringify(body) }))
  }
  const gets: [() => Promise<unknown>, string][] = [
    [() => api.firmwareHistory(name, 'rev /1'), '/firmware/history?revision=rev%20%2F1'],
    [() => api.firmwareSerial(name, 'run/1'), '/firmware/runs/run%2F1/serial'],
    [() => api.firmwareLivePoll(name, 'run/1', { eventsAfter: 2, serialAfter: 3, phase: 'starting' }), '/firmware/runs/run%2F1/live?events_after=2&serial_after=3&phase=starting&wait=10'],
    [() => api.firmwareLivePoll(name, 'run/1', { eventsAfter: 2, serialAfter: 3, phase: 'on&x=1' as 'on' }), '/firmware/runs/run%2F1/live?events_after=2&serial_after=3&phase=on%26x%3D1&wait=10'],
    [() => api.labResults(name), '/lab/results'],
    [() => api.labResult(name, 'id/1'), '/lab/results/id%2F1'],
  ]
  for (const [call, path] of gets) {
    const result = await call()
    expect(fetcher).toHaveBeenLastCalledWith(base + path, expect.anything())
    expect(fetcher.mock.lastCall![1].method ?? 'GET').toBe('GET')
    if (path === '/lab/results') expect(result).toEqual([{ id: 'result' }])
  }
  const viewer = createApi('', () => false)
  const viewerPosts = [
    () => viewer.firmwareRegister(name, { expected: 'r', ref: 'U1', flash: bytes }),
    () => viewer.firmwareBuild(name, { expected: 'r', ref: 'U1', bootloader: bytes, partitions: bytes, firmware: bytes }),
    () => viewer.firmwareRun(name, { expected: 'r', ref: 'U1', scenario_id: 's' }),
    () => viewer.firmwareStart(name, { expected: 'r', ref: 'U1' }),
    () => viewer.firmwareReuse(name, { expected: 'r', ref: 'U1', from_revision: 'old' }),
    () => viewer.firmwareLive(name, { expected: 'r', ref: 'U1' }),
    () => viewer.firmwareStop(name, 'run'),
  ]
  fetcher.mockClear()
  for (const call of viewerPosts) await expect(call()).rejects.toMatchObject({ status: 403 })
  expect(fetcher).not.toHaveBeenCalled()
  await viewer.firmwareHistory(name, 'r')
  await viewer.firmwareSerial(name, 'run')
  await viewer.firmwareLivePoll(name, 'run', { eventsAfter: 0, serialAfter: 0, phase: 'on' })
  await viewer.labResults(name)
  await viewer.labResult(name, 'id')
  expect(fetcher).toHaveBeenCalledTimes(5)
})

test('live poll forwards abort signals and preserves the abort error', async () => {
  const controller = new AbortController()
  const abortError = new DOMException('Aborted', 'AbortError')
  const fetcher = vi.fn().mockImplementation(async (_path, init) => {
    expect(init.signal).toBe(controller.signal)
    controller.abort()
    throw abortError
  })
  vi.stubGlobal('fetch', fetcher)
  await expect(createApi('').firmwareLivePoll('board', 'run', { eventsAfter: 0, serialAfter: 0, phase: 'on' }, controller.signal)).rejects.toBe(abortError)
})
