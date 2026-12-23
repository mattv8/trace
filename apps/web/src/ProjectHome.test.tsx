import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { ProjectHome } from './ProjectHome.tsx'
import type { ProjectSummary } from './types'

const load = async () => new Blob()
const project: ProjectSummary = { name: 'board / one', revision: 'r' }

describe('ProjectHome', () => {
  it('links each supplied project once with an encoded destination', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[project]} load={load} focusName="" />)
    expect(html.match(/<a /g)).toHaveLength(1)
    expect(html).toContain('href="#/projects/board%20%2F%20one"')
    expect(html).toContain('1 project, most recently modified first')
    expect(html).toContain('No preview yet')
    expect(html).not.toContain('id="project-filter"')
    expect(html).not.toContain('data-project-owner')
    expect(html).not.toContain('project-card-meta')
  })
  it('shows hosted filters and metadata outside the single project link', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[
      { ...project, role: 'owner', general_access: 'viewer' },
      { name: 'shared', revision: 'r', role: 'viewer', access_source: 'direct', owner_name: 'Sam', member_count: 2 },
    ]} load={load} focusName="" accountMode notice="Info" noticeTone="info" />)
    expect(html).toContain('id="project-filter"')
    expect(html).toContain('All <span class="num project-filter-count">2</span>')
    expect(html).toContain('Mine <span class="num project-filter-count">1</span>')
    expect(html).toContain('Shared with me <span class="num project-filter-count">1</span>')
    expect(html).toContain('All members <span class="num project-filter-count">1</span>')
    expect(html).toContain('data-tone="info"')
    expect(html.match(/<a /g)).toHaveLength(2)
    expect(html).toContain('>board / one</a></h3><div class="project-card-meta" data-project-meta="board / one">')
    expect(html).toContain('data-project-owner="true">You')
    expect(html).toContain('data-project-owner="true">Sam')
    expect(html).toContain('data-project-access="true">All members can view')
    expect(html).toContain('data-project-access="true">Shared with 2')
  })
  it('shows an empty hosted state', () => {
    const html = renderToStaticMarkup(<ProjectHome projects={[]} load={load} focusName="" accountMode />)
    expect(html).toContain('id="project-list-empty"')
    expect(html).toContain('No projects available.')
  })
  it('renders render states, role, and schematic identification', () => {
    const preview = { job_id: null, revision: null, file: null, state: 'rendering' } as const
    const html = renderToStaticMarkup(<ProjectHome projects={[
      { ...project, role: 'editor', preview },
      { name: 'failed', revision: 'r', preview: { ...preview, state: 'failed' } },
      { name: 'schematic', revision: 'r', preview: { ...preview, job_id: 'j', file: 'schematic.svg', state: 'outdated' } },
    ]} load={load} focusName="" notice="Offline" />)
    expect(html).toContain('Rendering preview…')
    expect(html).toContain('Preview unavailable')
    expect(html).toContain('Editor')
    expect(html).toContain('Render out of date')
    expect(html).toContain('Schematic preview')
    expect(html).toContain('role="status"')
  })
})
