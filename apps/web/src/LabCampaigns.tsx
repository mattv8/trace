import { useEffect, useRef, useState } from 'react'
import { ApiError, type createApi, type LabCampaign } from './api'

type ListProps = {
  campaigns: LabCampaign[]
  canWrite: boolean
  staleRevision: boolean
  busy: boolean
  onRun: (id: string) => void
  onRefresh: () => void
}

const statusWords = { incomplete: 'Incomplete', missing: 'Missing', running: 'Running', pass: 'Pass', fail: 'Fail', unknown: 'Unknown' }

export function CampaignList({ campaigns, canWrite, staleRevision, busy, onRun, onRefresh }: ListProps) {
  if (!campaigns.length) return null
  return <section id="lab-campaigns" aria-label="Campaign progress">
    {campaigns.map(campaign => <details className="lab-campaign" data-campaign-id={campaign.id} key={campaign.id}>
      <summary>Campaign <span className="mono" title={campaign.id}>{campaign.id.slice(0, 10)}</span>: {campaign.completed} / {campaign.total} <span className="badge" data-status={campaign.status}>{statusWords[campaign.status]}</span></summary>
      <div className="lab-campaign-body">
        <ul aria-label={`Cases in campaign ${campaign.id}`}>
          {campaign.cases.map(item => <li key={JSON.stringify([item.bench, item.corner])} data-campaign-case={`${item.bench}:${item.corner}`}>
            {item.bench}, {item.corner}: <span className="badge" data-status={item.status}>{statusWords[item.status]}</span>
          </li>)}
        </ul>
        <div className="lab-campaign-actions">
          <button type="button" className="btn" data-variant="secondary" disabled={busy} onClick={onRefresh}>Refresh progress</button>
          {canWrite && <button type="button" className="btn" data-variant="secondary" disabled={busy || !campaign.cases.some(item => item.status === 'missing') || campaign.cases.some(item => item.status === 'running')} onClick={() => onRun(campaign.id)}>Run remaining batch</button>}
        </div>
        {canWrite && staleRevision && <p className="muted">This batch uses the selected historical revision.</p>}
        {canWrite && <p className="muted">Each batch starts at most 32 cases.</p>}
      </div>
    </details>)}
  </section>
}

type Props = { api: ReturnType<typeof createApi>; project: string; revision: string; canWrite: boolean; staleRevision: boolean }

export function LabCampaigns(props: Props) {
  return <CampaignProgress key={`${props.project}\0${props.revision}`} {...props} />
}

function CampaignProgress({ api, project, revision, canWrite, staleRevision }: Props) {
  const [campaigns, setCampaigns] = useState<LabCampaign[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const alive = useRef(false)
  const sequence = useRef(0)

  async function refresh() {
    const request = ++sequence.current
    setBusy(true)
    try {
      const next = await api.labCampaigns(project, revision)
      if (!alive.current || request !== sequence.current) return
      if (next.some(campaign => campaign.revision !== revision)) throw new Error('Campaign progress belongs to a different revision.')
      setCampaigns(next)
      setError('')
    } catch (reason) {
      if (alive.current && request === sequence.current) setError(reason instanceof Error ? reason.message : 'Campaign progress could not be loaded.')
    } finally {
      if (alive.current && request === sequence.current) setBusy(false)
    }
  }

  useEffect(() => {
    alive.current = true
    void refresh()
    return () => { alive.current = false; sequence.current++ }
  }, [api, project, revision])

  async function run(id: string) {
    if (!canWrite || busy) return
    const request = ++sequence.current
    setBusy(true)
    try {
      const next = await api.labCampaignRun(project, id)
      if (!alive.current || request !== sequence.current) return
      if (next.revision !== revision || next.id !== id) throw new Error('Campaign progress belongs to a different revision.')
      setCampaigns(current => current.map(campaign => campaign.id === id ? next : campaign))
      setError('')
    } catch (reason) {
      if (alive.current && request === sequence.current) setError(reason instanceof ApiError && reason.status === 409 ? 'The campaign changed. Refresh progress.' : reason instanceof Error ? reason.message : 'The batch could not be started.')
    } finally {
      if (alive.current && request === sequence.current) setBusy(false)
    }
  }

  return <>
    <CampaignList campaigns={campaigns} canWrite={canWrite} staleRevision={staleRevision} busy={busy} onRun={id => void run(id)} onRefresh={() => void refresh()} />
    {error && <div id="lab-campaign-error" className="banner" data-tone="error" role="alert">{error} <button className="btn" data-variant="ghost" type="button" disabled={busy} onClick={() => void refresh()}>Retry</button></div>}
  </>
}
