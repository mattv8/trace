import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { FirmwareExceptions, firmwareRowsShown } from './FirmwareExceptions'
import { chipsAccess, openChipRefs } from './Package.tsx'
import { initialChipsState } from './chips'
import type { FirmwareQualification } from './firmwareLive'
import type { createApi } from './api'
import type { Project } from './types'

type Row = FirmwareQualification['rows'][number]

const row = (ref: string, status: string, image = 'fw.hex'): Row => ({
  ref, scenario: 'functional', image, status, detail: `${ref} ${status}`, exception: null, can_except: true,
})

const rows = [
  row('U1', 'pass'), row('U3', 'unsupported'), row('U3', 'fail'), row('U4', 'missing'), row('U1', 'missing'),
]

describe('firmwareRowsShown', () => {
  it('leaves every row when no chips have loaded', () => {
    expect(firmwareRowsShown(rows, null)).toEqual(rows)
  })

  it('hides waiting chips rows that are not failures, keeps failures and microcontroller rows, and keeps the order', () => {
    expect(firmwareRowsShown(rows, ['U3', 'U4'])).toEqual([row('U1', 'pass'), row('U3', 'fail'), row('U1', 'missing')])
  })

  it('keeps the row that has an open exception form', () => {
    const open = row('U4', 'missing')
    expect(firmwareRowsShown(rows, ['U3', 'U4'], open)).toEqual([row('U1', 'pass'), row('U3', 'fail'), open, row('U1', 'missing')])
  })
})

describe('chipsAccess', () => {
  const project = { name: 'board', revision: 'r2', history: ['r2', 'r1'] } as unknown as Project

  it('gives viewers the viewer rule whatever the revision', () => {
    expect(chipsAccess(true, project, 'r2')).toBe('viewer')
    expect(chipsAccess(true, project, 'r1')).toBe('viewer')
  })

  it('writes on the latest revision and is older on any other', () => {
    expect(chipsAccess(false, project, 'r2')).toBe('write')
    expect(chipsAccess(false, project, 'r1')).toBe('older')
    expect(chipsAccess(false, { ...project, revision: 'r1' } as Project, 'r1')).toBe('older')
  })
})

describe('FirmwareExceptions waiting chips row', () => {
  const project = { name: 'board', revision: 'r2', history: ['r2'], jobs: [] } as unknown as Project
  const qualification: FirmwareQualification = {
    status: 'blocked', rows: [row('U1', 'pass'), row('U3', 'unsupported'), row('U3', 'fail')], blockers: [], fingerprint: 'f', can_review: false,
  }
  const state = { qualification, error: '', reload: () => undefined }
  const api = {} as ReturnType<typeof createApi>

  it('shows one waiting row with its count and a link to the chips, and keeps failures', () => {
    const html = renderToStaticMarkup(<FirmwareExceptions project={project} api={api} requestedRevision="r2" state={state} waitingRefs={['U3', 'U4', 'U6']} />)
    expect(html.match(/id="package-firmware-chips-waiting"/g)).toHaveLength(1)
    expect(html).toContain('3 chips wait for a statement in Chips without firmware.')
    expect(html).toContain('id="package-firmware-chips-goto"')
    expect(html).toContain('U3 fail')
    expect(html).not.toContain('U3 unsupported')
    expect(html).toContain('U1 pass')
  })

  it('uses the singular for one chip', () => {
    const html = renderToStaticMarkup(<FirmwareExceptions project={project} api={api} requestedRevision="r2" state={state} waitingRefs={['U3']} />)
    expect(html).toContain('1 chip waits for a statement in Chips without firmware.')
  })

  it('shows no waiting row while the chips have not loaded', () => {
    const html = renderToStaticMarkup(<FirmwareExceptions project={project} api={api} requestedRevision="r2" state={state} waitingRefs={null} />)
    expect(html).not.toContain('id="package-firmware-chips-waiting"')
    expect(html).toContain('U3 unsupported')
  })

  it('shows the failure policy only when a shown row failed', () => {
    const render = (items: Row[]) => renderToStaticMarkup(<FirmwareExceptions project={project} api={api} requestedRevision="r2" state={{ ...state, qualification: { ...qualification, rows: items } }} waitingRefs={['U3']} />)
    expect(render([row('U3', 'fail')])).toContain('<p id="package-firmware-fail-note" class="muted">Failed tests cannot be excepted; an identical passing test is required to clear a failure.</p>')
    expect(render([row('U3', 'unsupported')])).not.toContain('id="package-firmware-fail-note"')
  })
})

describe('firmware rows and the chips list', () => {
  it('keeps a row that has a recorded exception, even while its chip waits', () => {
    const excepted: Row = { ...row('U3', 'exception'), exception: { kind: 'risk', reason: 'Accepted.' }, can_except: false }
    expect(firmwareRowsShown([excepted], ['U3'])).toEqual([excepted])
  })

  it('takes the waiting refs only from a ready chips list', () => {
    const answer = { revision: 'r', catalog: { label: 'KiCad', version: null, available: true }, suppliers: [], stated: [], accepted: [], open: [{ ref: 'U3', mpn: 'X', value: 'X', can_declare: true, found: null, statement: null, note: null }] }
    expect(openChipRefs({ ...initialChipsState, load: 'loading', answer })).toBeNull()
    expect(openChipRefs({ ...initialChipsState, load: 'ready', answer })).toEqual(['U3'])
    expect(openChipRefs({ ...initialChipsState, load: 'ready', answer: null })).toBeNull()
  })
})
