import { expect, test } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { LabExperiment } from './LabExperiment.tsx'
import type { FirmwareRun } from './firmwareLive'

const run: FirmwareRun = { id: 'r', kind: 'qualification', status: 'pass', revision: 'r', ref: 'U1', target: 'esp', image: 'image', origin: 'hosted', scenario: { id: 'scenario', end_ns: 1, inputs: [], feedback: [], pulls: {} }, checks: [] }
const props = { run, pins: { '2': 'LED' }, current: true, canWrite: true, unavailable: '', interactive: true, busy: false, notice: '', problem: '', onStart: () => {}, onInject: () => {} }

test('names STM32 injectable pins using ports', () => {
  const html = renderToStaticMarkup(<LabExperiment {...props} run={{ ...run, target: 'stm32f411ceu6', kind: 'experiment', status: 'running', injectable: [5] }} />)
  expect(html).toContain('<option value="5">PA5')
})
test('does not repeat a port name that is also the net name of the pin', () => {
  const stm32 = { ...run, target: 'stm32f411ceu6', kind: 'experiment' as const, status: 'running' as const, injectable: [5] }
  expect(renderToStaticMarkup(<LabExperiment {...props} run={stm32} pins={{ '5': 'PA5' }} />)).toContain('<option value="5">PA5</option>')
  expect(renderToStaticMarkup(<LabExperiment {...props} run={stm32} pins={{ '5': 'LED' }} />)).toContain('<option value="5">PA5 LED</option>')
})

test('limits experiment controls to scenario runs and explains disabled starts', () => {
  for (const kind of ['start', 'live'] as const) expect(renderToStaticMarkup(<LabExperiment {...props} run={{ ...run, kind }} />)).toBe('')
  for (const [override, reason] of [[{ canWrite: false }, 'Write access is required.'], [{ current: false }, 'Switch to the latest revision.'], [{ unavailable: 'Unavailable.' }, 'Unavailable.']] as const) {
    const html = renderToStaticMarkup(<LabExperiment {...props} {...override} />)
    expect(html).toContain(reason)
    expect(html).toContain('aria-describedby')
  }
  expect(renderToStaticMarkup(<LabExperiment {...props} />)).not.toContain('firmware-injection')
})

test('shows injection controls and reasons for experiment runs', () => {
  const experiment = { ...run, kind: 'experiment' as const }
  expect(renderToStaticMarkup(<LabExperiment {...props} run={experiment} />)).toContain('The experiment must be running.')
  expect(renderToStaticMarkup(<LabExperiment {...props} run={{ ...experiment, status: 'running' }} />)).toContain('No injectable pins are available.')
  const html = renderToStaticMarkup(<LabExperiment {...props} run={{ ...experiment, status: 'running', injectable: [2] }} notice="Queued." problem="Oops." />)
  for (const text of ['firmware-injection', 'LED', 'Inject high', 'Inject low', 'Select an injectable pin.', 'Queued.', 'Oops.', 'aria-live="polite"']) expect(html).toContain(text)
  expect(html).toMatch(/<details[^>]* open/)
})

test('keeps scripted experiments available without exposing interactive input', () => {
  const html = renderToStaticMarkup(<LabExperiment {...props} interactive={false}
    run={{ ...run, target: 'esp32-c6-mini-1-n4', kind: 'experiment', status: 'running', injectable: [2] }} />)
  expect(html).toMatch(/<button(?![^>]*disabled)[^>]*>Start experiment from this run<\/button>/)
  expect(html).not.toContain('firmware-injection')
  expect(html).toMatch(/scripted/i)
})
