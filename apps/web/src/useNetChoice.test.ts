import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { hasNet, missingNetNote, useNetChoice } from './useNetChoice'
import { createTestPage } from './reactTestPage'
import type { Component } from './types'

let root: Root | undefined
afterEach(async () => {
  if (root) await act(async () => { root?.unmount() })
  root = undefined
  vi.unstubAllGlobals()
})

it('knows the nets of the design shown, and says which one is not in it', () => {
  const parts = [{ pins: { 1: 'V5' } }, { pins: { 1: 'GND' } }]
  expect(hasNet(parts, 'GND')).toBe(true)
  expect(hasNet(parts, 'VBUS_OLD')).toBe(false)
  expect(missingNetNote('VBUS_OLD')).toBe('VBUS_OLD is not in the design shown.')
})

it('chooses known nets and clears a missing-net note on scope change', async () => {
  const page = createTestPage()
  for (const [name, value] of Object.entries(page.globals)) vi.stubGlobal(name, value)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const onNet = vi.fn()
  const components = [{ ref: 'R1', value: '10k', footprint: '0603', x: 0, y: 0, rotation: 0, pins: { 1: 'GND' } }] satisfies Component[]
  function Harness({ scope }: { scope: string }) {
    const choice = useNetChoice({ components, onNet, scope })
    return createElement('div', null,
      createElement('button', { onClick: () => choice.chooseNet('OLD') }, 'Missing'),
      createElement('button', { onClick: () => choice.chooseNet('GND') }, 'Known'),
      createElement('span', null, choice.note))
  }
  root = createRoot(page.place as unknown as Element)
  await act(async () => { root!.render(createElement(Harness, { scope: 'one' })) })
  await act(async () => { page.press('Missing') })
  expect(page.place.text).toContain('OLD is not in the design shown.')
  expect(onNet).not.toHaveBeenCalled()
  await act(async () => { page.press('Known') })
  expect(onNet).toHaveBeenCalledWith('GND')
  await act(async () => { root!.render(createElement(Harness, { scope: 'two' })) })
  expect(page.place.text).not.toContain('OLD is not in the design shown.')
})
