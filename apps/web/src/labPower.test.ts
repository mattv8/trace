import { describe, expect, it } from 'vitest'
import { powerView, type PowerInput } from './labPower'

const base: PowerInput = { phase: 'off', elapsedMs: null, limitMs: 60000, awaited: 'for a free emulator…', isLost: false, lastSession: '', otherOn: false, hasFirmware: true, issues: [], available: true, canWrite: true, current: true, busy: false }

describe('powerView', () => {
  it.each([
    [{ canWrite: false, phase: 'on' }, '', true, null, 'Only owners and editors can power the device on.'],
    [{ phase: 'waiting' }, 'Cancel', false, 'off', 'Waiting for a free emulator…'],
    [{ phase: 'starting' }, 'Power off', false, 'off', 'Starting…'],
    [{ phase: 'on', current: false }, 'Power off', false, 'off', 'On'],
    [{ phase: 'stopping' }, 'Power off', true, null, 'Switching off…'],
    [{ issues: ['bad'] }, 'Power on', true, null, ''],
    [{ current: false }, 'Power on', true, null, 'Power on works on the latest revision.'],
    [{ available: false }, 'Power on', true, null, 'Firmware runs are not available on this server. Uploads still work.'],
    [{ hasFirmware: false }, 'Power on', true, null, 'Upload firmware first.'],
    [{ otherOn: true }, 'Power on', true, null, 'Another device of this project is on. Switch it off first.'],
    [{ phase: 'on', isLost: true }, 'Power off', false, 'off', 'No connection. The device stays on for 2 minutes without this page.'],
    [{ lastSession: 'Switched off.' }, 'Power on', false, 'on', 'Switched off.'],
    [{}, 'Power on', false, 'on', 'Starts fresh from the uploaded firmware. Saved settings are not kept.'],
    [{ busy: true }, 'Power on', true, 'on', 'Starts fresh from the uploaded firmware. Saved settings are not kept.'],
  ] as [Partial<PowerInput>, string, boolean, string | null, string][])('uses the first matching state', (input, label, disabled, action, status) => {
    expect(powerView({ ...base, ...input })).toMatchObject({ label, disabled, action, status })
  })
  it.each([[null, '0:00 of 1:00'], [0, '0:00 of 1:00'], [12400, '0:12 of 1:00'], [80000, '1:00 of 1:00']])('formats the on clock', (elapsedMs, value) => {
    expect(powerView({ ...base, phase: 'on', elapsedMs }).clock).toBe(value)
  })
  it.each([
    [600, 479, null], [600, 480, null], [600, 481, 1200], [60, 47, null], [60, 49, 120], [3600, 3470, null], [3600, 3481, 7200],
  ])('offers more time near a limit of %s s at %s s: %s', (limitS, elapsedS, allowS) => {
    expect(powerView({ ...base, phase: 'on', limitMs: limitS * 1000, elapsedMs: elapsedS * 1000 }).allowS).toBe(allowS)
  })
  it('has no clock without a connection', () => { expect(powerView({ ...base, phase: 'on', isLost: true, elapsedMs: 1000 })).toMatchObject({ clock: '', allowS: null }) })
})
