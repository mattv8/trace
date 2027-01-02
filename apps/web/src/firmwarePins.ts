export function isPortNamedTarget(target: string): boolean {
  return target.startsWith('stm32') || target.startsWith('nrf52')
}

export function formatFirmwarePin(target: string, gpio: number): string {
  if (target.startsWith('stm32') && gpio >= 0 && gpio < 128) return `P${'ABCDEFGH'[Math.floor(gpio / 16)]}${gpio % 16}`
  if (target.startsWith('nrf52') && gpio >= 0 && gpio < 64) return `P${Math.floor(gpio / 32)}.${String(gpio % 32).padStart(2, '0')}`
  return `GPIO${gpio}`
}

export function formatFirmwarePinSpeech(target: string, gpio: number): string {
  return isPortNamedTarget(target) ? formatFirmwarePin(target, gpio) : `GPIO ${gpio}`
}
