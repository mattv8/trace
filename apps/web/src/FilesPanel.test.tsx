import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { FilesPanel } from './FilesPanel'
import type { createApi } from './api'
import type { useFirmwareQualification } from './FirmwareExceptions'
import type { useChips } from './useChips'
import type { Job, Project } from './types'

const revision = 'revision123456789'
const job = (id: string, files: string[], jobRevision = revision): Job => ({
  id, revision: jobRevision, kind: 'render', status: 'ready', findings: [], files,
})
const render = (jobs: Job[]) => {
  const project: Project = { name: 'board', revision, history: [revision], design: { name: 'board', width: 40, height: 30, layers: 4, components: [] }, findings: [], jobs }
  return renderToStaticMarkup(<FilesPanel project={project} api={{} as ReturnType<typeof createApi>} firmware={{} as ReturnType<typeof useFirmwareQualification>} chips={{} as ReturnType<typeof useChips>} pkg={null} requestedRevision={revision} busy={false} canWrite onRunPackage={() => {}} onDownload={() => {}} onSelectRef={() => {}} />)
}

describe('FilesPanel', () => {
  it('labels its heading and shows the default job and current rows without revision', () => {
    const html = render([job('new-job-123456', ['pcb.svg']), job('old-job', ['schematic.svg'], 'older-revision')])
    expect(html).toContain('aria-labelledby="files-title"')
    expect(html).toContain('id="files-title" class="page-title sr-only" tabindex="-1"')
    expect(html).toContain('id="job-history-body"')
    expect(html).toContain('data-job-id="new-job-123456"')
    expect(html).toContain('>job</span> <span class="mono">new-job-1234</span>')
    const currentRow = html.match(/data-job-row="new-job-123456"[\s\S]*?<\/button>/)?.[0]
    expect(currentRow).not.toContain(revision.slice(0, 12))
  })
})
