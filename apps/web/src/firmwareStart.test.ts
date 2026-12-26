import { describe, expect, it, vi } from 'vitest'
import { ApiError, NetworkError } from './api'
import type { FirmwareRun } from './firmwareLive'
import { isRequested, startFirmware } from './firmwareStart'

const run = (more: Partial<FirmwareRun> = {}): FirmwareRun => ({
  id: 'one', revision: 'r', ref: 'U1', target: 'esp32', image: 'i', kind: 'start', origin: 'hosted', status: 'queued', checks: [],
  scenario: { id: 'power-on', end_ns: 1200e9, inputs: [], feedback: [], pulls: {} }, ...more,
})
const MOST_WAITS = 9
const lost = new NetworkError('Failed to fetch')

function setup({ send, looks = [] }: { send: () => Promise<FirmwareRun>; looks?: (FirmwareRun | null | Error)[] }) {
  const steps = {
    send: vi.fn(send), onUnknown: vi.fn(), wait: vi.fn(async (_milliseconds: number) => { if (steps.wait.mock.calls.length > MOST_WAITS) throw new Error('Looks for ever') }),
    find: vi.fn(async () => { const look = looks.shift(); if (look instanceof Error || look === undefined) throw look ?? new Error('Too many looks'); return look }),
  }
  return { steps, started: startFirmware(steps) }
}

describe('a start', () => {
  it('is done with its answer', async () => {
    const { steps, started } = setup({ send: async () => run() })
    expect(await started).toEqual(run())
    expect(steps.find).not.toHaveBeenCalled()
  })
  it.each([
    ['400', new ApiError(400, 'No')], ['409', new ApiError(409, 'No', 'too-many-runs')], ['503 with a code', new ApiError(503, 'No', 'storage-unavailable')],
  ])('that is refused with %s can be repeated at once', async (_, error) => {
    const { steps, started } = setup({ send: () => Promise.reject(error) })
    await expect(started).rejects.toBe(error)
    expect(steps.find).not.toHaveBeenCalled()
  })
  it.each([['a lost connection', lost], ['a gateway', new ApiError(502, 'Bad gateway')], ['a cut answer', new SyntaxError('JSON')]])('whose answer %s has taken is looked for and never sent again', async (_, error) => {
    const { steps, started } = setup({ send: () => Promise.reject(error), looks: [lost, new ApiError(500, 'x'), null, run()] })
    expect(await started).toEqual(run())
    expect(steps.send).toHaveBeenCalledTimes(1)
    expect(steps.onUnknown).toHaveBeenCalledTimes(1)
    expect(steps.wait.mock.calls).toEqual([[1000], [1000], [2000]])
  })
  it('has failed only when the server twice knows of no run', async () => {
    const { steps, started } = setup({ send: () => Promise.reject(lost), looks: [null, lost, null] })
    await expect(started).rejects.toBe(lost)
    expect(steps.find).toHaveBeenCalledTimes(3)
  })
  it('is given up with a lost sign-in, and when the page has left the project', async () => {
    const signedOut = new ApiError(401, 'Sign in')
    await expect(setup({ send: () => Promise.reject(lost), looks: [signedOut] }).started).rejects.toBe(signedOut)
    const { steps, started } = setup({ send: () => Promise.reject(lost), looks: [lost] })
    steps.wait.mockRejectedValue(new DOMException('Aborted', 'AbortError'))
    await expect(started).rejects.toThrow('Aborted')
  })
})

describe('the run that was asked for', () => {
  const asked = { ref: 'U1', kind: 'start', endNs: 1200e9 } as const
  it.each<[string, Partial<FirmwareRun>, boolean]>([
    ['the same', {}, true], ['another device', { ref: 'U2' }, false], ['another kind', { kind: 'live' }, false],
    ['another chip time', { scenario: { ...run().scenario, end_ns: 10e9 } }, false],
  ])('%s', (_, more, isSame) => { expect(isRequested(run(more), asked)).toBe(isSame) })
  it('is known by its scenario if it has one', () => {
    const experiment = run({ kind: 'experiment', scenario: { ...run().scenario, id: 'soak' } })
    expect(isRequested(experiment, { ref: 'U1', kind: 'experiment', scenarioId: 'soak' })).toBe(true)
    expect(isRequested(experiment, { ref: 'U1', kind: 'experiment', scenarioId: 'other' })).toBe(false)
  })
})
