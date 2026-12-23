import { describe, expect, it } from 'vitest'
import { emptyFilterMessage, matchesProjectFilter, modifiedLabel, projectAccessLabel, projectFilterCounts, projectOwnerLabel, sortProjects, statusPills } from './projectHome'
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
    expect(modifiedLabel('2024-01-03T11:48:00Z', now)).toBe('12 minutes ago')
    expect(modifiedLabel('2024-01-02T12:00:00Z', now)).toBe('yesterday')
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
    expect(statusPills(base)).toEqual([{ text: 'Viewer', tone: 'neutral' }, { text: 'Render out of date', tone: 'warning' }])
    expect(statusPills({ ...base, role: 'editor', preview: { ...base.preview!, state: 'rendering' } })).toEqual([{ text: 'Editor', tone: 'neutral' }, { text: 'Rendering', tone: 'info' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'failed' } })).toEqual([{ text: 'Render failed', tone: 'fail' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'current' } })).toEqual([{ text: 'Schematic', tone: 'neutral' }])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'missing', file: null } })).toEqual([])
    expect(statusPills({ ...base, role: 'owner', preview: { ...base.preview!, state: 'current', file: 'iso.png' } })).toEqual([])
  })
})
