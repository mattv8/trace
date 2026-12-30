import type { ComponentProps, ReactElement, ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { FilesPanel } from './FilesPanel'
import { packageView, retryAdvice, type PackageView } from './package'
import type { Job, Project } from './types'

const revision = 'revision123456789'
const job = (id: string, files: string[], jobRevision = revision): Job => ({
  id, revision: jobRevision, kind: 'render', status: 'ready', findings: [], files,
})
const projectWith = (jobs: Job[], history = [revision]): Project => ({ name: 'board', revision, history, design: { name: 'board', width: 40, height: 30, layers: 4, components: [] }, findings: [], jobs })
const render = (jobs: Job[], withPackage = false, history = [revision], canWrite = true) => {
  const project = projectWith(jobs, history)
  return renderToStaticMarkup(<FilesPanel project={project} pkg={withPackage ? packageView(project) : null} requestedRevision={revision} busy={false} canWrite={canWrite} onDownload={() => {}} />)
}

const view = (overrides: Partial<PackageView> = {}): PackageView => ({
  state: 'idle', summary: '', jobId: 'package-job', steps: [], blockers: [], submissionFiles: [], reviewFiles: [], ...overrides,
})
const eligible = view({ state: 'eligible', submissionFiles: ['manufacturing-submission.zip'], reviewFiles: ['manufacturing-review.zip'] })
type CardOptions = Partial<ComponentProps<typeof FilesPanel>>
const panel = (options: CardOptions = {}) => <FilesPanel project={projectWith([job('design', ['pcb.svg'])])} pkg={view()} requestedRevision={revision} busy={false} canWrite onDownload={() => {}} {...options} />
const renderCard = (options: CardOptions = {}) => renderToStaticMarkup(panel(options)).match(/<section id="files-package-card"[\s\S]*?<\/section>/)?.[0] ?? ''

type ElementProps = { id?: string; children?: ReactNode; onClick?: () => void; 'data-package-file'?: string }
/** Finds an element below the package card by expanding its hook-free components. */
function findElement(node: ReactNode, matches: (props: ElementProps) => boolean): ReactElement<ElementProps> | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findElement(child, matches)
      if (found) return found
    }
    return undefined
  }
  if (!node || typeof node !== 'object' || !('props' in node)) return undefined
  const element = node as ReactElement<ElementProps>
  if (typeof element.type === 'function') return findElement((element.type as (props: ElementProps) => ReactNode)(element.props), matches)
  return matches(element.props) ? element : findElement(element.props.children, matches)
}
function click(options: CardOptions, matches: (props: ElementProps) => boolean) {
  let tree: ReactNode
  // FilesPanel holds state, so its own output is captured during a server render.
  const Capture = () => { tree = FilesPanel(panel(options).props); return null }
  renderToStaticMarkup(<Capture />)
  const button = findElement(tree, matches)
  expect(button).toBeDefined()
  button?.props.onClick?.()
}

