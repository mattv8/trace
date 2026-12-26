import { expect, it } from 'vitest'
import { problemAt } from './useFirmwareLab'

it('tells of a refusal only at the button that was pressed', () => {
  const refused = { problem: 'Refused.', problemAt: 'again one' } as const
  expect(problemAt(refused, 'again one')).toBe('Refused.')
  for (const other of ['device', 'record', 'again two', 'experiment one'] as const) expect(problemAt(refused, other)).toBe('')
})
