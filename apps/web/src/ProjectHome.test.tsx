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
