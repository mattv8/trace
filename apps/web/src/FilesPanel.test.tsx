import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { canSignPackage, FilesPanel } from './FilesPanel'
import { packageView } from './package'
import type { createApi } from './api'
import type { useFirmwareQualification } from './FirmwareCoverage'
import type { useChips } from './useChips'
import type { Gate, Job, Project } from './types'

const revision = 'revision123456789'
const job = (id: string, files: string[], jobRevision = revision): Job => ({
  id, revision: jobRevision, kind: 'render', status: 'ready', findings: [], files,
})
const render = (jobs: Job[], withPackage = false, history = [revision]) => {
  const project: Project = { name: 'board', revision, history, design: { name: 'board', width: 40, height: 30, layers: 4, components: [] }, findings: [], jobs }
  return renderToStaticMarkup(<FilesPanel project={project} api={{} as ReturnType<typeof createApi>} firmware={{ qualification: null, error: '', reload: () => {} } as ReturnType<typeof useFirmwareQualification>} chips={{ state: { load: 'loading', answer: null }, actions: {} } as ReturnType<typeof useChips>} pkg={withPackage ? packageView(project) : null} requestedRevision={revision} busy={false} canWrite canSign onSign={async () => {}} onRunPackage={() => {}} onDownload={() => {}} onSelectRef={() => {}} />)
}

describe('FilesPanel', () => {
  it('permits only the owner on account servers and everyone locally', () => {
    expect(canSignPackage(false, undefined)).toBe(true)
    expect(canSignPackage(true, 'owner')).toBe(true)
    expect(canSignPackage(true, 'editor')).toBe(false)
    expect(canSignPackage(true, 'viewer')).toBe(false)
    expect(canSignPackage(true, undefined)).toBe(false)
  })
  it('merges runs without picker and preserves heading and source hooks', () => {
    const html = render([job('new', ['pcb.svg', 'pcb-F_Cu.svg']), job('old', ['pcb.svg', 'schematic.svg', 'pcbway-submission.zip'])])
    expect(html).toContain('aria-labelledby="files-title"')
    expect(html).toContain('id="files-title" class="page-title sr-only" tabindex="-1"')
    expect(html).toContain('<h3>Design files</h3>')
    expect(html).toContain('id="job-history-body"')
    expect(html).toContain('data-file-name="pcb.svg" data-job-id="new"')
    expect(html).toContain('data-file-name="schematic.svg" data-job-id="old"')
    expect(html.match(/data-file-name="pcb.svg"/g)).toHaveLength(1)
    expect(html).not.toContain('pcbway-submission.zip')
    for (const hook of ['popovertarget', 'id="job-list"', 'data-job-list-toggle', 'id="job-about"', 'data-job-row', 'data-job-kind']) expect(html).not.toContain(hook)
    const design = html.match(/<section class="job-file-group" data-file-group="design">[\s\S]*?<\/section>/)?.[0] ?? ''
    expect(design).toContain('schematic.svg')
    expect(design).toContain('pcb.svg')
    expect(design).not.toContain('>Ready</span>')
    expect(html).toMatch(/<details class="job-file-fold" data-file-group="layers"><summary>/)
  })

  it('shows non-ready status and manufacturing tag in headings', () => {
    const html = render([{ ...job('manufacture', ['board.gbr']), kind: 'manufacturing', status: 'partial' }], true)
    const group = html.match(/<section class="job-file-group" data-file-group="manufacturing">[\s\S]*?<\/section>/)?.[0] ?? ''
    expect(group).toContain('>Partial</span>')
    expect(group).toContain('data-variant="tag">review only</span>')
  })

  it('uses the signed-off package status in file groups', () => {
    const gate: Gate = { revision, job_id: 'manufacture', status: 'signed_off', steps: [], blockers: [], review_files: [], submission_files: [], points: [] }
    const html = render([{ ...job('manufacture', ['board.gbr']), kind: 'manufacturing', status: 'partial', gate }], true)
    const group = html.match(/<section class="job-file-group" data-file-group="manufacturing">[\s\S]*?<\/section>/)?.[0] ?? ''
    expect(group).toContain('data-status="pass">Signed off</span>')
    expect(group).not.toContain('>Partial</span>')
    const ready = render([{ ...job('manufacture', ['board.gbr']), kind: 'manufacturing', status: 'ready', gate }], true)
    expect(ready).toContain('data-status="pass">Signed off</span>')
  })

  it('shows a withdrawn package file group as stale', () => {
    const gate: Gate = { revision, job_id: 'manufacture', status: 'blocked', steps: [], blockers: [{ code: 'stale', message: 'Replaced', step: 'checks' }], review_files: [], submission_files: [] }
    const html = render([{ ...job('manufacture', ['board.gbr']), kind: 'manufacturing', status: 'partial', gate }], true)
    const group = html.match(/<section class="job-file-group" data-file-group="manufacturing">[\s\S]*?<\/section>/)?.[0] ?? ''
    expect(group).toContain('data-status="warning">Stale</span>')
  })

  it('combines fallback and pending without suggesting another run', () => {
    const html = render([{ ...job('pending', []), status: 'queued' }, job('old', ['pcb.svg'], 'older-revision123')])
    expect(html).toContain('id="job-files-fallback"')
    expect(html).toContain('<span class="mono">older-revisi</span>')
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
