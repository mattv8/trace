import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { RevisionSelect, revisionLabel, revisionOptions } from './RevisionSelect'
import type { Project } from './types'

const history = Array.from({ length: 15 }, (_, index) => `revision-${String(index).padStart(2, '0')}`)
const project: Project = {
  name: 'board', revision: history[0], history, findings: [], jobs: [],
  design: { name: 'board', width: 1, height: 1, layers: 2, components: [] },
  revision_created_at: { [history[1]]: null, [history[2]]: '2020-01-03T12:34:00Z' },
}

describe('revision options', () => {
  it('keeps the newest nine and an older selection in the last slot', () => {
    expect(revisionOptions(history, history[14])).toEqual([...history.slice(0, 9), history[14]])
    expect(revisionOptions(history, 'not-in-history')).toEqual(history.slice(0, 10))
  })

  it('distinguishes missing metadata, unavailable time and a localized absolute time', () => {
    expect(revisionLabel('abcdefghijklm')).toBe('abcdefghijkl')
    expect(revisionLabel('abcdefghijklm', null)).toBe('abcdefghijkl, Creation time unavailable')
    expect(revisionLabel('abcdefghijklm', 'invalid')).toBe('abcdefghijkl, Creation time unavailable')
    const label = revisionLabel('abcdefghijklm', '2020-01-03T12:34:00Z')
    expect(label).toContain('2020')
    expect(label).toContain(new Date('2020-01-03T12:34:00Z').toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }))
  })

  it('excludes the viewed revision before limiting compare choices', () => {
    const html = renderToStaticMarkup(<RevisionSelect project={project} value={history[14]} onChange={() => {}} compare />)
    expect(html).not.toContain(`value="${history[0]}"`)
    expect(html).toContain(`value="${history[14]}"`)
    expect(html).toContain('Creation time unavailable')
    expect(html.match(/<option /g)).toHaveLength(12)
  })
})
