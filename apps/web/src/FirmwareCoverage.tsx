import { useEffect, useState } from 'react'
import type { createApi } from './api'
import type { FirmwareQualification } from './firmwareLive'
import { currentRevision } from './package'
import { openAncestorDetails } from './openDetails'
import type { Project } from './types'

type Row = FirmwareQualification['rows'][number]
type Api = ReturnType<typeof createApi>

export function FirmwarePolicyNote() {
  return <p>Failed and missing tests go on the sign-off list.</p>
}

function rowIdentity(row: Row): string {
  return JSON.stringify([row.ref, row.scenario, row.image])
}

export function groupFirmwareRows(rows: Row[]): { key: string; rows: Row[] }[] {
  const groups = new Map<string, { key: string; rows: Row[] }>()
  for (const row of rows) {
    const key = rowIdentity(row)
    const existing = groups.get(key)
    if (existing) existing.rows.push(row)
    else groups.set(key, { key, rows: [row] })
  }
  return [...groups.values()]
}

export function pollFirmware(read: () => Promise<void>, interval: number): () => void {
  let active = true
  let timer: ReturnType<typeof setTimeout> | undefined
  const run = async () => {
    try { await read() } catch { /* The read handles its own error state. */ }
    if (active) timer = setTimeout(() => void run(), interval)
  }
  void run()
  return () => { active = false; if (timer !== undefined) clearTimeout(timer) }
}

export function useFirmwareQualification(project: Project | null, api: Api) {
  const [result, setResult] = useState<{ key: string; data: FirmwareQualification } | null>(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const name = project?.name ?? ''
  const revision = project?.revision ?? ''
  const key = JSON.stringify([name, revision, project?.jobs, refresh])

  useEffect(() => {
    let active = true
    if (!name || !revision) return
    const load = async () => {
      try {
        const data = await api.firmwareQualification(name, revision)
        if (active) { setResult({ key, data }); setError('') }
      } catch (err) {
        if (active) { setResult(null); setError(err instanceof Error ? err.message : 'Could not load firmware qualification') }
      }
    }
    const stop = pollFirmware(load, 5000)
    return () => { active = false; stop() }
  }, [api, name, revision, key])

  const qualification = result?.key === key ? result.data : null
  return { qualification, error, reload: () => setRefresh(value => value + 1) }
}

type QualificationState = ReturnType<typeof useFirmwareQualification>

/** The requested revision is the project's latest one. */
export function isLatestRevision(project: Project, requestedRevision: string): boolean {
  return requestedRevision === project.revision && project.revision === currentRevision(project)
}

/**
 * Rows of chips that wait for a statement leave the list, except failures.
 * `waitingRefs` null (chips not loaded yet) leaves every row.
 */
export function firmwareRowsShown(rows: Row[], waitingRefs: string[] | null): Row[] {
  if (!waitingRefs) return rows
  const waiting = new Set(waitingRefs)
  return rows.filter(item => !waiting.has(item.ref) || item.status === 'fail')
}

function WaitingChipsRow({ count }: { count: number }) {
  return <div className="record-row" role="listitem" id="package-firmware-chips-waiting">
    <span className="badge" data-status="warning">Waiting</span>
    <span>{`${count} ${count === 1 ? 'chip waits' : 'chips wait'} for a statement in Chips without firmware.`}</span>
    <button id="package-firmware-chips-goto" type="button" className="btn" data-variant="link"
      onClick={() => {
        const target = document.getElementById('package-chips-title')
        openAncestorDetails(target)
        target?.focus()
      }}>Go to chips</button>
  </div>
}

export function FirmwareCoverage({ state, waitingRefs }: {
  state: QualificationState; waitingRefs: string[] | null
}) {
  const { qualification, error, reload } = state
  const shown = firmwareRowsShown(qualification?.rows ?? [], waitingRefs)
  const waiting = (waitingRefs?.length ?? 0) > 0
  const groups = groupFirmwareRows(shown)
  return <section id="package-firmware-qualification">
    {error ? <div role="alert"><p><span className="badge" data-status="fail">Error</span> {error}</p><button className="btn" data-variant="secondary" onClick={reload}>Retry</button></div>
      : !qualification ? <p className="empty-state" data-inline>Loading firmware qualification…</p>
        : <>
          {!shown.length && !waiting && <p className="empty-state" data-inline>No firmware qualification rows.</p>}
          <div id="package-firmware-rows" role="list">{waiting && <WaitingChipsRow count={waitingRefs?.length ?? 0} />}{groups.map(({ rows, key }) => {
            const row = rows[0]
            const details = new Map<string, { row: Row; count: number }>()
            for (const item of rows) {
              const id = JSON.stringify(item)
              const existing = details.get(id)
              if (existing) existing.count++
              else details.set(id, { row: item, count: 1 })
            }
            return <div className="record-row package-firmware-row" role="listitem" data-firmware-row={key} key={key}>
              <div><strong className="mono">{row.ref}</strong> <span className="muted">{row.scenario}</span>
                {row.image && <p className="mono muted" title={row.image}>{row.image.slice(0, 12)}</p>}
              </div>
              <div>
                {[...details.entries()].map(([id, detail]) => <div data-firmware-detail={id} key={id}>
                  <p><span className="badge" data-status={detail.row.status === 'pass' ? 'pass' : detail.row.status === 'fail' ? 'fail' : 'warning'}>{detail.row.status.charAt(0).toUpperCase() + detail.row.status.slice(1)}</span>
                  {detail.count > 1 && <span> × {detail.count}</span>} {detail.row.detail}</p>
                </div>)}
              </div>
            </div>
          })}</div>
        </>}
  </section>
}
