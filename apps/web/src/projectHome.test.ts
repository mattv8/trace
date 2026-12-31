import { describe, expect, it } from 'vitest'
import { HOME_RENDER_OPTIMISTIC_MS, canWriteProject, effectivePreviewState, emptyFilterMessage, homeRenderErrorMessage, matchesProjectFilter, modifiedLabel, projectAccessLabel, projectFilterCounts, projectOwnerLabel, pruneHomeRenderErrors, pruneQueuedHomeRenders, sortProjects, statusPills } from './projectHome'
import { ApiError } from './api'
import type { ProjectSummary } from './types'

const project = (name: string, modified_at?: string): ProjectSummary => ({ name, revision: 'r', modified_at })

describe('project home helpers', () => {
  it('filters projects and counts overlapping access', () => {
    const owned: ProjectSummary = { ...project('owned'), role: 'owner', access_source: 'direct', general_access: 'viewer' }
    const shared: ProjectSummary = { ...project('shared'), role: 'editor', access_source: 'direct', general_access: 'editor' }
    const workspace: ProjectSummary = { ...project('workspace'), role: 'viewer', access_source: 'workspace', general_access: 'viewer' }
    expect(projectFilterCounts([owned, shared, workspace, project('local')])).toEqual({ all: 4, mine: 1, shared: 1, workspace: 3 })
    expect(matchesProjectFilter(owned, 'shared')).toBe(false)
    expect(matchesProjectFilter(shared, 'shared')).toBe(true)
    expect(matchesProjectFilter(workspace, 'mine')).toBe(false)
    expect(matchesProjectFilter(project('local'), 'all')).toBe(true)
  })
  it('describes ownership, access, and empty filters', () => {
    const base = project('board')
    expect(projectOwnerLabel({ ...base, role: 'owner', owner_name: 'Sam' })).toBe('You')
    expect(projectOwnerLabel({ ...base, owner_name: 'Sam' })).toBe('Sam')
    expect(projectOwnerLabel(base)).toBe('')
    expect(projectAccessLabel({ ...base, general_access: 'editor', member_count: 3 })).toBe('All members can edit')
    expect(projectAccessLabel({ ...base, general_access: 'viewer' })).toBe('All members can view')
    expect(projectAccessLabel({ ...base, member_count: 2 })).toBe('Shared with 2')
    expect(projectAccessLabel({ ...base, member_count: 0 })).toBe('Private')
    expect(projectAccessLabel(base)).toBe('Private')
    expect(['all', 'mine', 'shared', 'workspace'].map(filter => emptyFilterMessage(filter as 'all' | 'mine' | 'shared' | 'workspace'))).toEqual([
      'No projects available.', 'No owned projects yet.', 'No projects are shared with you yet.', 'No projects are open to all Trace members.',
    ])
  })
  it('sorts valid dates newest first, then names, without mutation', () => {
    const items = [project('z'), project('b', '2024-01-01'), project('a', '2024-01-01'), project('c', 'invalid')]
    expect(sortProjects(items).map(item => item.name)).toEqual(['a', 'b', 'c', 'z'])
    expect(items[0].name).toBe('z')
  })
  it('labels relative dates and clock skew', () => {
    const now = new Date('2024-01-03T12:00:00Z')
    const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
    expect(modifiedLabel('2024-01-03T11:48:00Z', now)).toBe(relative.format(-12, 'minute'))
    expect(modifiedLabel('2024-01-02T12:00:00Z', now)).toBe(relative.format(-1, 'day'))
    expect(modifiedLabel('2024-01-04T12:00:00Z', now)).toBe('just now')
    expect(modifiedLabel(null, now)).toBe('')
  })
  it('formats older dates with an abbreviated month', () => {
    const date = new Date('2023-01-03T12:00:00Z')
    expect(modifiedLabel(date.toISOString(), new Date('2024-01-03T12:00:00Z')))
      .toBe(date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }))
  })
  it('chooses role and render state over schematic', () => {
    const base: ProjectSummary = { name: 'a', revision: 'r', role: 'viewer', preview: { job_id: 'j', revision: 'r', file: 'schematic.svg', state: 'outdated' } }
    expect(statusPills(base)).toEqual([{ text: 'Viewer', tone: 'neutral' }, { text: 'Render out of date', tone: 'warning', kind: 'render-status', actionable: false, renderState: 'outdated' }])
    expect(statusPills({ ...base, role: 'editor', preview: { ...base.preview!, state: 'rendering' } })).toEqual([{ text: 'Editor', tone: 'neutral' }, { text: 'Rendering', tone: 'info', kind: 'render-status', actionable: false, renderState: 'rendering' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'failed' } })).toEqual([{ text: 'Render failed', tone: 'fail', kind: 'render-status', actionable: true, renderState: 'failed' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'current' } })).toEqual([{ text: 'Schematic', tone: 'neutral' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'missing', file: null } })).toEqual([])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'current', file: 'iso.png' } })).toEqual([])
  })
  it('applies permissions and pending render overrides for every role', () => {
    const queued = { since: 1, previousJobId: null }
    for (const role of ['owner', 'editor', undefined, 'viewer'] as const) {
      for (const state of ['outdated', 'failed'] as const) {
        const item: ProjectSummary = { ...project('board'), role, preview: { job_id: null, revision: null, file: null, state } }
        expect(canWriteProject(item)).toBe(role !== 'viewer')
        expect(effectivePreviewState(item, false)).toBe(state)
        expect(statusPills(item).find(pill => pill.kind === 'render-status')?.actionable).toBe(role !== 'viewer')
        for (const options of [{ starting: true }, { queued }]) {
          expect(effectivePreviewState(item, !!options.starting, options.queued)).toBe('rendering')
          expect(statusPills(item, options).at(-1)).toEqual({ text: 'Rendering', tone: 'info', kind: 'render-status', actionable: false, renderState: 'rendering' })
        }
      }
    }
    expect(effectivePreviewState(project('none'), false)).toBeUndefined()
  })
  it('prunes queued renders only when server state advances or the guard expires', () => {
    const queued = { a: { since: 100, previousJobId: 'j' }, b: { since: 100, previousJobId: 'j' } }
    const item = (name: string, state: 'outdated' | 'failed' | 'rendering' | 'current', job_id = 'j'): ProjectSummary =>
      ({ ...project(name), preview: { state, job_id, revision: null, file: null } })
    for (const state of ['outdated', 'failed'] as const) {
      const result = pruneQueuedHomeRenders(queued, [item('a', state), item('b', state)], 101)
      expect(result.next).toBe(queued)
      expect(result.removed).toEqual([])
    }
    for (const updated of [item('a', 'rendering'), item('a', 'current'), item('a', 'failed', 'new')]) {
      expect(pruneQueuedHomeRenders(queued, [updated, item('b', 'failed')], 101)).toEqual({ next: { b: queued.b }, removed: ['a'] })
    }
    expect(pruneQueuedHomeRenders(queued, [item('b', 'failed')], 101).removed).toEqual(['a'])
    expect(pruneQueuedHomeRenders(queued, [item('a', 'failed'), item('b', 'failed')], 100 + HOME_RENDER_OPTIMISTIC_MS).removed).toEqual(['a', 'b'])
  })
  it('prunes resolved and missing errors while preserving identity when unchanged', () => {
    const errors = { a: 'error', b: 'error' }
    const item = (name: string, state: 'failed' | 'rendering' | 'current'): ProjectSummary =>
      ({ ...project(name), preview: { state, job_id: null, revision: null, file: null } })
    expect(pruneHomeRenderErrors(errors, [item('a', 'failed'), item('b', 'failed')])).toBe(errors)
    for (const state of ['rendering', 'current'] as const) expect(pruneHomeRenderErrors(errors, [item('a', state), item('b', 'failed')])).toEqual({ b: 'error' })
    expect(pruneHomeRenderErrors(errors, [item('b', 'failed')])).toEqual({ b: 'error' })
  })
  it('maps home render errors without exposing unrelated details', () => {
    expect(homeRenderErrorMessage(new ApiError(404, 'missing'))).toBe('That project is no longer available.')
    expect(homeRenderErrorMessage(new ApiError(409, 'Conflict details'))).toBe('Conflict details')
    for (const err of [new ApiError(409, ''), new ApiError(500, 'secret'), new Error('secret')]) {
      expect(homeRenderErrorMessage(err)).toBe('Couldn’t start the render. Try again.')
    }
  })
})
