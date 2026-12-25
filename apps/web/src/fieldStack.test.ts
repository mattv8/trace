import { describe, expect, it } from 'vitest'
import { layerNames, stackFromDraft, stackToDraft, typicalStack } from './fieldStack'

const four = ['F.Cu', 'In1.Cu', 'In2.Cu', 'B.Cu']

describe('typicalStack', () => {
  it('equals the usual 1.6 mm board of the calculation', () => {
    // Values of tracecad/fields/options.py: stack_of({}, Options(), layers, 1.6).
    expect(typicalStack(four)).toEqual({
      layers: { 'F.Cu': [0, 0.035], 'In1.Cu': [0.235, 0.0175], 'In2.Cu': [1.3475, 0.0175], 'B.Cu': [1.565, 0.035] },
      resistivity_ohm_m: 1.72e-8, temperature_c: 20, via_plating_mm: 0.025, relative_uncertainty: 0.25, permittivity: [4.4, 4.4, 4.4],
    })
    expect(typicalStack(['F.Cu', 'B.Cu'])?.layers).toEqual({ 'F.Cu': [0, 0.035], 'B.Cu': [1.565, 0.035] })
    expect(typicalStack([...four, 'In3.Cu', 'In4.Cu'])).toBeNull()
  })
})

describe('own values', () => {
  const stack = { ...typicalStack(four)!, assumed: true, solder_mask: [0.02, 3.5] as [number, number] }
  it('survive a round trip in micrometres and millimetres', () => {
    const draft = stackToDraft(stack)
    expect(draft).toEqual({ copper: ['35', '17.5', '17.5', '35'], gaps: ['0.2', '1.095', '0.2'], permittivity: ['4.4', '4.4', '4.4'] })
    const { assumed: _, ...sent } = stack
    expect(stackFromDraft(draft, stack)).toEqual({ stack: sent, problem: null })
  })
  it('orders layers by depth', () => {
    expect(layerNames({ ...stack, layers: { 'B.Cu': [1.565, 0.035], 'F.Cu': [0, 0.035] } })).toEqual(['F.Cu', 'B.Cu'])
  })
  it('accepts a decimal comma and refuses what no board has', () => {
    const draft = stackToDraft(stack)
    expect(stackFromDraft({ ...draft, gaps: ['0,1', '1.095', '0.2'] }, stack).stack?.layers['In1.Cu']).toEqual([0.135, 0.0175])
    const problem = (change: Partial<typeof draft>) => stackFromDraft({ ...draft, ...change }, stack).problem
    expect(problem({ copper: ['', '17.5', '17.5', '35'] })).toBe('F.Cu: copper must be 1 to 2000 µm.')
    expect(problem({ gaps: ['0.2', '0', '0.2'] })).toBe('Between In1.Cu and In2.Cu: thickness must be above 0 and at most 50 mm.')
    expect(problem({ permittivity: ['4.4', '4.4', '0.5'] })).toBe('Between In2.Cu and B.Cu: permittivity must be at least 1.')
  })
})
