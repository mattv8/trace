import { describe, expect, it } from 'vitest'
import { isLatestRevision } from './FirmwareExceptions'
import type { Project } from './types'

describe('isLatestRevision', () => {
  it('is true only for the requested, loaded and newest revision', () => {
    const project = { name: 'board', revision: 'r2', history: ['r2', 'r1'], jobs: [] } as unknown as Project
    expect(isLatestRevision(project, 'r2')).toBe(true)
    expect(isLatestRevision(project, 'r1')).toBe(false)
    expect(isLatestRevision({ ...project, revision: 'r1' } as Project, 'r1')).toBe(false)
  })
})
