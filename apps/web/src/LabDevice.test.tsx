import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { LabDevice, type LabDeviceProps } from './LabDevice.tsx'

const props: LabDeviceProps = {
  mcu: { ref: 'U1', target: 'esp32', issues: [] }, flashBytes: 4194304,
  assignment: { target: 'esp32', image: 'abcdef0123456789' },
  upload: { image: 'abcdef0123456789', uploaded: '2026-01-01T00:00:00Z', from_revision: null },
  scenarios: [{ id: 'one', run: { kind: 'qualification', status: 'pass' } }, { id: 'two' }],
  unavailable: '', canWrite: true, current: true, busy: '', problem: '', notice: '', uploadProblem: '',
  now: new Date('2026-01-01T00:00:10Z'), projectName: 'Project', uploadOpen: false,
  onUploadOpen: () => {}, onUpload: () => {}, onRun: () => {}, onReuse: () => {},
}
const render = (partial: Partial<LabDeviceProps> = {}) => renderToStaticMarkup(<LabDevice {...props} {...partial} />)
describe('LabDevice', () => {
  it('shows firmware and scenario records', () => {
    const html = render()
    expect(html).toContain('4 MiB flash')
    expect(html).toContain('abcdef012345')
    expect(html).toContain('Uploaded just now')
    expect(html).toContain('data-firmware-scenario="one"')
    expect(html).toContain('data-firmware-scenario="two"')
    expect(html).toContain('>Pass</span>')
  })
  it.each([0, 1, 2])('offers reuse with %i scenarios', count => {
    const html = render({ assignment: undefined, reusable: { revision: '123456789abcdef', image: 'x', uploaded: null, scenarios: Array(count).fill('x') } })
    expect(html).toContain(count ? `Use firmware and ${count} scenario${count === 1 ? '' : 's'} from` : 'Use firmware from')
  })
  it('shows no firmware and no reuse offer', () => {
    const html = render({ assignment: undefined })
    expect(html).toContain('No firmware for this revision.')
    expect(html).not.toContain('data-lab-reuse')
  })
  it('shows issues', () => expect(render({ mcu: { ref: 'U1', target: 'esp32', issues: ['Fix pin'] } })).toContain('Fix pin'))
  it('hides power and reuse for a viewer and disables upload', () => {
    const html = render({ canWrite: false, assignment: undefined, reusable: { revision: 'abc', image: 'x', uploaded: null, scenarios: [] } })
    expect(html).not.toContain('data-power-button')
    expect(html).not.toContain('data-lab-reuse')
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Upload firmware/)
  })
  it('disables actions for older revisions', () => {
    const html = render({ current: false })
    expect(html).toMatch(/<button[^>]*disabled[^>]*>Upload firmware/)
    expect(html).toMatch(/<button[^>]*aria-disabled="true"[^>]*aria-label="Run one"/)
  })
  it('shows the source revision for reused firmware', () => expect(render({ upload: { image: 'x', uploaded: null, from_revision: '0123456789abcdef' } })).toContain('Reused from 0123456789ab'))
  it('puts notices before scenarios and explains blocked runs', () => {
    const html = render({ assignment: undefined, notice: 'Copied' })
    expect(html.indexOf('Copied')).toBeLessThan(html.indexOf('Scenarios'))
    expect(html).toContain('Upload firmware first.')
    expect(html).toContain('aria-describedby=')
  })
})
