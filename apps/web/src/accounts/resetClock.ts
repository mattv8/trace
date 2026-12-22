export type ResetClock = { serverTime: number; expiresAt: number; startedAt: number }

export function remainingSeconds(clock: ResetClock, now: number): number {
  return Math.max(0, Math.ceil(clock.expiresAt - clock.serverTime - (now - clock.startedAt) / 1000))
}

export function isStatusTimingUncertain(clock: ResetClock, now: number): boolean {
  return now - clock.startedAt >= (clock.expiresAt - clock.serverTime) * 1000
}

export function formatCountdown(seconds: number): string {
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor(seconds / 60) % 60
  const remainder = seconds % 60
  return `${hours ? `${hours}:` : ''}${String(minutes).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`
}
