import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { AgentPrompt } from './AgentPrompt'
import { FirmwareExceptions, isLatestRevision } from './FirmwareExceptions'
import type { FirmwareQualification } from './firmwareLive'
import type { Project } from './types'

vi.mock('./AgentPrompt', () => ({ AgentPrompt: vi.fn(() => null) }))

type Row = FirmwareQualification['rows'][number]

const row = (ref: string, status: string, overrides: Partial<Row> = {}): Row => ({
  ref, scenario: 'functional', image: 'fw.hex', status, detail: `${ref} ${status}`, exception: null, can_except: true, ...overrides,
})
const project = { name: 'board', revision: 'r2', history: ['r2', 'r1'], jobs: [] } as unknown as Project

function render(rows: Row[], onOpenLab?: () => void, error = '') {
  const qualification: FirmwareQualification = { status: 'blocked', rows, blockers: [], fingerprint: 'f', can_review: true }
  vi.mocked(AgentPrompt).mockClear()
  return renderToStaticMarkup(<FirmwareExceptions project={project}
    state={{ qualification, error, reload: () => undefined }} onOpenLab={onOpenLab} />)
}

describe('isLatestRevision', () => {
  it('is true only for the requested, loaded and newest revision', () => {
    expect(isLatestRevision(project, 'r2')).toBe(true)
    expect(isLatestRevision(project, 'r1')).toBe(false)
    expect(isLatestRevision({ ...project, revision: 'r1' } as Project, 'r1')).toBe(false)
  })
})

describe('FirmwareExceptions', () => {
  it('puts only the failed rows into the prompt', () => {
    const html = render([row('U1', 'pass'), row('U2', 'missing'), row('U3', 'fail'), row('U4', 'fail', { image: 'old.hex' })], () => undefined)
    expect(html).toContain('Open Firmware Lab →')
    expect(AgentPrompt).toHaveBeenCalledOnce()
    const { text, promptKind, idleLabel } = vi.mocked(AgentPrompt).mock.calls[0][0]
    expect([promptKind, idleLabel]).toEqual(['firmware', 'Copy prompt'])
    expect(text).toContain('U3 fail')
    expect(text).toContain('U4 fail')
    expect(text).not.toContain('U2')
    expect(text).not.toContain('U1')
  })

  it('leaves out the Lab button without a handler', () => {
    expect(render([row('U3', 'fail')])).not.toContain('Open Firmware Lab')
    expect(AgentPrompt).toHaveBeenCalledOnce()
  })

  it('shows only failed runs, and nothing without one', () => {
    const html = render([row('U2', 'missing'), row('U3', 'fail'), row('U3', 'fail')])
    expect(html).toContain('</span><span> × 2</span> U3 fail')
    expect(html).toContain('id="package-firmware-fail-note"')
    expect(html).not.toContain('U2')
    expect(render([row('U2', 'missing')])).toBe('')
  })

  it('reports why the runs could not be loaded', () => {
    const html = render([], undefined, 'Server unreachable')
    expect(html).toContain('Server unreachable')
    expect(html).toContain('>Retry<')
  })
})
