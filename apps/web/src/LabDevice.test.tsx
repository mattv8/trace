import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FirmwareRun } from './firmwareLive'
import { LabDevice, type LabDeviceProps } from './LabDevice.tsx'

const qualification: FirmwareRun = {
  id: 'q', revision: 'r', ref: 'U1', target: 'esp32', image: 'i', kind: 'qualification', origin: 'hosted', status: 'pass', checks: [],
  scenario: { id: 'one', end_ns: 1e9, inputs: [], feedback: [], pulls: {} },
}

const props: LabDeviceProps = {
  mcu: { ref: 'U1', target: 'esp32', issues: [] }, flashBytes: 4194304,
  assignment: { target: 'esp32', image: 'abcdef0123456789' },
  upload: { image: 'abcdef0123456789', uploaded: '2026-01-01T00:00:00Z', from_revision: null },
  scenarios: [{ id: 'one', endNs: 1e9, isTooLong: false, run: qualification }, { id: 'two', endNs: 1e9, isTooLong: false }],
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
    expect(html).toContain('data-agent-prompt="firmware"')
  })
  it('places controls above scenarios and shows scenario descriptions', () => {
    const html = render({ controls: <div>device-controls</div>, scenarios: [{ id: 'one', endNs: 1, isTooLong: false, title: 'Useful title', summary: 'Other summary' }] })
    expect(html.indexOf('device-controls')).toBeLessThan(html.indexOf('data-scenarios-for'))
    expect(html).toContain('Useful title')
    expect(html).not.toContain('Other summary')
    expect(render({ scenarios: [] })).toContain('data-agent-prompt="firmware"')
  })
  it('offers a scenario that is too long to qualify as an experiment', () => {
    const html = render({ scenarios: [{ id: 'long-soak', endNs: 1200e9, isTooLong: true, run: { ...qualification, kind: 'experiment', status: 'unknown' }, code: 'LIMIT' }] })
    expect(html).toContain('1200 s, too long to qualify')
    expect(html).toContain('>Time limit</span>')
    expect(html).toMatch(/aria-label="Run long-soak as an experiment"[^>]*>Run as experiment</)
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
  it('uses the target upload profile for the empty prompt and picker', () => {
    const html = render({
      assignment: undefined, uploadOpen: true, mcu: { ref: 'U1', target: 'stm32f411ceu6', issues: [] }, flashBytes: 524288,
      uploadProfile: { mode: 'single', family: 'STM32F4', roles: ['elf', 'raw'], accept: '.elf,.bin', max_flash_bytes: 524288, max_transfer_bytes: 4194304 },
    })
    expect(html).toContain('No firmware for this revision. Upload one .elf file or raw .bin flash image.')
    expect(html).toContain('>Choose file</button>')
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
  it('shows the source revision for reused firmware', () => {
    const html = render({ revisionMeta: { history: ['0123456789abcdef'], revision_created_at: { '0123456789abcdef': null } }, upload: { image: 'x', uploaded: null, from_revision: '0123456789abcdef' } })
    expect(html).toContain('Reused from Rev. 1 (Creation time unavailable)')
    expect(html).not.toContain('0123456789ab')
  })
  it('shows cross-project provenance without empty parentheses', () => {
    const upload = { image: 'x', uploaded: null, source_project: 'other' }
    expect(render({ upload })).toContain('Reused from other</span>')
    expect(render({ upload })).not.toContain('Reused from other ()')
    const html = render({ upload: { ...upload, from_revision: '0123456789abcdef', source_ref: 'U2' } })
    expect(html).toContain('Reused from other (U2)')
    expect(html).not.toContain('0123456789ab')
    expect(render({ upload: { ...upload, source_ref: 'U2' } })).toContain('Reused from other (U2)')
    expect(render({ upload: { ...upload, source_redacted: true } })).toContain('Reused from another project')
  })
  it('puts notices before scenarios and explains blocked runs', () => {
    const html = render({ assignment: undefined, notice: 'Copied' })
    expect(html.indexOf('Copied')).toBeLessThan(html.indexOf('Scenarios'))
    expect(html).toContain('Upload firmware first.')
    expect(html).toContain('aria-describedby=')
  })
})
