import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import type { LabInfo } from './lab'
import type { Project } from './types'
import { useLabGenerator, type GeneratorPad } from './useLabGenerator'

const bench = (id: string, analysis?: string) => ({ id, corners: ['nominal', 'hot'], analysis, duration_s: 4e-6, step_s: 1e-9, sources: [] })
const info = { profile: 'general', benches: [bench('load-step', 'tran'), bench('hot-plug', 'tran'), bench('digital')] } as unknown as LabInfo
const project = { name: 'p', design: { components: [{ ref: 'J2', pins: { 1: 'V5' } }] } } as unknown as Project

/** The settings that the form gets when a pad is connected while it stands on load-step. */
function settingsAfter(target: GeneratorPad) {
  const onSettings = vi.fn(), onOpen = vi.fn()
  let signal!: ReturnType<typeof useLabGenerator>
  function Form() {
    signal = useLabGenerator({ project, info, settings: { bench: 'load-step', corner: 'nominal' }, onOpen, onSettings })
    return null
  }
  renderToStaticMarkup(<Form />)
  signal.connect(target)
  expect(onOpen).toHaveBeenCalledOnce()
  return onSettings.mock.calls
}

describe('connecting the generator', () => {
  it('takes bench and corner of the result on screen', () => {
    expect(settingsAfter({ ref: 'J2', pad: '1', bench: 'hot-plug', corner: 'hot' })).toEqual([[{ bench: 'hot-plug', corner: 'hot' }]])
  })
  it.each([
    ['that is gone', { bench: 'old', corner: 'hot' }], ['without a generator', { bench: 'digital', corner: 'hot' }],
    ['whose corner is gone', { bench: 'hot-plug', corner: 'old' }], ['that is not known', {}],
  ])('keeps the bench of the form for one %s', (_, shown) => {
    expect(settingsAfter({ ref: 'J2', pad: '1', ...shown })).toEqual([])
  })
})
