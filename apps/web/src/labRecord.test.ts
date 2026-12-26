import { describe, expect, it } from 'vitest'
import { chipTimeRequest, readChipSeconds, recordNote } from './labRecord'

const LONGEST_NS = 2 ** 53 - 1

describe('a typed chip time', () => {
  it.each([['10', 10e9], ['1,5', 1.5e9], ['0.001', 1e6], [' 1200 ', 1200e9], ['9007199', 9007199e9]])('%s is %s ns', (text, ns) => {
    expect(readChipSeconds(text, LONGEST_NS)).toEqual({ ns })
  })
  it.each(['', 'ten', '0', '0.0009', '1,000', '-1', '1e3'])('refuses "%s"', text => {
    expect(readChipSeconds(text, LONGEST_NS)).toEqual({ problem: 'Enter a number of seconds, at least 0.001.' })
  })
  it.each(['9007200', '9'.repeat(400)])('refuses the too large %s', text => {
    expect(readChipSeconds(text, LONGEST_NS)).toEqual({ problem: 'Enter at most 9007199 seconds (104 days).' })
  })
})

describe('the note of Record', () => {
  const note = (seconds: number, more: Partial<Parameters<typeof recordNote>[1]> = {}) => recordNote(seconds * 1e9, { isOn: false, places: 7, ...more })
  it('names the chip time, from 120 s on in minutes too', () => {
    expect(note(10)).toBe("Runs the firmware from power-on for 10 s of the chip's own time, as fast as the emulator can, to replay. Not evidence.")
    expect(note(119)).toContain('for 119 s of')
    expect(note(1200)).toContain('for 1200 s (20 minutes) of')
  })
  it('says what else goes on', () => {
    expect(note(10, { isOn: true })).toContain('to replay. The device that is on stays on. Not evidence.')
    const alone = 'Everything else waits for it, because this server has one emulator.'
    expect(note(10.1, { places: 1 })).toContain(alone)
    for (const text of [note(10, { places: 1 }), note(1200), note(1200, { places: null })]) expect(text).not.toContain(alone)
  })
})

describe('the chip time of a start', () => {
  it('is named only to a server that takes one', () => {
    const limits = { start_ns: 10e9, live_seconds: 60, serial_bytes: 1 }
    expect(chipTimeRequest({ ...limits, longest_ns: 2 ** 53 - 1 }, 5e9)).toEqual({ end_ns: 5e9 })
    expect(chipTimeRequest(limits, 10e9)).toEqual({})
    expect(chipTimeRequest(undefined, 10e9)).toEqual({})
  })
})