describe('Manufacturing package card', () => {
  it('is left out without a package view', () => {
    expect(renderCard({ pkg: null })).toBe('')
  })

  it('offers only the submission download when eligible', () => {
    const html = renderCard({ pkg: eligible })
    expect(html).toContain('<span class="badge" data-status="pass" data-variant="tag">Ready</span>')
    expect(html).toContain('Download manufacturing-submission.zip')
    expect(html).toContain('Trace places no order. Verify the package before fabrication.')
    expect(html).not.toContain('Prototype only')
    expect(html).not.toContain('manufacturing-review.zip')
    expect(html.match(/<button/g)).toHaveLength(1)
    expect(renderCard({ pkg: eligible, disabled: true })).toContain('Download manufacturing-submission.zip')
  })

  it('states the manufacturing target and marks the default one', () => {
    const html = renderCard({ pkg: eligible })
    expect(html).toContain('data-package-scope="assembly"')
    const target = html.match(/<p id="files-package-target"[\s\S]*?<\/p>/)?.[0] ?? ''
    expect(target).toContain('<span>Generic</span>')
    expect(target).toContain('<span>Fabrication &amp; assembly</span>')
    expect(target).toContain('<span>Default</span>')
  })

  it('names the vendor of a generic target without the default marker', () => {
    const base = projectWith([])
    const project = { ...base, design: { ...base.design, fabrication: { profile: 'generic' as const, scope: 'bare_board' as const, vendor: 'Acme Boards' } } }
    const html = renderCard({ pkg: eligible, project })
    expect(html).toContain('data-package-scope="bare_board"')
    const target = html.match(/<p id="files-package-target"[\s\S]*?<\/p>/)?.[0] ?? ''
    expect(target).toContain('<span>Generic</span>')
    expect(target).toContain('<span>Acme Boards</span>')
    expect(target).toContain('<span>Bare board</span>')
    expect(target).not.toContain('Default')
  })

  it('says which profile an eligible package was checked against, never a vendor confirmation', () => {
    const base = projectWith([])
    const project = { ...base, design: { ...base.design, fabrication: { profile: 'pcbway' as const, scope: 'assembly' as const, vendor: null } } }
    const html = renderCard({ pkg: eligible, project })
    const disclaimer = html.match(/<p id="files-package-disclaimer"[\s\S]*?<\/p>/)?.[0] ?? ''
    expect(disclaimer).toContain('Checked against Trace&#x27;s PCBWay profile, not confirmed by PCBWay.')
  })

  it('shows the number of exceptions on a ready package', () => {
    const decision = { id: 'd', item_id: 's', kind: 'risk' as const, reason: 'Known', author: { kind: 'person' as const }, created: '', revision }
    const gateDecisions = { revision, fingerprint: 'f', history: [decision], items: [{ id: 's', kind: 'simulation' as const, title: 'Warning', detail: '', decision }] }
    expect(renderCard({ pkg: { ...eligible, gateDecisions } })).toContain('1 exception')
  })

  it('withholds the download without a blocker while the firmware state loads', () => {
    const html = renderCard({ pkg: { ...eligible, submissionFiles: [], checkingFirmware: true } })
    expect(html).toContain('<span class="badge" data-status="info" data-variant="tag">Checking…</span>')
    expect(html).not.toContain('<button')
  })

  it('withholds build and download while decisions load or fail', () => {
    for (const state of ['idle', 'eligible'] as const) {
      const loading = renderCard({ pkg: view({ state, decisionStatus: 'loading', submissionFiles: ['manufacturing-submission.zip'] }) })
      expect(loading).toContain('Checking…')
      expect(loading).not.toContain('<button')
      const error = renderCard({ pkg: view({ state, decisionStatus: 'error', submissionFiles: ['manufacturing-submission.zip'] }) })
      expect(error).toContain('Locked')
      expect(error).toContain('Resolve in Checks')
      expect(error).not.toContain('Download manufacturing-submission.zip')
      expect(error).not.toContain('Build manufacturing package')
    }
  })

  it('has one primary download when there are several files', () => {
    const html = renderCard({ pkg: { ...eligible, submissionFiles: ['a.zip', 'b.zip'] } })
    expect(html.match(/data-variant="primary"/g)).toHaveLength(1)
    expect(html).toMatch(/data-variant="secondary"[^>]*>Download b\.zip/)
  })

  it('downloads the package from its own job', () => {
    const onDownload = vi.fn()
    click({ pkg: eligible, onDownload }, props => props['data-package-file'] === 'manufacturing-submission.zip')
    expect(onDownload).toHaveBeenCalledExactlyOnceWith('package-job', 'manufacturing-submission.zip')
  })

  it('names the prototype limit of a first article', () => {
    const html = renderCard({ pkg: { ...eligible, release: 'first_article', submissionFiles: ['manufacturing-first-article.zip'] } })
    expect(html).toContain('Download manufacturing-first-article.zip')
    expect(html).toContain('Prototype only — not for production.')
  })

  it('offers no action while a package is building', () => {
    for (const options of [{ pkg: view({ state: 'running' }) }, { busy: true }, { busy: true, canBuildPackage: false }, { busy: true, pkg: eligible }]) {
      const html = renderCard(options)
      expect(html).toContain('<span class="badge" data-status="info" data-variant="tag">Building…</span>')
      expect(html).not.toContain('<button')
    }
  })

  it.each<[string, CardOptions, string]>([
    ['a blocked gate', { pkg: view({ state: 'blocked', reviewFiles: ['manufacturing-review.zip'] }) }, 'Locked'],
    ['a closed build', { canBuildPackage: false }, 'Locked'],
    ['blockers', { canBuildPackage: false, openBlockerCount: 3 }, 'Locked</span><span id="files-package-open-count" class="muted">3 blockers'],
    ['one blocker', { canBuildPackage: false, openBlockerCount: 1 }, 'Locked</span><span id="files-package-open-count" class="muted">1 blocker<'],
  ])('only leads to Checks for %s', (_name, options, state) => {
    const html = renderCard(options)
    expect(html).toContain(`<span class="badge" data-status="fail" data-variant="tag">${state}`)
    expect(html).toContain('id="files-open-checks"')
    expect(html).toContain('Resolve in Checks')
    expect(html.match(/<button/g)).toHaveLength(1)
    expect(html.match(/data-variant="primary"/g)).toHaveLength(1)
    expect(html).not.toContain('Build')
    expect(html).not.toContain('manufacturing-review.zip')
  })

  it('builds a production package when nothing is open', () => {
    for (const state of ['idle', 'stale'] as const) {
      const html = renderCard({ pkg: view({ state }), canBuildPackage: true, openBlockerCount: 2 })
      expect(html).toContain('<span class="badge" data-status="info" data-variant="tag">Ready to build</span>')
      expect(html).toContain('Build manufacturing package')
      expect(html).not.toContain('disabled')
      expect(html).not.toContain('2 blockers')
    }
    const onRunPackage = vi.fn()
    click({ onRunPackage }, props => props.id === 'files-build-package')
    expect(onRunPackage).toHaveBeenCalledExactlyOnceWith('production')
  })

  it('keeps the build in place but disabled while another job starts', () => {
    const html = renderCard({ disabled: true })
    expect(html).toMatch(/<button id="files-build-package"[^>]* disabled=""/)
    expect(html).toContain('Ready to build')
    expect(html).not.toContain('Building…')
  })

  it('disables the build with a visible reason for viewers and older revisions', () => {
    const viewer = renderCard({ canWrite: false })
    const older = renderCard({ project: projectWith([], ['newer-revision', revision]) })
    for (const html of [viewer, older]) {
      expect(html).toMatch(/<button id="files-build-package"[^>]* disabled=""[^>]*aria-describedby="files-build-disabled-reason"/)
      expect(html).toContain('<p id="files-build-disabled-reason" class="muted">')
    }
    expect(viewer).toContain('Viewers cannot build packages.')
    expect(older).toContain('Viewing an older revision.')
  })

  it('builds production without a first-article sign-off', () => {
    expect(renderCard()).not.toContain('Post-build sign-off')
    const onRunPackage = vi.fn()
    click({ onRunPackage }, props => props.id === 'files-build-package')
    expect(onRunPackage).toHaveBeenCalledExactlyOnceWith('production')
  })

  it('opens the package stage of Checks', () => {
    for (const options of [{ canBuildPackage: false }, { pkg: view({ state: 'blocked' }) }]) {
      const onOpenChecks = vi.fn()
      click({ ...options, onOpenChecks }, props => props.id === 'files-open-checks')
      expect(onOpenChecks).toHaveBeenCalledExactlyOnceWith('package')
    }
  })
})

