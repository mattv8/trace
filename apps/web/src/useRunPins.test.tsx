import { renderToStaticMarkup } from 'react-dom/server'
import { expect, it } from 'vitest'
import { createApi } from './api'
import type { FirmwareRun } from './firmwareLive'
import { LabPins } from './LabPins.tsx'
import { useRunPins } from './useRunPins'

const S = 1_000_000_000
const events = [{ at_ns: 0, kind: 'gpio', gpio: 5, level: 0 }, { at_ns: 6 * S, kind: 'gpio', gpio: 5, level: 1 }]
const api = createApi('')

function Pins({ status, reachedNs }: { status: string; reachedNs: number }) {
  const run: FirmwareRun = { id: 'r', revision: 'v', ref: 'U1', target: 't', image: 'i', scenario: { id: 'power-on', end_ns: 10 * S, inputs: [], feedback: [], pulls: {} }, kind: 'start', origin: 'hosted', status, checks: [] }
  const { placeNs: _place, ...pins } = useRunPins({ api, name: 'p', run, record: { reachedNs, events }, session: null, position: 2 * S, partNs: 0 })
  return <LabPins {...pins} position={2 * S} onPosition={() => {}} partNs={0} onPart={() => {}} labels={{}} />
}

it('draws an open run up to the chip time it reached, wherever the place is', () => {
  const html = renderToStaticMarkup(<Pins status="running" reachedNs={8 * S} />)
  expect(html).toContain('2.00 s of 8.00 s so far')
  expect(html).toContain('d="M 0 28 H 600 V 4 H 800 V 4"')
})

it('draws an ended run up to the place, as ever', () => {
  expect(renderToStaticMarkup(<Pins status="unknown" reachedNs={10 * S} />)).toContain('d="M 0 28 H 200 V 28"')
})
