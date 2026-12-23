import { describe, expect, it } from 'vitest'
import { powerView, type PowerInput } from './labPower'

const base: PowerInput = { phase: 'off', elapsedMs: null, limitMs: 60000, lastSession: '', recording: false, otherOn: false, hasFirmware: true, issues: [], available: true, canWrite: true, current: true, busy: false }

describe('powerView', () => {
  it.each([
    [{ canWrite: false, phase: 'on' }, '', true, null, 'Only owners and editors can power the device on.', false],
    [{ phase: 'waiting' }, 'Cancel', false, 'off', 'Waiting for the emulator…', false],
    [{ phase: 'starting' }, 'Power off', false, 'off', 'Starting…', false],
    [{ phase: 'on', current: false }, 'Power off', false, 'off', 'On', false],
    [{ phase: 'stopping' }, 'Power off', true, null, 'Switching off…', false],
    [{ issues: ['bad'] }, 'Power on', true, null, '', false],
    [{ current: false }, 'Power on', true, null, 'Power on works on the latest revision.', false],
    [{ available: false }, 'Power on', true, null, 'Firmware runs are not available on this server. Uploads still work.', false],
    [{ hasFirmware: false }, 'Power on', true, null, 'Upload firmware first.', false],
    [{ otherOn: true }, 'Power on', true, null, 'Another device of this project is on. Switch it off first.', false],
    [{ recording: true }, 'Power on', true, null, 'Recording 10 s of device time…', false],
    [{ lastSession: 'Switched off.' }, 'Power on', false, 'on', 'Switched off.', true],
    [{}, 'Power on', false, 'on', 'Starts fresh from the uploaded firmware. Saved settings are not kept.', true],
    [{ busy: true }, 'Power on', true, 'on', 'Starts fresh from the uploaded firmware. Saved settings are not kept.', false],
  ] as [Partial<PowerInput>, string, boolean, string | null, string, boolean][])('uses the first matching state', (input, label, disabled, action, status, canRecord) => {
    expect(powerView({ ...base, ...input })).toMatchObject({ label, disabled, action, status, canRecord })
  })
  it.each([[null, '0:00 of 1:00'], [0, '0:00 of 1:00'], [12400, '0:12 of 1:00'], [80000, '1:00 of 1:00']])('formats the on clock', (elapsedMs, value) => {
    expect(powerView({ ...base, phase: 'on', elapsedMs }).clock).toBe(value)
  })
})
