import { describe, expect, it } from 'vitest'
import { formatFirmwarePin, formatFirmwarePinSpeech, isPortNamedTarget } from './firmwarePins'

describe('firmware pin names', () => {
  it.each([['stm32f411', 5, 'PA5'], ['stm32f411', 16, 'PB0'], ['stm32f411', 45, 'PC13'], ['stm32f411', 112, 'PH0'], ['nrf52', 2, 'P0.02'], ['nrf52', 13, 'P0.13'], ['nrf52', 34, 'P1.02']] as const)('formats %s pin %i', (target, gpio, expected) => {
    expect(isPortNamedTarget(target)).toBe(true)
    expect(formatFirmwarePin(target, gpio)).toBe(expected)
    expect(formatFirmwarePinSpeech(target, gpio)).toBe(expected)
  })
  it('keeps numeric GPIO speech distinct', () => {
    expect(isPortNamedTarget('esp32')).toBe(false)
    expect(formatFirmwarePin('esp32', 25)).toBe('GPIO25')
    expect(formatFirmwarePinSpeech('esp32', 25)).toBe('GPIO 25')
  })
})
