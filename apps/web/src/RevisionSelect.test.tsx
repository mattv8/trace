import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { formatRevision, formatRevisionDate, RevisionSelect, RevisionText, revisionLabel, revisionName, revisionOptions } from './RevisionSelect'
import type { Project } from './types'

afterEach(() => vi.useRealTimers())

const history = Array.from({ length: 15 }, (_, index) => `abcdef0123456789abcdef01234567${index.toString(16).padStart(2, '0')}`)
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

  it('numbers revisions from oldest to newest', () => {
    expect(revisionName(history, history[14])).toBe('Rev. 1')
    expect(revisionName(history, history[0])).toBe('Rev. 15')
    expect(revisionName(history, history[1])).toBe('Rev. 14')
    expect(revisionName(history, 'unknown')).toBe('Unlisted revision')
  })

  it('distinguishes missing, unavailable and localized creation times', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 6, 1))
    expect(formatRevisionDate()).toBeNull()
    expect(formatRevisionDate(null)).toBe('Creation time unavailable')
    expect(formatRevisionDate('invalid')).toBe('Creation time unavailable')
    const year = new Date().getFullYear()
    const current = new Date(year, 5, 15, 12, 34)
    const past = new Date(year - 1, 5, 15, 12, 34)
    const options = { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' } as const
    expect(formatRevisionDate(current.toISOString())).toBe(current.toLocaleString(undefined, options))
    expect(formatRevisionDate(past.toISOString())).toBe(past.toLocaleString(undefined, { ...options, year: 'numeric' }))
  })

  it('formats labels with available metadata without exposing identifiers', () => {
    const date = formatRevisionDate(project.revision_created_at![history[2]])
    expect(revisionLabel(history[2], project.revision_created_at![history[2]], history)).toBe(`Rev. 13 (${date})`)
    expect(revisionLabel(history[1], null, history)).toBe('Rev. 14 (Creation time unavailable)')
    expect(revisionLabel(history[0], undefined, history)).toBe('Rev. 15')
    expect(revisionLabel(history[0])).toBe('Unlisted revision')
    expect(formatRevision(project, history[2])).toBe(`Rev. 13 (${date})`)
    expect(formatRevision(project, history[0])).toBe('Rev. 15')
    expect(formatRevision(null, history[0])).toBe('Unlisted revision')
    expect(formatRevision(undefined, history[0])).toBe('Unlisted revision')
  })

  it('renders revision text with optional explicit numbering', () => {
    expect(renderToStaticMarkup(<RevisionText meta={project} revision={history[1]} />)).toBe('<span class="mono">Rev. 14</span> (Creation time unavailable)')
    expect(renderToStaticMarkup(<RevisionText revision="unknown" number={2} />)).toBe('<span class="mono">Rev. 2</span>')
    expect(renderToStaticMarkup(<RevisionText revision="unknown" number={null} />)).toBe('<span class="mono">Unlisted revision</span>')
  })

  it.each([false, true])('retains older selection and hint with compare=%s', compare => {
    const html = renderToStaticMarkup(<RevisionSelect project={project} value={history[14]} onChange={() => {}} compare={compare} />)
    expect(html).toContain(`aria-label="${compare ? 'Compare' : 'Revision'}"`)
    expect(html).toContain(`value="${history[14]}" selected=""`)
    expect(html).toContain(`value="__older_history_hint__" disabled="">${compare ? 'Choose older comparisons in Revisions' : 'Choose older revisions in Inspect'}`)
    expect(html).toContain('Creation time unavailable')
    expect(html.match(/<option /g)).toHaveLength(compare ? 12 : 11)
    if (compare) expect(html).not.toContain(`value="${history[0]}"`)
    const labels = [...html.matchAll(/<option[^>]*>(.*?)<\/option>/g)].map(match => match[1])
    for (const label of labels) {
      for (const revision of history) expect(label).not.toContain(revision.slice(0, 12))
    }
  })
})
