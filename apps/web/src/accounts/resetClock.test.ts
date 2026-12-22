import { expect, test } from 'vitest'
import { remainingSeconds, formatCountdown, isStatusTimingUncertain } from './resetClock'

test('remaining time uses the server anchor and elapsed monotonic time', () => {
  expect(remainingSeconds({ serverTime: 1000, expiresAt: 1600, startedAt: 100 }, 125100)).toBe(475)
  expect(remainingSeconds({ serverTime: 1000, expiresAt: 1600, startedAt: 100 }, 900100)).toBe(0)
})

test('formats minutes and hours without losing seconds', () => {
  expect(formatCountdown(599)).toBe('09:59')
  expect(formatCountdown(3601)).toBe('1:00:01')
})

test('treats a response delayed through its entire reported lifetime as uncertain', () => {
  const clock = { serverTime: 1000, expiresAt: 1002, startedAt: 100 }
  expect(isStatusTimingUncertain(clock, 2099)).toBe(false)
  expect(isStatusTimingUncertain(clock, 2100)).toBe(true)
  expect(remainingSeconds(clock, 1600)).toBe(1)
})
