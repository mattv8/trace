import { describe, expect, it } from 'vitest'
import { ApiError, NetworkError } from './api'
import { problemText } from './labProblems'

describe('problemText', () => {
  it.each([
    ['image-invalid', 'The server could not read the file.'],
    ['no-mcu', 'This module is no longer in the design.'],
    ['mcu-issues', "This module can't run until its design issues are fixed."],
    ['mcu-unsupported', 'The emulator does not support this module.'],
    ['archive-full', 'This project already stores 64 firmware images, the most it can hold.'],
    ['no-firmware', 'Upload firmware first.'],
    ['no-scenario', 'This scenario is no longer stored.'],
    ['queue-full', 'Eight runs of this project are already open. Wait for one to end, or stop one.'],
    ['runs-full', 'This project has reached its limit of 10,000 runs.'],
    ['already-assigned', 'This revision already has firmware.'],
    ['nothing-to-reuse', 'That revision has no firmware to reuse.'],
    ['image-gone', 'The older firmware file is no longer stored. Upload it again.'],
    ['target-changed', 'The module changed, so the older firmware does not fit. Upload firmware for the new module.'],
    ['already-on', 'A device of this project is already on. Switch it off first.'],
    ['not-live', 'This session has ended.'],
    ['not-injectable', 'The firmware does not read this pin as an input now.'],
    ['storage-full', "The project owner's firmware storage is full."],
    ['too-many-runs', 'You already have as many open runs as one person may have. Wait for one to end, or stop one.'],
    ['storage-unavailable', 'Firmware storage is not available right now. Try again.'],
    ['too-long-to-qualify', 'detail'],
  ])('maps code %s before status', (code, message) => expect(problemText(new ApiError(503, 'detail', code), 'run')).toBe(message))
  it.each([
    ['upload', 'The design changed while uploading. Nothing was saved. Upload again for the new revision.'],
    ['press', 'The design changed. Power off and on again to press buttons.'],
    ['run', 'The design changed. Switch to the latest revision and try again.'],
  ] as const)('maps revision conflict for %s', (action, message) => expect(problemText(new ApiError(409, '', 'revision-conflict'), action)).toBe(message))
  it.each([
    [413, 'The files are larger than the server accepts.'], [429, 'Too many uploads. Wait a moment and try again.'],
    [503, 'Firmware runs are not available on this server.'], [403, 'Only owners and editors can do this.'],
    [404, 'This is no longer available. Reload the page.'],
  ])('maps status %i', (status, message) => expect(problemText(new ApiError(status, ''), 'run')).toBe(message))
  it('distinguishes result 404', () => expect(problemText(new ApiError(404, ''), 'result')).toBe('This result is no longer stored.'))
  it('distinguishes network errors', () => {
    expect(problemText(new NetworkError(), 'upload')).toBe('Connection lost. The upload may not have finished. Check the firmware hash, then try again.')
    expect(problemText(new NetworkError(), 'run')).toBe('Connection lost. Try again.')
  })
  it('handles other errors and punctuation', () => {
    expect(problemText(new ApiError(400, 'Bad file'), 'upload')).toBe('The server refused the upload: Bad file.')
    expect(problemText(new ApiError(400, 'Bad file!'), 'run')).toBe('The server refused this: Bad file!')
    expect(problemText(new Error(), 'run')).toBe('Something went wrong. Try again.')
  })
})
