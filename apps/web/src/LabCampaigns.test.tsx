import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { CampaignList } from './LabCampaigns'
import { createApi, type LabCampaign } from './api'

const campaign: LabCampaign = {
  id: 'campaign-1', revision: 'rev', total: 2, completed: 1, status: 'fail',
  cases: [{ bench: 'supply', corner: 'hot', status: 'fail' }, { bench: 'supply', corner: 'cold', status: 'missing' }],
}
const render = (canWrite: boolean, stale = false) => renderToStaticMarkup(
  <CampaignList campaigns={[campaign]} canWrite={canWrite} staleRevision={stale} busy={false} onRun={() => {}} onRefresh={() => {}} />,
)

describe('campaign progress', () => {
  afterEach(() => vi.unstubAllGlobals())
  it('hides absent campaigns and shows case statuses in a collapsed disclosure', () => {
    expect(renderToStaticMarkup(<CampaignList campaigns={[]} canWrite staleRevision={false} busy={false} onRun={() => {}} onRefresh={() => {}} />)).toBe('')
    const html = render(true)
    expect(html).toContain('1 / 2')
    expect(html).toContain('hot')
    expect(html).toContain('Fail')
    expect(html).toContain('cold')
    expect(html).toMatch(/<li data-campaign-case="supply:hot">/)
    expect(html).toMatch(/<li data-campaign-case="supply:cold">/)
    expect(html).toMatch(/<div class="lab-campaign-actions"><button[^>]*>Refresh progress<\/button><button[^>]*>Run remaining batch<\/button><\/div>/)
    expect(html).not.toMatch(/<details[^>]* open/)
  })

  it('lets writers resume against the original revision even after a new save', () => {
    expect(render(false)).not.toContain('Run remaining batch')
    expect(render(true)).toContain('Run remaining batch')
    expect(render(true, true)).not.toMatch(/disabled=""[^>]*>Run remaining batch/)
  })

  it('uses revision-scoped reads and encoded batch requests', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ campaigns: [campaign] })))
      .mockResolvedValueOnce(new Response(JSON.stringify(campaign)))
    vi.stubGlobal('fetch', fetch)
    const api = createApi('')
    expect(await api.labCampaigns('board/name', 'rev 1')).toEqual([campaign])
    expect(await api.labCampaignRun('board/name', 'campaign/1')).toEqual(campaign)
    expect(fetch.mock.calls[0][0]).toBe('/api/projects/board%2Fname/campaigns?revision=rev%201')
    expect(fetch.mock.calls[1][0]).toBe('/api/projects/board%2Fname/campaigns/campaign%2F1/run')
    expect(fetch.mock.calls[1][1]).toMatchObject({ method: 'POST', headers: { 'X-Trace-Request': '1' } })
  })
})
