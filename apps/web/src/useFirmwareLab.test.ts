import { describe, expect, it } from 'vitest'
import { pressed, problemAt, type DeviceNote } from './useFirmwareLab'

const note = (problems: DeviceNote['problems']): DeviceNote => ({ busy: '', problems, notice: 'Copied.', uploadProblem: 'Too large.', uploadOpen: false })

describe('a refusal', () => {
  it('stands only at the button that was pressed', () => {
    const refused = note({ 'again one': 'Refused.' })
    expect(problemAt(refused, 'again one')).toBe('Refused.')
    for (const other of ['device', 'record', 'again two', 'experiment one'] as const) expect(problemAt(refused, other)).toBe('')
  })
  it('stays until its own button is pressed again, whatever else the device is asked for', () => {
    const refused = note({ record: 'Too many runs.', device: 'No firmware.' })
    for (const other of [{ action: 'run' }, { action: 'upload' }, { action: 'reuse' }, { action: 'run', place: 'again one' }] as const) expect(problemAt(pressed(refused, other), 'record')).toBe('Too many runs.')
    const again = pressed(refused, { action: 'run', place: 'record' })
    expect(problemAt(again, 'record')).toBe('')
    expect(problemAt(again, 'device')).toBe('No firmware.')
  })
  it('of an upload goes only with the next upload', () => {
    expect(pressed(note({}), { action: 'run' })).toMatchObject({ busy: 'run', notice: '', uploadProblem: 'Too large.' })
    expect(pressed(note({}), { action: 'upload' })).toMatchObject({ busy: 'upload', uploadProblem: '' })
  })
})
