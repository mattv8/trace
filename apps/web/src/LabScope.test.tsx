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
