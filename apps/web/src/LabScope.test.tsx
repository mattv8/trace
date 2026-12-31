import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { LabReport } from './lab'
import { LabScope } from './LabScope.tsx'

const report = (events: LabReport['events']) => ({ revision: 'r', settings: {}, status: 'simulated', axis: 'ms', x: [0, 1, 2], traces: [{ name: 'out', unit: 'V', values: [0, 1, 2] }], checks: [], events, limitations: [] }) as unknown as LabReport
const events = [{ time_ms: 1, message: 'MCU running' }] as LabReport['events']
const grid = (html: string) => /<div id="lab-scope-grid"[^>]*>/.exec(html)![0]

describe('the column of the events', () => {
  it('is there only with events beside the scope', () => {
    expect(grid(renderToStaticMarkup(<LabScope report={report(events)} />))).toContain('data-with-events')
    expect(grid(renderToStaticMarkup(<LabScope report={report([])} />))).not.toContain('data-with-events')
    expect(grid(renderToStaticMarkup(<LabScope report={report(events)} eventsHost={null} />))).not.toContain('data-with-events')
  })

  it('leaves the divider to stacked events to whoever places them', () => {
    for (const eventsHost of [undefined, null]) {
      const html = renderToStaticMarkup(<LabScope report={report(events)} eventsHost={eventsHost} />)
      expect(html).not.toContain('id="lab-events-stack-resize"')
      expect(html).not.toContain('data-stack-resizable')
    }
  })
})

const operatingPoint = (x: number[], general: boolean) => ({ report: { revision: 'r', settings: {}, status: 'simulated', axis: 'ms', x, traces: [{ name: 'out', unit: 'V', values: x }], checks: [], events: [], limitations: [] } as unknown as LabReport, general })

describe('the operating-point table', () => {
  it('shows a single finite point of a general circuit', () => {
    const { report, general } = operatingPoint([1.5], true)
    expect(renderToStaticMarkup(<LabScope report={report} general={general} />)).toContain('id="lab-op-values"')
  })

  it('stays off for a non-general circuit, several points, or a single non-finite point', () => {
    for (const { report, general } of [operatingPoint([1.5], false), operatingPoint([0, 1, 2], true), operatingPoint([NaN], true)]) {
      expect(renderToStaticMarkup(<LabScope report={report} general={general} />)).not.toContain('id="lab-op-values"')
    }
  })
})
