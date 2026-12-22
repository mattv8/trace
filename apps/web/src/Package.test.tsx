import { describe, expect, it, vi } from 'vitest'
import { canExceptFirmware, groupFirmwareRows, isExceptionReviewCurrent, pollFirmware } from './FirmwareExceptions'
import type { FirmwareQualification } from './firmwareLive'

const row: FirmwareQualification['rows'][number] = {
  ref: 'U1', scenario: 'functional', image: 'image', status: 'missing',
  detail: 'Missing coverage', exception: null, can_except: true,
}
const qualification: FirmwareQualification = {
  status: 'blocked', rows: [row], blockers: [], fingerprint: 'fingerprint', can_review: true,
}

describe('firmware exception authorization', () => {
  it('requires reviewer access, the current revision, a fingerprint and an eligible non-failed row', () => {
    expect(canExceptFirmware(qualification, row, true)).toBe(true)
    expect(canExceptFirmware({ ...qualification, can_review: false }, row, true)).toBe(false)
    expect(canExceptFirmware(qualification, row, false)).toBe(false)
    expect(canExceptFirmware({ ...qualification, fingerprint: '' }, row, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, can_except: false }, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, status: 'fail' }, true)).toBe(false)
    expect(canExceptFirmware(qualification, { ...row, status: 'exception' }, true)).toBe(false)
    expect(canExceptFirmware({ ...qualification, rows: [row, { ...row, image: 'old', status: 'fail', can_except: false }] }, row, true)).toBe(false)
  })
})

it('groups identical historical rows without duplicate keys', () => {
  const failed = { ...row, status: 'fail', can_except: false }
  const groups = groupFirmwareRows([failed, failed, { ...failed, detail: 'other failure' }])
  expect(groups.map(group => group.rows.length)).toEqual([3])
  expect(new Set(groups.map(group => group.key)).size).toBe(1)
})

it('requires a fresh review when fingerprint or selected row changes', () => {
  const review = { row, fingerprint: qualification.fingerprint, project: 'project', revision: 'revision' }
  const context = { project: 'project', revision: 'revision', current: true }
  expect(isExceptionReviewCurrent(review, qualification, context)).toBe(true)
  expect(isExceptionReviewCurrent(review, { ...qualification, fingerprint: 'new' }, context)).toBe(false)
  expect(isExceptionReviewCurrent(review, { ...qualification, rows: [{ ...row, image: 'new' }] }, context)).toBe(false)
  expect(isExceptionReviewCurrent(review, qualification, { ...context, current: false })).toBe(false)
  expect(isExceptionReviewCurrent(review, qualification, { ...context, project: 'other' })).toBe(false)
})

it('polls serially after each read settles and stops on cleanup', async () => {
  vi.useFakeTimers()
  try {
    let finish!: () => void
    const read = vi.fn().mockImplementationOnce(() => new Promise<void>(resolve => { finish = resolve })).mockResolvedValue(undefined)
    const stop = pollFirmware(read, 5000)
    await vi.advanceTimersByTimeAsync(15000)
    expect(read).toHaveBeenCalledTimes(1)
    finish()
    await vi.advanceTimersByTimeAsync(5000)
    expect(read).toHaveBeenCalledTimes(2)
    stop()
    await vi.advanceTimersByTimeAsync(10000)
    expect(read).toHaveBeenCalledTimes(2)
  } finally { vi.useRealTimers() }
})