describe('FilesPanel', () => {
  it('only suggests retry for transient stops other than timeout and exit', () => {
    for (const [kind, transient, retry] of [['memory', true, true], ['memory', false, false], ['timeout', true, false], ['exit', true, false]] as const) {
      const failed: Job = { ...job('failed', []), kind: 'preview', status: 'failed', termination: { kind, transient, step: 'render' } }
      expect(render([failed]).includes('Run it again.')).toBe(retry)
    }
  })
  it('shows a historical sign-off with no recorded signer', () => {
    const signed = {
      ...job('anonymous', []), kind: 'manufacturing',
      gate: { sign_off: { name: null, at: '2025-01-02T03:04:05+00:00', note: 'Historical note' } },
    } as Job
    const html = render([signed])
    expect(html).toContain('data-sign-off-job-id="anonymous"')
    expect(html).toContain('Name not recorded')
    expect(html).toContain('<time dateTime="2025-01-02T03:04:05+00:00">')
    expect(html).toContain('Historical note')
  })

  it('shows earlier sign-offs for the viewed revision even when superseded and without files', () => {
    const signed = (id: string, jobRevision: string, note: string): Job => ({
      ...job(id, [], jobRevision), kind: 'manufacturing',
      gate: { sign_off: { name: 'Owner', at: '2025-01-02T03:04:05+00:00', note } } as Job['gate'],
    })
    const html = render([job('new', []), signed('old', revision, 'First\nSecond'), signed('blank', revision, ''), signed('other', 'another', 'excluded')], false, [revision], false)
    expect(html).toContain('Earlier owner sign-offs')
    expect(html).toContain('Historical record only. Does not authorize submission.')
    expect(html).toContain('data-sign-off-job-id="old"')
    expect(html).toContain('First\nSecond')
    expect(html).toContain('No note recorded')
    expect(html).toContain('<time dateTime="2025-01-02T03:04:05+00:00">')
    expect(html).not.toContain('excluded')
    expect(html).not.toContain('Download')
    expect(render([job('ordinary', [])])).not.toContain('Earlier owner sign-offs')
    const invalid = signed('invalid', revision, '')
    invalid.gate!.sign_off!.at = 'not a date'
    expect(render([invalid])).not.toContain('Earlier owner sign-offs')
  })
  it('merges runs without picker and preserves heading and source hooks', () => {
    const html = render([job('new', ['pcb.svg', 'pcb-F_Cu.svg']), job('old', ['pcb.svg', 'schematic.svg', 'manufacturing-submission.zip'])])
    expect(html).toContain('aria-labelledby="files-title"')
    expect(html).toContain('id="files-title" class="page-title sr-only" tabindex="-1"')
    expect(html).toContain('<h3>Design files</h3>')
    expect(html).toContain('id="job-history-body"')
    expect(html).toContain('data-file-name="pcb.svg" data-job-id="new"')
    expect(html).toContain('data-file-name="schematic.svg" data-job-id="old"')
    expect(html.match(/data-file-name="pcb.svg"/g)).toHaveLength(1)
    expect(html).not.toContain('manufacturing-submission.zip')
    for (const hook of ['popovertarget', 'id="job-list"', 'data-job-list-toggle', 'id="job-about"', 'data-job-row', 'data-job-kind']) expect(html).not.toContain(hook)
    const design = html.match(/<section class="job-file-group" data-file-group="design">[\s\S]*?<\/section>/)?.[0] ?? ''
    expect(design).toContain('schematic.svg')
    expect(design).toContain('pcb.svg')
    expect(design).not.toContain('>Ready</span>')
    expect(html).toMatch(/<details class="job-file-fold" data-file-group="layers"><summary>/)
  })

  it('keeps group headings to a label and count unless the source failed', () => {
    const manufacturing = (status: Job['status']): Job => ({ ...job('manufacture', ['board.gbr', 'manufacturing-review.zip']), kind: 'manufacturing', status })
    const heading = (status: Job['status']) => render([manufacturing(status)], true).match(/data-file-group="manufacturing"><h4[^>]*>([\s\S]*?)<\/h4>/)?.[1]
    const labelAndCount = '<span>Manufacturing</span><span class="badge" data-status="neutral" data-variant="count">1</span>'
    expect(heading('ready')).toBe(labelAndCount)
    expect(heading('partial')).toBe(labelAndCount)
    expect(heading('failed')).toBe(`${labelAndCount}<span class="badge" data-status="fail">Failed</span>`)
  })

  it('leaves package archives out of the design files', () => {
    const archives: Job = { ...job('manufacture', ['manufacturing-review.zip', 'manufacturing-submission.zip', 'manufacturing-first-article.zip']), kind: 'manufacturing', status: 'partial' }
    const html = render([archives, job('design', ['pcb.svg'])], true)
    expect(html).not.toContain('manufacturing-')
    expect(html).not.toContain('data-file-group="manufacturing"')
    expect(html).toContain('data-file-name="pcb.svg"')
    expect(render([archives], true)).toContain('No files available.')
  })

  it('stacks its panels in one column without resize handles', () => {
    const html = renderToStaticMarkup(panel())
    expect(html.indexOf('id="files-package-card"')).toBeLessThan(html.indexOf('id="job-history"'))
    expect(html).not.toContain('role="separator"')
    expect(html).not.toContain('id="package-panel"')
  })

  it('combines fallback and pending without suggesting another run', () => {
    const html = render([{ ...job('pending', []), status: 'queued' }, job('old', ['pcb.svg'], 'older-revision123')])
    expect(html).toContain('id="job-files-fallback"')
    expect(html).toContain('From <span class="mono">Unlisted revision</span>.')
    expect(html).not.toContain('older-revisi')
    expect(html).toContain('Files for this revision appear when the job finishes.')
    expect(html).not.toContain('id="job-files-pending"')
    expect(html).not.toContain('Update renders to generate files for this revision.')
    expect(html.indexOf('id="job-files-fallback"')).toBeLessThan(html.indexOf('data-file-name="pcb.svg"'))
  })

  it('keeps separate fallback-only and pending-only wording', () => {
    const fallback = render([job('old', ['pcb.svg'], 'older-revision123')])
    expect(fallback).toContain('id="job-files-fallback"')
    expect(fallback).toContain('Update renders to generate files for this revision.')
    expect(fallback).not.toContain('id="job-files-pending"')
    const pending = render([{ ...job('pending', []), status: 'running' }, job('ready', ['pcb.svg'])])
    expect(pending).toContain('id="job-files-pending"')
    expect(pending).toContain('Files appear when the job finishes.')
    expect(pending).not.toContain('id="job-files-fallback"')
  })

  it('shows failed runs without contributed files above available files', () => {
    const failed = { ...job('failed', []), kind: 'preview', status: 'failed' } as Job
    const html = render([failed, { ...job('ready', ['pcb.svg']), kind: 'preview' }])
    expect(html).toContain('<p class="job-files-failed" data-failed-run="preview"><span class="badge" data-status="fail">Failed</span> The latest Preview run produced no files.</p>')
    expect(html.indexOf('data-failed-run="preview"')).toBeLessThan(html.indexOf('data-file-name="pcb.svg"'))
    expect(render([{ ...failed, files: ['pcb.svg'] }])).not.toContain('data-failed-run')
    expect(render([failed])).toContain('data-failed-run="preview"')
  })

  it('shows the appropriate empty states', () => {
    expect(render([])).toContain('No jobs yet. Update renders to generate files.')
    expect(render([], false, ['newer-revision', revision])).toContain('No files were generated for this revision.')
    expect(render([job('empty', [])])).toContain('No files available.')
    const pending = render([{ ...job('pending', []), status: 'running' }])
    expect(pending).toContain('Files appear when the job finishes.')
    expect(pending).not.toContain('No files available.')
  })
})

describe('failed run advice and the package card', () => {
  it('gives a timeout the same advice as the Checks tab', () => {
    const failed = (retryAdvised: boolean) => ({ ...job('failed', []), kind: 'preview', status: 'failed', termination: { kind: 'timeout', transient: false, step: 'render', retry_advised: retryAdvised } }) as Job
    const advice = retryAdvice({ kind: 'timeout', transient: false, step: 'render', retry_advised: true })
    expect(render([failed(true)])).toContain(advice?.text ?? '')
    expect(render([failed(true)])).not.toContain('Run it again.')
    expect(render([failed(false)])).not.toEqual(render([failed(true)]))
  })

  it('never lists the blockers of the release package', () => {
    const html = renderCard({ pkg: view({ state: 'blocked', blockers: [{ code: 'gap', message: 'Simulation gap text', step: 'simulation' }] }), openBlockerCount: 1 })
    expect(html).toContain('1 blocker')
    expect(html).not.toContain('Simulation gap text')
  })
})
